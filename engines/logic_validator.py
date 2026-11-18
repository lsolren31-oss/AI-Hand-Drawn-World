"""图逻辑诊断（A8）—— 判断"这张图能不能跑通"，**只返回 Issue，不抛异常**。

## 三套编码互不重叠（别越界）

| 前缀 | 模块 | 回答的问题 | 违规表现 |
|---|---|---|---|
| `Sxxx` | `ir/validation.py` | 作为**数据结构**是否自洽 | 构造 `FlowGraph` 时抛 `ValidationError` |
| `Exxx` | **本模块** | 作为**程序**能否跑通 | 返回 `list[Issue]`，由界面展示 |
| — | `engines/errors.py` | 跑起来才发现的错 | 进 `ExecutionResult.error` |

本模块**只读**：不修改图、不建文件、不联网、不执行任何用户表达式。
表达式用 `engines/expression.py` 的静态校验入口（AST 白名单），不做求值，
所以 `a = 10 / b` 不会因为 `b` 恰好是 0 而被误判。

## 错误编码表

| 编码 | 含义 | 严重度 |
|---|---|---|
| E001 | 断路：非 END 节点没有出边，流程走到这里无法继续 | error |
| E002 | 不可达：从 START 出发遍历不到该节点（死代码） | warning |
| E003 | 出口异常：分支缺 True/False 出口；流程图非分支节点多出口；判断两侧指向同一节点 | error / warning |
| E004 | 死循环：环上节点都到不了 END；`WHILE` 条件恒为真；工作流里出现环 | error |
| E005 | 表达式错误：语法错、白名单外语法、变量未声明、赋值目标不合法 | error |

## 为什么这几类能在不执行的前提下判出来

- **断路 / 不可达**：图遍历，与输入无关；
- **死循环**：先算"能到达 END 的节点集合"，落在集合外又成环的，必然永远出不去。
  注意条件取值无法静态确定，所以**会退出**的环一律不报——宁漏不误；
- **表达式错误**：`ast.parse` + 白名单遍历，纯静态。

## 用法

```python
from engines.logic_validator import validate_graph
from ir.flow_ir import load_graph

issues = validate_graph(load_graph("tests/fixtures/ir/sum_to_n.flow.json"))
for issue in issues:
    print(issue.severity, issue.code, issue.node_id, issue.message)
```
"""

from __future__ import annotations

import ast
import keyword
from collections.abc import Iterable
from typing import Literal

from engines.errors import EngineError
from engines.expression import validate_assignment, validate_expression
from engines.types import Issue
from ir.flow_ir import Domain, Edge, FlowGraph, Node, NodeKind

#: 需要按 True/False 选边的节点类型（与 `ir.validation` / 解释器保持一致）
BRANCH_KINDS: frozenset[NodeKind] = frozenset({NodeKind.CONDITION, NodeKind.WHILE, NodeKind.FOR})

#: 分支标签的合法取值
_BRANCH_LABELS: frozenset[str] = frozenset({"True", "False"})

#: 静态可判定为"恒真"的 WHILE 条件写法
_TRUTHY_LITERALS: frozenset[str] = frozenset({"True", "1"})

Severity = Literal["error", "warning"]


# ==================== 对外入口 ====================


def validate_graph(graph: FlowGraph) -> list[Issue]:
    """诊断整张图，返回问题列表（**空列表 = 通过**）。永不抛异常。

    顺序按 ``(编码, 节点 id)`` 排序：界面按编码分组展示时不用再排一次，
    同一个节点的多条问题也会相邻出现。
    """
    issues: list[Issue] = []
    issues.extend(_check_dead_ends(graph))  # E001
    issues.extend(_check_unreachable(graph))  # E002
    issues.extend(_check_exits(graph))  # E003
    issues.extend(_check_loops(graph))  # E004
    issues.extend(_check_expressions(graph))  # E005
    return sorted(issues, key=lambda i: (i.code, i.node_id or ""))


def has_errors(issues: Iterable[Issue]) -> bool:
    """是否含 ``error`` 级问题（界面用它决定"能不能执行"）。"""
    return any(issue.severity == "error" for issue in issues)


def summarize(issues: Iterable[Issue]) -> str:
    """一行摘要，给日志与 CLI 用，如 ``2 个错误 / 1 个警告``。"""
    items = list(issues)
    errors = sum(1 for i in items if i.severity == "error")
    warnings = len(items) - errors
    if not items:
        return "通过（无问题）"
    return f"{errors} 个错误 / {warnings} 个警告"


