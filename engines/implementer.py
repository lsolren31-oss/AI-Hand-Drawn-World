"""图 → 真实实现：把每个框里的文字补成可执行语句（`implement`）。

## 这一步解决什么

手绘图上的框写着「得到一个方案」「going_down(S-1)」，`code_generator` 拿到这种文字
只能退回占位赋值（`step2 = '得到一个方案'`）——生成的"程序"能编译，但一步真计算都没有。

`implement` 把这些文字换成真语句，两条路：

1. **规则先上**（`engines.statement_parser`，不联网、可复现）：`S = S - 1`、
   `i++`、`面积 <- 3.14*r*r`、`S=0?` 这类直接认；
2. **规则认不出才问模型**：一次批量调用覆盖所有剩余节点，产出仍要过
   `validate_assignment` / `validate_expression` 的白名单校验。不合法就把错误
   回喂重试一次，还不行就保留占位并记进报告。

**为什么要校验模型输出**：模型很爱写 `going_down(S-1)`、`print(...)`、`return`、
列表推导式——这些在执行内核里全是被拒的语法（见 `engines/expression.py` 的白名单）。
不校验就等于生成一个"能下载、一跑就报错"的程序，比占位更糟。

## 不做什么

- 不改拓扑：节点与边一个不动，只改 `params` 与 `variables`；
- 不发明外部函数：调用一律拒（理由见 `statement_parser` 模块文档）；
- 不猜"这一步该改哪个变量"：规则认不出纯表达式（`S-1`）就交模型或留占位。
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass, field
from typing import Any

from engines.expression import (
    AssignmentError,
    ExpressionError,
    validate_assignment,
    validate_expression,
)
from engines.statement_parser import (
    declare_names,
    infer_default,
    looks_like_call,
    parse_assignment,
    parse_condition,
)
from ir.flow_ir import FlowGraph, NodeKind

logger = logging.getLogger("engines.implementer")

__all__ = ["ImplementReport", "NodeEdit", "implement"]

#: 占位变量名（`step2 = '得到...'` 那套）；补全后如果没人再用就该清掉
_PLACEHOLDER = re.compile(r"^step\d+$")

#: 允许模型使用的内置函数（与 engines/expression.py 白名单同一份口径，写死避免漂移）
_ALLOWED_FUNCS = (
    "abs all any bool float int len max min range round sorted str sum"
)

_SYSTEM_PROMPT = """你在把一张手绘流程图补全成**可执行的 Python 语句**。

规则（违反任何一条都会被程序拒绝，请严格遵守）：
1. 只处理给你的节点，节点 id 与数量都不许改，也不要新增或删除节点。
2. 处理框（PROCESS）返回 `assign`：**一条赋值语句**，如 `方案 = 生成候选(S)`。
   不允许 `if` / `for` / `while` / `def` / `return` / `print` / `import`，
   不允许链式赋值、元组解包、属性赋值、下标赋值。
3. 判断框（CONDITION）返回 `expr`：一个布尔表达式，如 `S == 0`。
4. 只能用这些内置函数：{funcs}。
   **不允许调用任何其他函数**（包括你在图上看到的 `going_down(...)` 这类名字）。
5. **`当前=...` 只是识别阶段的占位，不是答案**。占位形如 `step2 = '得到方案'`
   （右值是原文的字符串），这种必须重写成真实计算，**不许照抄**。
6. **不要新起 `stepN` 变量**。这步是在改已有变量，就直接改它（`S = S - 1`）；
   是在产出一个新结果，才起一个有业务含义的名字（`方案`、`尝试次数`）。
7. 只能写"这一步本身"，不要替别的节点写代码：分支走向由图的连线决定，
   你在 `assign` 里写 `if` 只会被拒绝。

参考示例（同一类图的写法）：
- 文字「计数加一」→ `assign`: `count += 1`
- 文字「S 减一」→ `assign`: `S = S - 1`
- 文字「得到一个方案」→ `assign`: `方案 = 1`（占位没法算，给一个能往下走的初值）
- 文字「S<0?」→ `expr`: `S < 0`