# ==================== E001 断路 ====================


def _check_dead_ends(graph: FlowGraph) -> list[Issue]:
    """非 END 节点必须有出边，否则流程到这里就断了。

    END 之外的终点请显式建成 END：`START → PROCESS → <无出边>` 这种图跑一次就
    在 PROCESS 处报"没有出边，流程无法继续"。
    """
    issues: list[Issue] = []
    for node in graph.nodes:
        if node.kind is NodeKind.END:
            continue
        if graph.out_edges(node.id):
            continue
        issues.append(
            Issue(
                node_id=node.id,
                severity="error",
                code="E001",
                message=f"节点 {node.id}({node.kind.value}) 没有出边，流程走到这里无法继续",
                suggestion="若它是终点请改成 END 节点；否则连一条出边到下一步",
            )
        )
    return issues


# ==================== E002 不可达 ====================


def _check_unreachable(graph: FlowGraph) -> list[Issue]:
    """从 START 沿边遍历不到的节点 = 死代码。

    只报 warning：图能跑，只是那些节点白画了，通常是从 LLM / 手绘识别来的残留。
    """
    start = graph.start_node
    if start is None:  # 缺 START 是 S002，这里不重复报
        return []

    reached = _bfs(start.id, graph)
    return [
        Issue(
            node_id=node.id,
            severity="warning",
            code="E002",
            message=f"节点 {node.id}({node.kind.value}) 从 START 不可达，是死代码",
            suggestion="从主干连一条边过来，或删掉该节点",
        )
        for node in graph.nodes
        if node.id not in reached
    ]


# ==================== E003 出口异常 ====================


def _check_exits(graph: FlowGraph) -> list[Issue]:
    """分支出口是否成对、流程节点是否只有一个出口。

    严格模式下 S009/S010 已拦住大部分；本规则的价值在两处：
    1. 草稿图（`parse_graph_soft`，画到一半）也能给出可读诊断；
    2. 判断两侧指向同一目标这类"结构合法但逻辑无意义"的问题，Sxxx 管不着。
    """
    issues: list[Issue] = []
    for node in graph.nodes:
        outs = graph.out_edges(node.id)
        if node.kind in BRANCH_KINDS:
            issues.extend(_check_branch_exits(node, outs))
        elif graph.domain is Domain.FLOWCHART and len(outs) > 1:
            targets = "、".join(e.to for e in outs)
            issues.append(
                Issue(
                    node_id=node.id,
                    severity="error",
                    code="E003",
                    message=(
                        f"节点 {node.id}({node.kind.value}) 有 {len(outs)} 条出边（{targets}）；"
                        "流程图里只有 CONDITION/WHILE/FOR 能多出口"
                    ),
                    suggestion="把分叉改成 CONDITION 节点，或删掉多余的边",
                )
            )
    return issues


def _check_branch_exits(node: Node, outs: list[Edge]) -> list[Issue]:
    """单个分支节点的出口检查（标签缺失 / 两边同一目标）。"""
    by_label = {e.label: e for e in outs if e.label in _BRANCH_LABELS}
    missing = [label for label in ("True", "False") if label not in by_label]
    if missing:
        detail = "、".join(f"{e.to}({e.label})" for e in outs) or "<无出边>"
        return [
            Issue(
                node_id=node.id,
                severity="error",
                code="E003",
                message=(
                    f"分支节点 {node.id}({node.kind.value}) 缺少 "
                    f"{'/'.join(missing)} 出口，判断结果无法路由；当前出边：{detail}"
                ),
                suggestion="每个分支节点必须恰好两条出边，label 分别为 True 和 False",
            )
        ]

    true_edge, false_edge = by_label["True"], by_label["False"]
    if true_edge.to == false_edge.to:
        return [
            Issue(
                node_id=node.id,
                severity="warning",
                code="E003",
                message=(
                    f"分支节点 {node.id}({node.kind.value}) 的 True/False 都指向 "
                    f"{true_edge.to}，判断没有区分作用"
                ),
                suggestion="让两个分支走到不同的节点，或去掉这次判断",
            )
        ]
    return []


# ==================== E004 死循环 ====================


def _check_loops(graph: FlowGraph) -> list[Issue]:
    """三类"必然停不下来"的图：无 END 通路、逃不出去的环、恒真的 WHILE。

    条件取值静态不可知，所以"有可能退出"的环一律放过——诊断宁可漏报，
    也不能把 `while i <= n` 判成死循环。
    """
    issues: list[Issue] = []

    # ① 从 START 出发到不了任何 END：流程没有正常终止
    start = graph.start_node
    if start is not None and graph.end_nodes:
        reached = _bfs(start.id, graph)
        if not any(node.id in reached for node in graph.end_nodes):
            issues.append(
                Issue(
                    node_id=start.id,
                    severity="error",
                    code="E004",
                    message="从 START 出发到不了任何 END，流程没有正常出口",
                    suggestion="检查是否所有分支都绕回了前面，或补一条通往 END 的边",
                )
            )

    # ② 工作流是 DAG：任何环都是非法的（结构校验只拦自环，A→B→A 拦不住）
    if graph.domain is Domain.WORKFLOW:
        for cycle, nodes in _merge_overlapping(_find_cycles(graph)):
            issues.append(
                Issue(
                    node_id=cycle[0],
                    severity="error",
                    code="E004",
                    message=(
                        f"工作流不允许环：{' → '.join(cycle)} → {cycle[0]}"
                        + _extra_nodes_hint(cycle, nodes)
                    ),
                    suggestion="工作流是 DAG，环请拆成子流程或改用流程图",
                )
            )
        return issues

    # ③ 流程图：落在"到不了 END"的节点子图里的环，永远出不去
    end_ids = [node.id for node in graph.end_nodes]
    can_reach_end = _bfs_multi(end_ids, graph, reverse=True)
    dead_cycles = _find_cycles(graph, restrict=set(graph.node_map) - can_reach_end)
    for cycle, nodes in _merge_overlapping(dead_cycles):
        issues.append(
            Issue(
                node_id=cycle[0],
                severity="error",
                code="E004",
                message=(
                    f"死循环：{' → '.join(cycle)} → {cycle[0]} 这个环上没有任何节点能到达 END"
                    + _extra_nodes_hint(cycle, nodes)
                ),
                suggestion="在环里加一条通往 END 的出口边，或修正循环条件",
            )
        )

    # ④ 条件恒真的 WHILE（引擎不支持 break，必然跑到步数上限）
    for node in graph.nodes:
        if node.kind is not NodeKind.WHILE:
            continue
        text = _param_text(node, "expr", "cond")
        if text is None or text.strip() not in _TRUTHY_LITERALS:
            continue
        issues.append(
            Issue(
                node_id=node.id,
                severity="error",
                code="E004",
                message=f"节点 {node.id}(WHILE) 的条件恒为真（{text!r}），循环无法退出",
                suggestion="改成会随迭代变化的变量条件，如 `i <= n`",
            )
        )
    return issues


# ==================== E005 表达式错误 ====================


def _check_expressions(graph: FlowGraph) -> list[Issue]:
    """逐个节点静态校验表达式与赋值语句。

    变量名集合取「声明 + 任何节点写入」的并集，与执行顺序无关：
    `total = total + i` 只要图里某处给过 `total` 初始值就不会误报。
    """
    names = _collect_names(graph)
    issues: list[Issue] = []

    for node in graph.nodes:
        issues.extend(_check_node_expression(node, names))
        if node.kind is NodeKind.FOR:
            issues.extend(_check_for_var(node))
    return issues


def _check_node_expression(node: Node, names: frozenset[str]) -> list[Issue]:
    """按节点类型取出它真正会被求值的参数，逐条校验。"""
    kind = node.kind

    if kind in (NodeKind.CONDITION, NodeKind.WHILE):
        return _validate_expr(node, ("expr", "cond"), names)

    if kind is NodeKind.FOR:
        return _validate_expr(node, ("iter", "range"), names)

    if kind is NodeKind.PROCESS:
        text, key = _param(node, "assign", "expr", "code")
        if text is None:
            return []
        return _validate_stmt(node, key, text, names)

    if kind is NodeKind.OUTPUT:
        # handler 对字符串参数一律按表达式求值，非字符串当字面量，故字符串才校验
        return _validate_expr(node, ("expr", "value"), names)

    return []