只输出 JSON，不要解释：
{{"nodes": [{{"id": "n2", "assign": "方案 = 1"}}, {{"id": "n1", "expr": "S == 0"}}]}}
"""

#: 补全是一次长推理（实测 kimi-k3 5 个节点 160 秒），默认 60 秒超时必然被砍
_CALL_TIMEOUT = 240.0



@dataclass(frozen=True)
class NodeEdit:
    """一个节点的补全记录（给人看：这一步从什么变成了什么、凭什么变的）。"""

    node_id: str
    label: str
    kind: str  # rule / model / placeholder
    before: str
    after: str
    note: str = ""


@dataclass
class ImplementReport:
    """补全报告：谁被改了、谁还是占位、模型为什么没用上。"""

    edits: list[NodeEdit] = field(default_factory=list)
    error: str = ""

    def _of(self, kind: str) -> list[NodeEdit]:
        return [e for e in self.edits if e.kind == kind]

    @property
    def by_rule(self) -> list[NodeEdit]:
        """规则解析出来的节点。"""
        return self._of("rule")

    @property
    def by_model(self) -> list[NodeEdit]:
        """模型补出来的节点。"""
        return self._of("model")

    @property
    def placeholders(self) -> list[NodeEdit]:
        """仍然是占位的节点（文字太抽象，或模型不可用）。"""
        return self._of("placeholder")

    @property
    def changed(self) -> int:
        """真正变了的节点数。"""
        return len(self.by_rule) + len(self.by_model)

    def summary(self) -> str:
        """一句话结论，界面直接显示。"""
        if not self.changed and not self.placeholders:
            return "这张图没有需要补全的节点。"
        parts = [f"补全 {self.changed} 个节点"]
        if self.by_rule:
            parts.append(f"规则 {len(self.by_rule)} 个")
        if self.by_model:
            parts.append(f"模型 {len(self.by_model)} 个")
        if self.placeholders:
            parts.append(f"仍是占位 {len(self.placeholders)} 个")
        return "：".join([parts[0], "，".join(parts[1:])]) + "。"


def _describe(node: Any) -> str:
    """取节点当前的实现文本（给 before/after 用）。"""
    params = node.params or {}
    for key in ("assign", "code", "expr"):
        if key in params:
            return str(params[key])
    return ""


def _is_placeholder(text: str) -> bool:
    """是否是识别阶段留下的占位赋值（`step2 = '得到一个方案'`）——这种要重写。"""
    match = re.match(r"^\s*([A-Za-z_]\w*)\s*=", text or "")
    return bool(match and _PLACEHOLDER.match(match.group(1)))


def _apply_assign(node: Any, graph: FlowGraph, text: str) -> list[str]:
    """写入一条赋值语句，并把目标变量（含新名字）补进变量表；返回新增的名字。"""
    node.params = {"assign": text}
    target = re.match(r"^\s*([A-Za-z_\u4e00-\u9fff][\w\u4e00-\u9fff]*)", text)
    if target and target.group(1) not in graph.variables:
        value = text.split("=", 1)[1] if "=" in text else ""
        graph.variables[target.group(1)] = infer_default(value)
    return declare_names(text, graph.variables)


def _apply_expr(node: Any, graph: FlowGraph, text: str) -> list[str]:
    """写入条件表达式，并补齐它用到的变量；返回新增的名字。"""
    node.params = {"expr": text}
    return declare_names(text, graph.variables)


def _note(added: list[str], base: str = "") -> str:
    """把"顺手声明了哪些变量"写进报告，别让 0 默认值变成没人知道的假设。"""
    if not added:
        return base
    tail = f"新增变量 {('、'.join(added))}（默认 0，请在校正页确认类型）"
    return f"{base}；{tail}" if base else tail


def _already_implemented(node: Any) -> bool:
    """节点已经带着能用的实现（文字通道 / 手工搭的图）——别再拿 label 覆盖它。"""
    current = _describe(node)
    if not current or _is_placeholder(current):
        return False
    try:
        if node.kind is NodeKind.CONDITION:
            validate_expression(current)
        else:
            validate_assignment(current)
    except (AssignmentError, ExpressionError):
        return False
    return True


def _rule_pass(graph: FlowGraph, report: ImplementReport) -> list[Any]:
    """规则能认的全认掉，返回还需要问模型的节点。

    校验不带 ``known_names``：手绘图上根本没有声明变量的地方（`S=0?` 里的 S 是外部
    进来的），带名字校验会把每一条都判成"变量未声明"。缺的名字由 `declare_names`
    补成整数 0，并写进报告让用户去校正页改。
    """
    pending: list[Any] = []
    for node in graph.nodes:
        if node.kind not in (NodeKind.CONDITION, NodeKind.PROCESS):
            continue
        if _already_implemented(node):
            continue
        if node.kind is NodeKind.CONDITION:
            parsed = parse_condition(str(node.params.get("expr") or node.label or ""))
            if parsed is None:
                pending.append(node)
                continue
            try:
                validate_expression(parsed.text)
            except ExpressionError:
                pending.append(node)
                continue
            before = _describe(node)
            added = _apply_expr(node, graph, parsed.text)
            report.edits.append(
                NodeEdit(node.id, node.label, "rule", before, parsed.text, _note(added, parsed.note))
            )
        else:
            parsed = parse_assignment(node.label or _describe(node))
            if parsed is None:
                pending.append(node)
                continue
            try:
                validate_assignment(parsed.text)
            except AssignmentError:
                pending.append(node)
                continue
            before = _describe(node)
            added = _apply_assign(node, graph, parsed.text)
            report.edits.append(
                NodeEdit(node.id, node.label, "rule", before, parsed.text, _note(added, parsed.note))
            )
    return pending




def _build_messages(pending: list[Any], graph: FlowGraph, errors: list[str] | None = None) -> list[dict[str, str]]:
    """组装补全请求：待补节点 + 整图走向 + 变量表（有错误时附上上一次的问题）。

    为什么要给**整图的边**：只给孤立节点时，模型不知道"这一步在什么之后发生"，
    很容易把 `S-1` 这类写法猜成 `step5 = str(S-1)` 这种既不是原意也不能往下用的赋值。
    连上 `谁 → 谁`，它才知道该更新哪个变量。
    """
    labels = {node.id: f"{node.label}" for node in graph.nodes}
    lines = []
    for node in pending:
        want = "expr（布尔表达式）" if node.kind is NodeKind.CONDITION else "assign（赋值语句）"
        current = _describe(node) or "（无）"
        lines.append(f"- id={node.id} kind={node.kind.value} 文字=「{node.label}」 当前={current} 需要={want}")
    flows = "\n".join(
        f"- {edge.from_}({labels.get(edge.from_, '?')}) → {edge.to}({labels.get(edge.to, '?')})"
        + (f" [{edge.label}]" if edge.label else "")
        for edge in graph.edges
    )
    variables = "、".join(f"{name}:{spec.get('type', 'int')}" for name, spec in graph.variables.items())
    user = (
        "待补全的节点：\n" + "\n".join(lines)
        + f"\n\n整张图的走向：\n{flows or '（没有连线）'}"
        + f"\n\n已声明的变量：{variables or '（无）'}"
        + '\n\n请为每个待补节点给出实现，按 {"nodes": [...]} 返回。'
    )
    messages = [
        {"role": "system", "content": _SYSTEM_PROMPT.format(funcs=_ALLOWED_FUNCS)},
        {"role": "user", "content": user},
    ]
    if errors:
        messages.append(
            {
                "role": "user",
                "content": "上次输出有这些问题，请全部修正后重新输出：\n- " + "\n- ".join(errors),
            }
        )
    return messages


def _collect(payload: dict[str, Any], pending: list[Any]) -> dict[str, str]:
    """从模型输出里取出 {node_id: 语句}，只收我们问过的节点。"""
    wanted = {node.id for node in pending}
    got: dict[str, str] = {}
    items = payload.get("nodes")
    if not isinstance(items, list):
        return got
    for item in items:
        if not isinstance(item, dict):
            continue
        node_id = str(item.get("id") or "")
        if node_id not in wanted:
            continue
        text = item.get("assign") or item.get("expr") or item.get("code")
        if isinstance(text, str) and text.strip():
            got[node_id] = text.strip()
    return got


def _model_pass(graph: FlowGraph, pending: list[Any], report: ImplementReport, client: Any) -> None:
    """规则认不出的节点交给模型，输出必须过同一套白名单校验。

    校验不带 ``known_names``，理由同 `_rule_pass`：模型会引用图上从没声明过的变量
    （`S` 就是），按名字校验只会把每一句都判死。名字由 `declare_names` 补成 0。
    """
    if not pending:
        return
    by_id = {node.id: node for node in pending}
    errors: list[str] = []
    got: dict[str, str] = {}
    for attempt in (1, 2):
        try:
            payload = client.chat_json(
                _build_messages(pending, graph, errors or None), _RESPONSE_SCHEMA, timeout=_CALL_TIMEOUT
            )
        except Exception as exc:  # noqa: BLE001 - 模型不可用不该拖垮补全，降级为占位
            report.error = f"模型补全失败：{exc}"
            logger.warning("实现补全：模型调用失败 %s", exc)
            return
        got = _collect(payload, pending)
        errors = []
        for node_id, text in got.items():
            node = by_id[node_id]
            if text == _describe(node):
                # 实测模型最爱干的事：把 `当前=` 原样抄回来。语法合法但等于没补。
                errors.append(f"{node_id}: 照抄了占位 `{text}`，请按文字给出真实计算")
                continue
            try:
                if node.kind is NodeKind.CONDITION:
                    validate_expression(text)
                else:
                    validate_assignment(text)
            except (AssignmentError, ExpressionError) as exc:
                errors.append(f"{node_id}: {exc}")
        if not errors:
            break
        logger.info("实现补全：第 %d 次输出有 %d 处不合规，回喂重试", attempt, len(errors))

    if errors:
        report.error = "模型输出仍有不合规语句：" + "；".join(errors[:3])

    for node_id, text in got.items():
        node = by_id[node_id]
        if any(e.startswith(f"{node_id}:") for e in errors):
            continue
        before = _describe(node)
        if node.kind is NodeKind.CONDITION:
            added = _apply_expr(node, graph, text)
        else:
            added = _apply_assign(node, graph, text)
        base = "原文像函数调用，引擎不允许外部调用，已翻译成赋值" if looks_like_call(node.label or "") else ""
        report.edits.append(NodeEdit(node.id, node.label, "model", before, text, _note(added, base)))



_RESPONSE_SCHEMA = {
    "type": "object",
    "properties": {
        "nodes": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "id": {"type": "string"},
                    "assign": {"type": "string"},
                    "expr": {"type": "string"},
                },
                "required": ["id"],
            },
        }
    },
    "required": ["nodes"],
}


def _prune_placeholders(graph: FlowGraph) -> None:
    """清掉补全后没人再用的 `stepN` 占位变量（否则程序里留一排无意义的初始化）。"""
    used = {_describe(node) for node in graph.nodes}
    for node in graph.nodes:
        if node.kind is NodeKind.CONDITION:
            used.add(str(node.params.get("expr") or ""))
    for name in list(graph.variables):
        if not _PLACEHOLDER.match(name):
            continue
        if any(name in text for text in used):
            continue
        del graph.variables[name]


def implement(graph: FlowGraph, *, client: Any = None) -> tuple[FlowGraph, ImplementReport]:
    """补全整张图的实现，返回**新图**与报告（不改传进来的那张）。

    ``client`` 缺省时按配置取 ``LLMClient``；未配置 key 就只走规则，
    剩下的节点保留占位并在报告里说明。
    """
    new_graph = graph.model_copy(deep=True)
    report = ImplementReport()

    pending = _rule_pass(new_graph, report)

    if pending:
        if client is None:
            from llm.client import LLMClient

            client = LLMClient()
        _model_pass(new_graph, pending, report, client)

    done = {e.node_id for e in report.by_rule} | {e.node_id for e in report.by_model}
    for node in pending:
        if node.id in done:
            continue
        report.edits.append(
            NodeEdit(node.id, node.label, "placeholder", _describe(node), _describe(node),
                    "文字太抽象，规则和模型都没给出可执行语句")
        )

    _prune_placeholders(new_graph)
    return new_graph, report