def _validate_expr(node: Node, keys: tuple[str, ...], names: frozenset[str]) -> list[Issue]:
    """校验 ``expr|cond`` / ``iter|range`` 这类单表达式参数。"""
    text, key = _param(node, *keys)
    if text is None:
        return []
    try:
        validate_expression(text, known_names=names)
    except EngineError as exc:
        return [
            Issue(
                node_id=node.id,
                severity="error",
                code="E005",
                message=(f"节点 {node.id}({node.kind.value}) 的参数 {key} 无法求值：{exc}"),
                suggestion="按白名单语法重写：算术 / 比较 / 布尔 / 三元 / 下标 + 内置函数",
            )
        ]
    return []


def _validate_stmt(node: Node, key: str, text: str, names: frozenset[str]) -> list[Issue]:
    """校验 ``assign`` 这类赋值语句参数（PROCESS 节点）。"""
    try:
        validate_assignment(text, known_names=names)
    except EngineError as exc:
        return [
            Issue(
                node_id=node.id,
                severity="error",
                code="E005",
                message=(f"节点 {node.id}({node.kind.value}) 的参数 {key} 不是合法赋值：{exc}"),
                suggestion="只允许单变量赋值，如 `total = total + i`、`i += 1`",
            )
        ]
    return []


def _check_for_var(node: Node) -> list[Issue]:
    """FOR 的循环变量必须是合法标识符，否则执行时静默写不进变量表。"""
    var = node.params.get("var")
    if not isinstance(var, str):
        return []
    reason = ""
    if not var.isidentifier():
        reason = "不是合法的变量名"
    elif keyword.iskeyword(var):
        reason = "是 Python 关键字"
    elif var.startswith("_"):
        reason = "以下划线开头，属于引擎内部命名空间"
    if not reason:
        return []
    return [
        Issue(
            node_id=node.id,
            severity="error",
            code="E005",
            message=f"节点 {node.id}(FOR) 的循环变量 {var!r} 不可用：{reason}",
            suggestion="换一个普通标识符，如 `i`、`idx`",
        )
    ]


# ==================== 变量名集合 ====================


def _collect_names(graph: FlowGraph) -> frozenset[str]:
    """静态可见的变量名：声明 + 任何节点的写入，与执行顺序无关。

    宁可多算（放到一个稍宽的集合里），也不要误报——误报会让用户不再信任诊断。
    """
    names: set[str] = set(graph.variables)
    for node in graph.nodes:
        kind = node.kind
        if kind in (NodeKind.INPUT, NodeKind.OUTPUT):
            var = node.params.get("var") or node.params.get("name")
            if isinstance(var, str):
                names.add(var)
        elif kind is NodeKind.FOR:
            var = node.params.get("var")
            if isinstance(var, str):
                names.add(var)
        elif kind is NodeKind.PROCESS:
            text, _ = _param(node, "assign", "expr", "code")
            if text is not None:
                names.update(_assign_targets(text))
        # 节点自己声明的入参 / 出参变量名（B 生成时可能只写在这里）
        names.update(node.inputs)
        names.update(node.outputs)
    return frozenset(names)


def _assign_targets(statement: str) -> list[str]:
    """尽力取出**真正创建变量**的赋值目标名；语法本身有问题时返回空列表。

    只认 ``x = ...``，不认 ``x += 1``：增量赋值要求变量已有值（引擎会报错），
    把它算作"定义"会让 E005 的未声明检查永远不生效。
    """
    try:
        module = ast.parse(statement.strip(), mode="exec")
    except SyntaxError:
        return []
    return [
        stmt.targets[0].id
        for stmt in module.body
        if isinstance(stmt, ast.Assign)
        and len(stmt.targets) == 1
        and isinstance(stmt.targets[0], ast.Name)
    ]


# ==================== 图遍历工具 ====================


def _param(node: Node, *keys: str) -> tuple[str | None, str]:
    """按别名顺序取第一个**字符串且非空**的参数，返回 ``(值, 命中的键)``。"""
    for key in keys:
        value = node.params.get(key)
        if isinstance(value, str) and value.strip():
            return value, key
    return None, ""


def _param_text(node: Node, *keys: str) -> str | None:
    """只要值的简写（不需要知道命中的是哪个别名）。"""
    return _param(node, *keys)[0]


def _adjacency(graph: FlowGraph) -> dict[str, list[str]]:
    """邻接表（保留声明顺序，诊断信息里的路径才稳定）。"""
    table: dict[str, list[str]] = {node.id: [] for node in graph.nodes}
    for edge in graph.edges:
        if edge.from_ in table:
            table[edge.from_].append(edge.to)
    return table


def _bfs(start: str, graph: FlowGraph) -> set[str]:
    """从 ``start`` 沿出边可达的全部节点（含自身）。"""
    return _bfs_multi([start], graph)


def _bfs_multi(starts: Iterable[str], graph: FlowGraph, *, reverse: bool = False) -> set[str]:
    """多起点遍历。``reverse=True`` 时沿入边反向走（用于"能到达 END 的节点"）。"""
    table: dict[str, list[str]] = {node.id: [] for node in graph.nodes}
    for edge in graph.edges:
        if reverse:
            if edge.to in table:
                table[edge.to].append(edge.from_)
        elif edge.from_ in table:
            table[edge.from_].append(edge.to)

    seen: set[str] = set()
    queue: list[str] = [s for s in starts if s in table]
    seen.update(queue)
    while queue:
        current = queue.pop()
        for nxt in table[current]:
            if nxt not in seen:
                seen.add(nxt)
                queue.append(nxt)
    return seen


def _merge_overlapping(cycles: list[list[str]]) -> list[tuple[list[str], set[str]]]:
    """把共享节点的环并成一片，返回 ``(代表路径, 该片全部节点)``。

    一个"死循环现场"经常有多条简单环（`w→p1→w`、`w→p2→w`）。逐条上报会让用户
    看到一堆重复问题，因此按节点交集合并，一片只报一次，代表路径取最先发现的那条。
    """
    groups: list[tuple[list[str], set[str]]] = []
    for cycle in cycles:
        nodes = set(cycle)
        overlapping = [g for g in groups if g[1] & nodes]
        if not overlapping:
            groups.append((cycle, nodes))
            continue
        merged_nodes = set(nodes)
        for group in overlapping:
            merged_nodes |= group[1]
            groups.remove(group)
        groups.append((overlapping[0][0], merged_nodes))
    return groups


def _extra_nodes_hint(cycle: list[str], nodes: set[str]) -> str:
    """合并后节点比代表路径多时，补一句说明——否则用户会觉得"还有别的环没报"。"""
    extra = sorted(nodes - set(cycle))
    return f"（同一片环路另含节点：{'、'.join(extra)}）" if extra else ""


def _find_cycles(graph: FlowGraph, *, restrict: set[str] | None = None) -> list[list[str]]:
    """找出图里的环，每个环返回从环上最小 id 起的一条闭合路径（不含重复的收尾节点）。

    ``restrict`` 给出时只在这些节点的诱导子图里找环（E004 用来圈定"逃不出去的环"）。
    用迭代式 DFS（显式栈），避免大图递归过深；同一组节点只报一次。
    """
    adj = _adjacency(graph)
    allowed = set(graph.node_map) if restrict is None else set(restrict)
    index_of = {node.id: i for i, node in enumerate(graph.nodes)}

    white, gray, black = 0, 1, 2
    color: dict[str, int] = {nid: white for nid in adj if nid in allowed}
    cycles: list[list[str]] = []
    seen_keys: set[frozenset[str]] = set()

    for root in [n.id for n in graph.nodes if n.id in allowed]:
        if color[root] != white:
            continue
        # 栈元素：(节点, 已展开到第几条出边)
        stack: list[tuple[str, int]] = [(root, 0)]
        path: list[str] = [root]
        color[root] = gray
        while stack:
            current, cursor = stack[-1]
            successors = [nxt for nxt in adj[current] if nxt in allowed]
            if cursor >= len(successors):
                color[current] = black
                stack.pop()
                path.pop()
                continue
            stack[-1] = (current, cursor + 1)
            nxt = successors[cursor]
            if color.get(nxt, black) == gray:
                cycle = path[path.index(nxt) :] if nxt in path else [*path, nxt]
                key = frozenset(cycle)
                if key not in seen_keys:
                    seen_keys.add(key)
                    # 从 id 最小的节点起描述，同一个环在不同遍历顺序下文案一致
                    pivot = min(range(len(cycle)), key=lambda i: index_of.get(cycle[i], 0))
                    cycles.append(cycle[pivot:] + cycle[:pivot])
                continue
            if color.get(nxt, black) == white:
                color[nxt] = gray
                stack.append((nxt, 0))
                path.append(nxt)
    return cycles


__all__ = [
    "BRANCH_KINDS",
    "has_errors",
    "summarize",
    "validate_graph",
]
