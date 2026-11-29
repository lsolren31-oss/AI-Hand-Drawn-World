"""把「人话功能块」的图展开成**能跑的**程序（B18）。

## 它解决的那句原话

"当一个人有灵感的时候，可以直接画图、或者写字，把想法直接做成可视的程序，
来验证自己的想法。"

这件事卡在一个很具体的地方：用户在框里写「注册」「登录」，系统现在会判
**E005（PROCESS 只认赋值）**——它把"人话功能"当成了错误。这个模块换个态度：
**把「人话功能」当成待补全的功能，展开成一段真能执行的流程**。

于是同一条图有两种命运：

- 写的是语句（`total = total + i`）→ 本来就是程序，走原链路；
- 写的是功能（`注册` / `step3 = '登录'`）→ 由本模块展开成子流程，再拼接成一张大图。

## 为什么"展开"而不是"加一种 domain"

最自然的做法是给 IR 加 `module` domain，每个功能块挂一张子图。但 IR v1.0 已冻结，
而且现有 `SUBFLOW` 节点明确被 S007 挡在 flowchart 之外（那是工作流的东西）。
所以这里走**内联展开**：把每个功能的流程片段直接拼进主图，顺序连接。

代价与收益：

- 代价：展开后的图会比原来大（每个功能多出 3~6 个框）。但**用户能看懂、能接着改**，
  这比"一个黑箱节点调用了看不见的子图"更符合"验证自己的想法"；
- 收益：展开后是一张**普通合法流程图**——能诊断、能执行、能回放、能出码、能往返验，
  整条既有链路一个都不用改。

## 三种来源，绝不混为一谈

| 来源 | 什么时候 | 界面怎么说 |
|---|---|---|
| `user` | 这个框本来就是语句（不是功能块） | 不算展开 |
| `rule` | 功能名命中了规则库（注册 / 登录 / 校验 …） | 「规则补全」 |
| `placeholder` | 认不出的功能名 | 「占位——需要你补」 |

第三条是这条链路诚实的地方：认不出就**明说占位**，跑得通但输出会写着"（占位）"，
而不是编一段看着像那么回事的代码。想证明"可实现性"，占位必须可见 ——
否则用户以为验证过了，实际只验收了个空壳。

## 可实现性的三段结论

`prove()` 给的不是"成功/失败"，而是三段：

- **可实现**：全部功能都有真逻辑，诊断干净，跑到底；
- **部分可实现**：跑到底了，但有 N 个功能还是占位（骨架通了，细节没写）；
- **不可实现**：卡在某一步（诊断有 error，或执行抛错），并指到那个框。

## 一条用例不够，所以有 `Case`

只给一条期望输出时，系统最多证明"某一条路径对"。同一个功能换一组输入结论就该
反过来（密码够长 → 注册成功；密码太短 → 密码太短），只验一条等于只验了分支的一半。
所以 `prove()` 接受**多条** `Case`（输入 + 期望输出），逐条跑、逐条判，
结论从"来实现"升级成"N 条用例 M 条通过"：

| 用例状态 | 含义 |
|---|---|
| `通过` | 给了期望，且跑出的某条输出与它相等 |
| `不符` | 跑到底了，但没有一条输出等于期望 |
| `跑通` | 这条用例**没给**期望，只能证明"这组输入跑得下去" |
| `跑不通` | 这组输入把程序跑挂了 |

`跑通` 单列一档，是为了不把"跑得下去"混进"验过了"——那样 `4/4 条通过` 就可能是
四组输入都没验结果。逐条结果放在 `Proof.cases`，界面上是一张打勾表。

"跑得通"不等于"想法对"，"5 条用例全过"也不等于"想法对"（只是多验了几条路径）——
这两条边界写在 `docs/已知边界.md`。这个模块只回答"这个想法的骨架能不能变成一个
跑得起来的程序，以及它在哪几组输入下给出了你要的结果"。
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Any

from engines.coverage import (
    ORIGIN_TRIAL,
    ORIGIN_USER,
    ORIGINS,
    TRIAL,
    Coverage,
    RunTrace,
    analyze,
    trace_from_events,
)
from engines.execution_engine import execute_graph
from engines.expression import validate_expression
from engines.logic_validator import validate_graph
from engines.statement_parser import is_placeholder_assign, parse_assignment
from ir import Domain, FlowGraph, NodeKind, parse_graph

__all__ = [
    "Case",
    "CaseResult",
    "Coverage",
    "Expanded",
    "FunctionBlock",
    "Proof",
    "Realized",
    "detect_functions",
    "prove",
    "realize",
]

# ---------------------------------------------------------------- 用例状态

#: 给了期望，且跑出的某条输出与它相等
PASSED = "通过"
#: 跑到底了，但没有一条输出等于期望
MISSED = "不符"
#: 这条用例没给期望，只证明了"这组输入跑得下去"
RAN = "跑通"
#: 这组输入把程序跑挂了
CRASHED = "跑不通"

#: 占位赋值里的原文：`step2 = '注册'`（画板把不懂的框转成这种形态，见 board_graph）
_QUOTED_TAIL = re.compile(r"=\s*(['\"])(.+?)\1\s*$")

#: 认得出的功能名 → 规则。命中靠**关键词包含**，不看顺序（"用户注册"也认"注册"）。
_RULES: tuple[tuple[tuple[str, ...], str], ...] = (
    (("注册", "登记", "开户", "register", "signup", "sign up"), "register"),
    (("登录", "登陆", "认证", "login", "signin", "sign in"), "login"),
    (("校验", "验证", "检查", "check", "validate", "verify"), "validate"),
    (("计算", "汇总", "统计", "累加", "求和", "计算总", "compute", "sum", "total"), "compute"),
)

#: 功能名与描述的分隔符：`注册：密码至少 8 位`。全角冒号也认（中文输入法默认打的就是它）。
_LABEL_SPLIT = re.compile(r"[:：]")

#: 描述里认的**固定句式**（白名单，不是 NLP）。认不出的一律报错，不猜。
_SENTENCES: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"密码\s*(?:至少|不少于|>=|≥)\s*(\d+)\s*(?:位|个字符|个|码)?"), "len(pwd) >= {n}"),
    (re.compile(r"用户名\s*(?:至少|不少于|>=|≥)\s*(\d+)\s*(?:位|个字符|个)?"), "len(user) >= {n}"),
)

#: 「X 不能为空」这类光杆句式
_NOT_EMPTY = re.compile(r"(用户名|密码)\s*(?:不能为空|不可为空|不为空|非空)")

#: 描述句子之间的连接词（逗号 / 顿号 / and / 且）
_CONJ = re.compile(r"[，,;；、]|\band\b|且|并且")

#: 一句描述里得有点"条件的样子"（比较 / 布尔运算）才当表达式收，见 parse_spec
_LOOKS_LIKE_COND = re.compile(r"[<>!=]=?|\band\b|\bor\b|\bnot\b|\bin\b")

#: 试跑时没给值的输入，按类型挑一个"看得出东西"的值（不是 0，0 常让循环一次都不进）
_TRIAL: dict[str, Any] = {"int": 5, "float": 2.5, "str": "demo123", "bool": True, "list": [1, 2, 3]}


# ---------------------------------------------------------------- 结构


@dataclass(frozen=True)
class FunctionBlock:
    """图上被识别出的一个「功能块」。

    ``spec`` 是冒号后面那句描述（`注册：密码至少 8 位` 里冒号右边），``condition``
    是它被翻译出来的追加条件，``problem`` 是**读不懂时的原因**——认不出就明说，
    绝不当作"没写描述"。
    """

    node_id: str
    name: str
    raw: str
    spec: str = ""
    condition: str = ""
    problem: str = ""

    @property
    def origin_label(self) -> str:
        return "功能块" if self.name else "空框"


@dataclass(frozen=True)
class Expanded:
    """一个功能块的展开结果。``asks`` 是这次新问的输入（已经给过的不会再问）。"""

    node_id: str
    name: str
    origin: str
    produced: tuple[str, ...]
    asks: tuple[str, ...]
    detail: str
    spec: str = ""
    problem: str = ""

    @property
    def origin_label(self) -> str:
        return {"user": "用户已写", "rule": "规则补全", "placeholder": "占位，需要你补"}.get(
            self.origin, self.origin
        )

    @property
    def is_placeholder(self) -> bool:
        return self.origin == "placeholder"


@dataclass(frozen=True)
class Realized:
    """展开后的可运行图 + 每个功能块的处理说明。"""

    graph: FlowGraph
    functions: tuple[Expanded, ...]
    notes: tuple[str, ...] = ()

    @property
    def placeholders(self) -> tuple[Expanded, ...]:
        return tuple(f for f in self.functions if f.is_placeholder)

    @property
    def summary(self) -> str:
        if not self.functions:
            return "没有识别到功能块：这张图本来就是程序"
        real = len(self.functions) - len(self.placeholders)
        head = f"展开 {len(self.functions)} 个功能：{real} 个有真逻辑"
        if self.placeholders:
            names = "、".join(f.name for f in self.placeholders)
            return f"{head}，{len(self.placeholders)} 个是占位（{names}）"
        return head


@dataclass(frozen=True)
class Case:
    """一条验收用例：**一组输入 + 一句期望输出**。

    ``expect`` 留空是允许的：那这条用例只回答"这组输入跑不跑得下去"，
    状态是 ``跑通`` 而不是 ``通过`` —— 不能把"没验结果"记成"验过了"。

    ``origin`` 记**这组输入是谁挑的**：``user`` 自己想的 / ``witness`` 系统按没走到的
    分支补的 / ``trial`` 系统试跑。它不影响任何判定，只影响覆盖看板怎么分账 ——
    "4/4 走到"里有多少是补出来的，用户有权知道。默认 ``user``：**不写就当是人写的**，
    宁可少标一条，也不把用户自己想出来的用例说成机器补的。
    """

    inputs: dict[str, Any] = field(default_factory=dict)
    expect: str = ""
    label: str = ""
    origin: str = ORIGIN_USER

    @property
    def has_expect(self) -> bool:
        return bool(self.expect.strip())

    @property
    def title(self) -> str:
        """给人看的一行摘要：`user=alice、pwd=abc → 密码太短`。"""
        if self.label.strip():
            return self.label.strip()
        given = "、".join(f"{key}={value}" for key, value in self.inputs.items()) or "系统挑值"
        return f"{given} → {self.expect.strip()}" if self.has_expect else given


@dataclass(frozen=True)
class CaseResult:
    """一条用例的**独立**结论。每条各自跑、各自判，互不掩盖。"""

    index: int
    case: Case
    status: str
    detail: str
    inputs: dict[str, Any] = field(default_factory=dict)
    outputs: dict[str, Any] = field(default_factory=dict)
    hit: str = ""
    steps: int = 0
    events: int = 0
    actual: str = ""
    error: str = ""
    trace: RunTrace | None = None

    @property
    def passed(self) -> bool:
        return self.status == PASSED

    @property
    def ran(self) -> bool:
        """跑到底了吗。

        **``不符`` 也算跑到底**——它跑完了，只是输出不对；只有 ``跑不通`` 是真没跑完。
        这条区分是给界面那个"跑到底了 / 没跑到底"红绿标用的：结果不对要说结果不对，
        不能说成"程序跑不完"，那会把用户引到完全错误的方向（去改控制流）。
        """
        return self.status != CRASHED

    @property
    def icon(self) -> str:
        return {PASSED: "✅", RAN: "➖", MISSED: "❌", CRASHED: "💥"}.get(self.status, "•")

    @property
    def one_line(self) -> str:
        """一行写清这条用例：「第 2 条 · user=alice、pwd=abc → 密码太短 — 通过」。"""
        return f"第 {self.index} 条 · {self.case.title} — {self.status}"


@dataclass(frozen=True)
class Proof:
    """可实现性证明。``verdict`` 是结论，``detail`` 是给人看的依据。

    ``cases`` 是逐条用例的结果（没给用例时为空）；``inputs`` / ``outputs`` / ``steps``
    取的是**第一条用例**那次运行 —— 多组输入时请以 ``cases`` 为准。
    """

    ok: bool
    verdict: str
    detail: str
    realized: Realized
    inputs: dict[str, Any] = field(default_factory=dict)
    outputs: dict[str, Any] = field(default_factory=dict)
    steps: int = 0
    events: int = 0
    error: str = ""
    expected: str = ""
    cases: tuple[CaseResult, ...] = ()
    coverage: Coverage = field(default_factory=Coverage)

    @property
    def runnable(self) -> bool:
        """能不能跑到底。

        **"结果不符"也算跑到底**——它跑完了，只是输出不对（旧版这里把两者混在一起，
        界面上会给出"没跑到底"的红标，与实际相反）。真正跑不完的是诊断卡住 / 执行抛错。
        """
        if self.cases:
            return all(item.ran for item in self.cases)
        return self.ok

    @property
    def case_summary(self) -> str:
        """`5 条用例 3 条通过`（没有用例时是空串）。"""
        if not self.cases:
            return ""
        total = len(self.cases)
        passed = sum(1 for item in self.cases if item.passed)
        if passed == total:
            return f"{total} 条用例全部通过"
        ran = sum(1 for item in self.cases if item.status == RAN)
        parts = [f"{total} 条用例 {passed} 条通过"]
        if ran:
            parts.append(f"{ran} 条只跑了没验")
        return "，".join(parts)


# ---------------------------------------------------------------- 识别


def _text_of(node: Any) -> str:
    """功能块里那句人话。占位赋值取引号里的原文，否则取整行。"""
    raw = str(node.params.get("assign") or "")
    match = _QUOTED_TAIL.search(raw)
    if is_placeholder_assign(raw) and match:
        return match.group(2).strip()
    if parse_assignment(raw) is not None:
        return ""  # 本来就是语句，不是功能块
    # 走不到这里也兜住：`注册` 这种纯文字直接就是功能名
    return raw.strip().rstrip("。.、，,")


def parse_spec(spec: str) -> tuple[str, str]:
    """把「冒号后面那句描述」翻成可执行条件。返回（条件, 读不懂的原因）。

    **认不出就报错，不猜**（这是全项目的一条铁律）。认得的只有两类：

    1. 固定句式白名单：`密码至少 8 位`、`用户名不能为空`、`用户名至少 2 位`；
    2. 直接写表达式：`len(pwd) >= 8`（要过引擎的表达式白名单）。

    两类可以用 `，` / `,` / `、` / `and` / `且` 串起来，逐句翻译后拼成 `and` 链。
    """
    text = (spec or "").strip()
    if not text:
        return "", ""

    parts = [p.strip() for p in _CONJ.split(text) if p.strip()]
    conditions: list[str] = []
    for part in parts:
        matched = False
        for pattern, template in _SENTENCES:
            found = pattern.search(part)
            if found:
                conditions.append(template.format(n=found.group(1)))
                matched = True
                break
        if matched:
            continue
        found = _NOT_EMPTY.search(part)
        if found:
            var = "user" if found.group(1) == "用户名" else "pwd"
            conditions.append(f"len({var}) >= 1")
            continue
        if not _LOOKS_LIKE_COND.search(part):
            # 只有裸名字没有运算符：几乎一定是散文（"先校验再存库"会被解析成一个变量名）。
            # 表达式校验放它过去，人却读不懂它——这种情况必须报错。
            return "", f"描述里这段我读不懂：『{part}』"
        try:  # 这句是不是直接写的表达式？
            validate_expression(part)
        except Exception:  # noqa: BLE001 - ExpressionError，原话转成"读不懂"
            return "", f"描述里这段我读不懂：『{part}』"
        conditions.append(f"({part})")

    return " and ".join(conditions), ""


def detect_functions(graph: FlowGraph) -> list[FunctionBlock]:
    """找出图上**按文档顺序**出现的功能块。

    判定只有一条：这个处理框的文字**不是一条能执行的赋值**。
    画板会把不懂的框转成 `step3 = '登录'` 占位，手写 IR 里可能直接就是 `登录`，
    两种都认。

    `注册：密码至少 8 位` 这种带描述的形式，按第一个冒号切成「功能名 + 描述」。
    """
    blocks: list[FunctionBlock] = []
    for node in graph.nodes:
        if node.kind is not NodeKind.PROCESS:
            continue
        text = _text_of(node)
        if not text:
            continue
        head, _, tail = text.partition("：") if "：" in text else text.partition(":")
        name, spec = (head.strip(), tail.strip()) if tail else (text.strip(), "")
        condition, problem = parse_spec(spec)
        blocks.append(
            FunctionBlock(
                node_id=node.id,
                name=name,
                raw=str(node.params.get("assign") or ""),
                spec=spec,
                condition=condition,
                problem=problem,
            )
        )
    return blocks


def _rule_of(name: str) -> str:
    lowered = name.lower()
    for keywords, key in _RULES:
        if any(word in lowered for word in keywords):
            return key
    return ""


def foreign_nodes(graph: FlowGraph, blocks: list[FunctionBlock]) -> list[str]:
    """除了功能块之外，图上还有哪些"真节点"。

    为什么要问这个：展开只按功能块的顺序重排流程，**原图里的判断框 / 语句框
    会被丢掉**。悄悄丢掉用户画的框是最坏的一种失败（他会以为想法被完整翻译了），
    所以混用写法一律拒绝，让用户先把写法统一。

    ``START`` / ``END`` 不算——它们是骨架，永远存在；``INPUT`` 也不算——它只是在说
    "这个变量要问人"，展开时会原样保留在最前面（功能块要用的输入就不再重复问）。
    """
    function_ids = {b.node_id for b in blocks}
    return [
        node.id
        for node in graph.nodes
        if node.kind
        not in (NodeKind.START, NodeKind.END, NodeKind.INPUT)
        and node.id not in function_ids
    ]


# ---------------------------------------------------------------- 片段


@dataclass
class _Frag:
    """一段可执行流程：节点 + 边 + 唯一入口/出口 + 声明。"""

    nodes: list[dict[str, Any]]
    edges: list[tuple[str, str, str | None]]
    entry: str
    exit: str
    reads: tuple[str, ...] = ()
    declares: dict[str, dict[str, Any]] = field(default_factory=dict)
    origin: str = "rule"
    detail: str = ""
    ignored: str = ""  # 有描述但本规则用不上时，把原因记在这里（不许静默忽略）

    def node_ids(self) -> tuple[str, ...]:
        return tuple(n["id"] for n in self.nodes)


def _with_extra(base: str, extra: str) -> str:
    """把用户描述里的条件**追加**到默认规则上（是加严，不是替换）。

    为什么是追加不是替换：默认规则保证"每个问过的输入都被用到"——一旦允许整条替换，
    用户写 `len(pwd) >= 8` 就可能把 `user` 变成从未使用的入参，往返门禁立刻红
    （读入器按"用到的参数"重建契约）。追加既保住了不变式，也符合直觉：
    "密码至少 8 位"是在默认要求上再加一条。
    """
    return f"{base} and ({extra})" if extra else base


def _proc(nid: str, assign: str, label: str = "") -> dict[str, Any]:
    return {"id": nid, "kind": "PROCESS", "params": {"assign": assign}, "label": label}


def _cond(nid: str, expr: str) -> dict[str, Any]:
    return {"id": nid, "kind": "CONDITION", "params": {"expr": expr}}


def _inp(nid: str, var: str) -> dict[str, Any]:
    return {"id": nid, "kind": "INPUT", "params": {"var": var}, "label": f"输入 {var}"}


def _out(nid: str, expr: str) -> dict[str, Any]:
    return {"id": nid, "kind": "OUTPUT", "params": {"expr": expr}}


def _fragment_register(prefix: str, name: str, provided: set[str], extra: str = "") -> _Frag:
    """注册：问用户名密码 → 判长度 → 分支给结论 → 记下"已注册"。"""
    asks = [var for var in ("user", "pwd") if var not in provided]
    nodes: list[dict[str, Any]] = [_inp(f"{prefix}_{var}", var) for var in asks]
    if not nodes:
        nodes.append(_proc(f"{prefix}_ready", "step_ready = 1"))
    edges: list[tuple[str, str, str | None]] = [
        (left["id"], right["id"], None) for left, right in zip(nodes, nodes[1:], strict=False)
    ]
    entry, tail = nodes[0]["id"], nodes[-1]["id"]

    nodes += [
        _proc(f"{prefix}_name", "name_len = len(user)"),
        _proc(f"{prefix}_len", "pwd_len = len(pwd)"),
        _cond(f"{prefix}_ok", _with_extra("pwd_len >= 6 and name_len >= 1", extra)),
        _proc(f"{prefix}_good", "msg = '注册成功'"),
        _proc(f"{prefix}_bad", "msg = '密码太短'"),
        _proc(f"{prefix}_mark_ok", "registered = True"),
        _proc(f"{prefix}_mark_bad", "registered = False"),
        _out(f"{prefix}_show", "msg"),
    ]
    edges += [
        (tail, f"{prefix}_name", None),
        (f"{prefix}_name", f"{prefix}_len", None),
        (f"{prefix}_len", f"{prefix}_ok", None),
        (f"{prefix}_ok", f"{prefix}_good", "True"),
        (f"{prefix}_ok", f"{prefix}_bad", "False"),
        (f"{prefix}_good", f"{prefix}_mark_ok", None),
        (f"{prefix}_bad", f"{prefix}_mark_bad", None),
        (f"{prefix}_mark_ok", f"{prefix}_show", None),
        (f"{prefix}_mark_bad", f"{prefix}_show", None),
    ]
    return _Frag(
        nodes=nodes,
        edges=edges,
        entry=entry,
        exit=f"{prefix}_show",
        reads=tuple(asks),
        declares={
            "user": {"type": "str", "default": ""},
            "pwd": {"type": "str", "default": ""},
            "pwd_len": {"type": "int", "default": 0},
            "name_len": {"type": "int", "default": 0},
            "msg": {"type": "str", "default": ""},
            "registered": {"type": "bool", "default": False},
        },
        detail="问用户名密码 → 判密码长度与用户名非空 → 分支给出结论，并记下是否注册成功",
    )


def _fragment_login(
    prefix: str, name: str, provided: set[str], written: set[str], extra: str = ""
) -> _Frag:
    """登录：复用已给的账号密码，按"是否已注册"给结论。"""
    nodes: list[dict[str, Any]] = []
    edges: list[tuple[str, str, str | None]] = []
    asks: list[str] = []
    for var in ("user", "pwd"):
        if var not in provided:
            nodes.append(_inp(f"{prefix}_{var}", var))
            asks.append(var)
    if not nodes:
        nodes.append(_proc(f"{prefix}_ready", "step_ready = 1"))
    for left, right in zip(nodes, nodes[1:], strict=False):
        edges.append((left["id"], right["id"], None))

    tail = nodes[-1]["id"]
    nodes += [
        _proc(
            f"{prefix}_check",
            "login_ok = " + _with_extra("registered and len(user) >= 1 and len(pwd) >= 1", extra),
        ),
        _cond(f"{prefix}_gate", "login_ok"),
        _proc(f"{prefix}_yes", "msg = '登录成功'"),
        _proc(f"{prefix}_no", "msg = '请先注册'"),
        _out(f"{prefix}_show", "msg"),
    ]
    edges += [
        (tail, f"{prefix}_check", None),
        (f"{prefix}_check", f"{prefix}_gate", None),
        (f"{prefix}_gate", f"{prefix}_yes", "True"),
        (f"{prefix}_gate", f"{prefix}_no", "False"),
        (f"{prefix}_yes", f"{prefix}_show", None),
        (f"{prefix}_no", f"{prefix}_show", None),
    ]
    detail = "复用已有账号密码 → 查「是否已注册」→ 给出登录结论"
    if "registered" not in written:
        detail += "（这张图没有注册步骤，registered 用了初始值）"
    return _Frag(
        nodes=nodes,
        edges=edges,
        entry=nodes[0]["id"],
        exit=f"{prefix}_show",
        reads=tuple(asks),
        declares={
            "login_ok": {"type": "bool", "default": False},
            "msg": {"type": "str", "default": ""},
            **({"user": {"type": "str", "default": ""}} if "user" in asks else {}),
            **({"pwd": {"type": "str", "default": ""}} if "pwd" in asks else {}),
        },
        detail=detail,
    )


def _fragment_validate(prefix: str, name: str, provided: set[str], extra: str = "") -> _Frag:
    """校验：问一个值 → 判非空且不太短 → 输出结论。"""
    nodes: list[dict[str, Any]] = []
    edges: list[tuple[str, str, str | None]] = []
    asks: list[str] = []
    if "value" not in provided:
        nodes.append(_inp(f"{prefix}_in", "value"))
        asks.append("value")
    else:
        nodes.append(_proc(f"{prefix}_ready", "step_ready = 1"))

    nodes += [
        _proc(f"{prefix}_len", "value_len = len(value)"),
        _cond(f"{prefix}_ok", _with_extra("value_len >= 1", extra)),
        _proc(f"{prefix}_yes", "msg = '校验通过'"),
        _proc(f"{prefix}_no", "msg = '校验不通过'"),
        _out(f"{prefix}_show", "msg"),
    ]
    edges += [
        (nodes[0]["id"], f"{prefix}_len", None),
        (f"{prefix}_len", f"{prefix}_ok", None),
        (f"{prefix}_ok", f"{prefix}_yes", "True"),
        (f"{prefix}_ok", f"{prefix}_no", "False"),
        (f"{prefix}_yes", f"{prefix}_show", None),
        (f"{prefix}_no", f"{prefix}_show", None),
    ]
    return _Frag(
        nodes=nodes,
        edges=edges,
        entry=nodes[0]["id"],
        exit=f"{prefix}_show",
        reads=tuple(asks),
        declares={
            "value": {"type": "str", "default": ""},
            "value_len": {"type": "int", "default": 0},
            "msg": {"type": "str", "default": ""},
        },
        detail="取一个值 → 判长度 → 输出校验结论",
    )


def _fragment_compute(prefix: str, name: str, provided: set[str]) -> _Frag:
    """计算：问 n → 累加 1 到 n → 输出和。"""
    nodes: list[dict[str, Any]] = []
    edges: list[tuple[str, str, str | None]] = []
    if "n" not in provided:
        nodes.append(_inp(f"{prefix}_in", "n"))
    else:
        nodes.append(_proc(f"{prefix}_ready", "step_ready = 1"))
    nodes += [
        _proc(f"{prefix}_init", f"{prefix}_total = 0"),
        _proc(f"{prefix}_i", f"{prefix}_i = 1"),
        {"id": f"{prefix}_loop", "kind": "WHILE", "params": {"expr": f"{prefix}_i <= n"},
         "label": f"{prefix}_i <= n ?"},
        _proc(f"{prefix}_body", f"{prefix}_total = {prefix}_total + {prefix}_i"),
        _proc(f"{prefix}_step", f"{prefix}_i = {prefix}_i + 1"),
        _out(f"{prefix}_show", f"{prefix}_total"),
    ]
    edges += [
        (nodes[0]["id"], f"{prefix}_init", None),
        (f"{prefix}_init", f"{prefix}_i", None),
        (f"{prefix}_i", f"{prefix}_loop", None),
        (f"{prefix}_loop", f"{prefix}_body", "True"),
        (f"{prefix}_body", f"{prefix}_step", None),
        (f"{prefix}_step", f"{prefix}_loop", None),
        (f"{prefix}_loop", f"{prefix}_show", "False"),
    ]
    return _Frag(
        nodes=nodes,
        edges=edges,
        entry=nodes[0]["id"],
        exit=f"{prefix}_show",
        reads=() if "n" in provided else ("n",),
        declares={
            "n": {"type": "int", "default": 0},
            f"{prefix}_total": {"type": "int", "default": 0},
            f"{prefix}_i": {"type": "int", "default": 0},
        },
        detail="读入 n → 用循环累加 1 到 n → 输出和",
    )


def _fragment_placeholder(prefix: str, name: str) -> _Frag:
    """认不出的功能：能跑，但输出明确写着「占位」。"""
    text = name.replace("'", "’")
    return _Frag(
        nodes=[
            _proc(f"{prefix}_todo", f"msg = '{text}：占位'"),
            _out(f"{prefix}_show", "msg"),
        ],
        edges=[(f"{prefix}_todo", f"{prefix}_show", None)],
        entry=f"{prefix}_todo",
        exit=f"{prefix}_show",
        declares={"msg": {"type": "str", "default": ""}},
        origin="placeholder",
        detail="认不出这句功能名，先放一段占位输出——跑得通，但不代表想法已经实现",
    )


def _fragment_for(block: FunctionBlock, provided: set[str], written: set[str]) -> tuple[_Frag, str]:
    """按功能名挑规则；挑不到给占位。返回（片段, 命中的规则名）。

    ``block.condition`` 只在规则接得住时才会被用上；接不住（占位 / 计算）就记进
    ``ignored``，让结论降级、界面点名——**绝不静默丢掉用户写的那句话**。
    """
    prefix = "f_" + re.sub(r"[^0-9A-Za-z_\u4e00-\u9fff]", "", block.node_id)
    key = _rule_of(block.name)
    extra = block.condition
    if key == "register":
        return _fragment_register(prefix, block.name, provided, extra), key
    if key == "login":
        return _fragment_login(prefix, block.name, provided, written, extra), key
    if key == "validate":
        return _fragment_validate(prefix, block.name, provided, extra), key
    if key == "compute":
        frag = _fragment_compute(prefix, block.name, provided)
        if extra:
            frag.ignored = "「计算」这类功能暂时接不住追加条件，这句描述没被采用"
        return frag, key
    frag = _fragment_placeholder(prefix, block.name)
    if extra:
        frag.ignored = "这是占位功能，描述里的条件没被采用"
    return frag, ""


# ---------------------------------------------------------------- 组装


def _order(graph: FlowGraph, blocks: list[FunctionBlock]) -> list[FunctionBlock]:
    """功能块的执行顺序：从 START 出发能到的按到达顺序，剩下按文档顺序追加。"""
    by_id = {b.node_id: b for b in blocks}
    if not by_id:
        return []
    start = next((n.id for n in graph.nodes if n.kind is NodeKind.START), "")
    ordered: list[str] = []
    seen: set[str] = set()
    queue = [start] if start else []
    while queue:
        current = queue.pop(0)
        if current in seen:
            continue
        seen.add(current)
        if current in by_id:
            ordered.append(current)
            continue  # 进了功能块就不再顺着它往下走（它的出边会接到下一个功能）
        for edge in graph.out_edges(current):
            if edge.label == "False":
                continue  # 判断的假支通常是"否则"，功能顺序按真支
            queue.append(edge.to)
    leftover = [b.node_id for b in blocks if b.node_id not in ordered]
    return [by_id[nid] for nid in ordered + leftover]


def realize(graph: FlowGraph) -> Realized | None:
    """把功能块展开成一张能跑的图。没有功能块时返回 ``None``（它本来就是程序）。"""
    if graph.domain is not Domain.FLOWCHART:
        return None
    blocks = detect_functions(graph)
    if not blocks:
        return None
    if foreign_nodes(graph, blocks):
        return None  # 混用写法：调用方要先拒绝（见 prove），这里也不猜

    payload: dict[str, Any] = {
        "schema_version": graph.schema_version,
        "domain": "flowchart",
        "name": graph.name,
        "nodes": [{"id": "start", "kind": "START", "label": "开始"}],
        "edges": [],
        "variables": dict(graph.variables),
        "provenance": dict(graph.provenance),
    }
    nodes: list[dict[str, Any]] = payload["nodes"]
    edges: list[dict[str, Any]] = payload["edges"]
    expanded: list[Expanded] = []
    tail = "start"

    # 用户自己画的输入框先接在最前面，并当成"已经给过"——功能块不会再重复问一遍
    kept = [n for n in graph.nodes if n.kind is NodeKind.INPUT]
    for node in kept:
        nodes.append({"id": node.id, "kind": "INPUT", "label": node.label,
                      "params": dict(node.params)})
        edges.append({"from": tail, "to": node.id})
        tail = node.id
    provided: set[str] = {str(n.params.get("var") or "") for n in kept} - {""}
    written: set[str] = set()

    for block in _order(graph, blocks):
        frag, _rule = _fragment_for(block, provided, written)
        nodes.extend(frag.nodes)
        for left, right, label in frag.edges:
            edge: dict[str, Any] = {"from": left, "to": right}
            if label:
                edge["label"] = label
                edge["type"] = "conditional"
            edges.append(edge)
        edges.append({"from": tail, "to": frag.entry})
        tail = frag.exit

        for var, decl in frag.declares.items():
            payload["variables"].setdefault(var, decl)
        provided.update(frag.reads)
        written.update(frag.declares)
        expanded.append(
            Expanded(
                node_id=block.node_id,
                name=block.name,
                origin=frag.origin,
                produced=frag.node_ids(),
                asks=frag.reads,
                detail=frag.detail,
                spec=block.spec,
                problem=block.problem or frag.ignored,
            )
        )

    nodes.append({"id": "end", "kind": "END", "label": "结束"})
    edges.append({"from": tail, "to": "end"})

    notes = ["展开是内联的：每个功能都变成了真框，能接着改，不是黑箱"]
    if len(expanded) > 1:
        notes.append("功能之间用变量传递结果（如 registered），所以顺序有语义，不要随意调换")

    return Realized(graph=parse_graph(payload), functions=tuple(expanded), notes=tuple(notes))


# ---------------------------------------------------------------- 试跑


def _show(value: Any) -> str:
    """把输出值显示成人能抄的样子（与出题模块同一口径：整数不带小数点）。"""
    if isinstance(value, bool):
        return "真" if value else "假"
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    return str(value)


def _matches(expected: str, outputs: dict[str, Any]) -> str:
    """期望值命中了哪一条输出（没命中返回空串）。

    口径是"**任意一条输出**对上就算"：一张图可能输出三行（注册成功、登录成功…），
    用户只想验其中一句，不该逼他把全部输出都写下来。
    """
    want = expected.strip().strip("'\"")
    if not want:
        return ""
    for key, value in outputs.items():
        if _show(value).strip() == want:
            return key
    return ""


def _trial_inputs(graph: FlowGraph) -> dict[str, Any]:
    """给每个 INPUT 变量挑一个"看得出东西"的试跑值。

    不用变量声明里的 ``default``：多数图的默认值是 0，而 0 常让循环一次都不进
    （``sum_to_n`` 在 n=0 时一步都不算），跑通了也证明不了什么。
    """
    wants = [n.params.get("var") for n in graph.nodes if n.kind is NodeKind.INPUT]
    inputs: dict[str, Any] = {}
    for var in wants:
        if not var or var in inputs:
            continue
        decl = graph.variables.get(var) or {}
        kind = str(decl.get("type") or "int")
        inputs[var] = _TRIAL.get(kind, 5)
    return inputs


def _coerce_origin(raw: Any, index: int) -> str:
    """校验 ``origin``。**只认三个值，写错就报错。**

    默认成 ``user`` 而不是默认成 ``witness``：这两者错了的方向不一样 ——
    把机器补的说成"自己写的"，用户会以为覆盖是自己想全的；反过来只是让看板保守一点。
    但"写了一个谁都不认识的值"必须拦下来：那意味着调用方以为自己标上了，实际没有。
    """
    if raw is None or raw == "":
        return ORIGIN_USER
    text = str(raw).strip()
    if text in ORIGINS:
        return text
    raise ValueError(
        f"第 {index} 条用例的 origin 写成了 {raw!r}，只认 {' / '.join(ORIGINS)}。"
        "它标记「这组输入是谁挑的」——写错了，覆盖看板的账就是假的。"
    )


def _coerce_case(raw: Any, index: int) -> Case:
    """把调用方给的用例统一成 ``Case``。**认不出就报错，不猜。**

    接受三种写法：``Case``、``{"inputs": {...}, "expect": "..."}``、``(inputs, expect)``。
    直接给一个纯字典（``{"user": "alice"}``）也当成 inputs —— 那是最顺手的写法，
    但它**没有** ``inputs`` / ``expect`` 这两个键时才成立，免得把 `expect` 当变量名。
    """
    if isinstance(raw, Case):
        return raw
    if isinstance(raw, dict):
        if "inputs" in raw or "expect" in raw:
            given = raw.get("inputs") or {}
            if not isinstance(given, dict):
                raise ValueError(f"第 {index} 条用例的 inputs 不是键值对：{given!r}")
            return Case(
                inputs=dict(given),
                expect=str(raw.get("expect") or ""),
                label=str(raw.get("label") or ""),
                origin=_coerce_origin(raw.get("origin"), index),
            )
        return Case(inputs=dict(raw))
    if isinstance(raw, (tuple, list)) and len(raw) == 2:
        given, expect = raw
        if given is not None and not isinstance(given, dict):
            raise ValueError(f"第 {index} 条用例的输入不是键值对：{given!r}")
        return Case(inputs=dict(given or {}), expect=str(expect or ""))
    raise ValueError(
        f"第 {index} 条用例读不懂：{raw!r}"
        "（要么给 Case，要么给 {'inputs': 字典, 'expect': '期望'}，要么给 (输入, 期望)）"
    )


def _plan_cases(
    cases: Sequence[Any] | None, inputs: dict[str, Any] | None, expect: str
) -> list[Case]:
    """决定这次要跑几条用例、分别是什么。

    ``cases`` 优先；只给了 ``expect`` 时等价于"一条用例复用那组 inputs"（旧调用方式）。

    **只给 inputs 不给 expect 时不造用例**：那是一次普通的试跑，结论该走三段
    （可实现 / 部分可实现），不该被记成"1 条用例"。
    """
    if cases:
        return [_coerce_case(raw, index) for index, raw in enumerate(cases, start=1)]
    if (expect or "").strip():
        return [Case(inputs=dict(inputs or {}), expect=expect.strip())]
    return []


def _run_case(
    target: FlowGraph, case: Case, defaults: dict[str, Any], index: int, holes: int = 0
) -> CaseResult:
    """跑一条用例并判定。**不抛**：跑挂了就是 ``跑不通`` 这条状态。"""
    # 用例只给一部分输入时，剩下的仍然拿试跑值补上（与单条试跑同一口径）
    trial = {**defaults, **case.inputs}
    result = execute_graph(target, trial)
    trace = trace_from_events(
        index, result.events, result.events_truncated, origin=case.origin
    )
    if not result.success:
        return CaseResult(
            index=index,
            case=case,
            status=CRASHED,
            detail=f"跑到一半断了：{result.error}",
            inputs=trial,
            steps=result.steps,
            events=len(result.events),
            error=str(result.error or ""),
            trace=trace,
        )

    outputs = dict(result.outputs)
    actual = "、".join(_show(value) for value in outputs.values()) or "（没有输出）"
    common = dict(
        index=index,
        case=case,
        inputs=trial,
        outputs=outputs,
        steps=result.steps,
        events=len(result.events),
        actual=actual,
        trace=trace,
    )

    if not case.has_expect:
        return CaseResult(
            status=RAN,
            detail=(
                f"跑得通（{result.steps} 步），但这条用例没给期望输出 —— "
                "只证明了这组输入跑得下去，没验结果。"
            ),
            **common,
        )

    hit = _matches(case.expect, outputs)
    if not hit:
        return CaseResult(
            status=MISSED,
            detail=(
                f"程序跑得通（{result.steps} 步），但结果不对：你期望「{case.expect.strip()}」，"
                f"跑出来是 {actual}。"
            ),
            error="期望输出未出现",
            **common,
        )

    note = f"（命中的是 {hit} 那条输出）"
    if holes:
        note += f"；另有 {holes} 个功能还是占位，这条期望只证明了它们之前的部分"
    return CaseResult(
        status=PASSED,
        hit=hit,
        detail=f"跑出「{_show(outputs[hit])}」，与你给的期望一致{note}（{result.steps} 步）。",
        **common,
    )


def _skeleton_proof(
    display: Realized,
    *,
    inputs: dict[str, Any],
    outputs: dict[str, Any],
    steps: int,
    events: int,
    cases: tuple[CaseResult, ...] = (),
    coverage: Coverage | None = None,
) -> Proof:
    """没给期望值时的三段结论：可实现 / 部分可实现（占位、描述没被采纳）。"""
    holes = display.placeholders
    blocked = [f for f in display.functions if f.problem]
    common = dict(
        realized=display,
        inputs=inputs,
        outputs=outputs,
        steps=steps,
        events=events,
        cases=cases,
        coverage=coverage or Coverage(),
    )
    if holes or blocked:
        reasons: list[str] = []
        if holes:
            reasons.append("占位：" + "、".join(f.name for f in holes))
        if blocked:
            reasons.append("描述没被采纳：" + "、".join(f.name for f in blocked))
        return Proof(
            ok=True,
            verdict="部分可实现",
            detail=(
                f"骨架跑通了（{steps} 步），但有几处没兑现 —— {'；'.join(reasons)}。"
                "把它们写清楚，才算真的可实现。"
            ),
            **common,
        )
    if not display.functions:
        return Proof(
            ok=True,
            verdict="可实现",
            detail=f"这张图本来就是程序（没有功能块），直接跑到底（{steps} 步）。",
            **common,
        )
    return Proof(
        ok=True,
        verdict="可实现",
        detail=f"全部功能都有真逻辑，跑到底（{steps} 步），试跑输入见下。",
        **common,
    )


def _verdict_of_cases(display: Realized, results: tuple[CaseResult, ...]) -> Proof:
    """把逐条结果汇总成一个结论。**先看通过数，再看挂在哪。**

    优先级是刻意这么排的：``全部通过`` → ``部分通过`` → ``有跑挂`` → ``与预期不符``
    → ``一条都没验（只是都跑通了）``。挂掉的排在"不符"前面，因为"跑不下去"比
    "结果不对"更严重，不能因为另一条只是结果不对就说成"与预期不符"。
    """
    total = len(results)
    passed = sum(1 for item in results if item.passed)
    missed = sum(1 for item in results if item.status == MISSED)
    crashed = sum(1 for item in results if item.status == CRASHED)
    first = results[0]
    coverage = analyze(
        display.graph, [item.trace for item in results if item.trace is not None]
    )
    common = dict(
        realized=display,
        inputs=first.inputs,
        outputs=first.outputs,
        steps=sum(item.steps for item in results),
        events=sum(item.events for item in results),
        cases=results,
        coverage=coverage,
    )

    if total == 1:
        only = results[0]
        if only.status == PASSED:
            return Proof(ok=True, verdict="已验证", detail=only.detail,
                         expected=only.case.expect, **common)
        if only.status == MISSED:
            return Proof(ok=False, verdict="与预期不符", detail=only.detail,
                         expected=only.case.expect, error=only.error, **common)
        if only.status == CRASHED:
            return Proof(ok=False, verdict="不可实现", detail=only.detail,
                         error=only.error, **common)
        # 只给了输入、没给期望：退回三段结论（跑通了但什么都没验）
        return _skeleton_proof(
            display,
            inputs=only.inputs,
            outputs=only.outputs,
            steps=only.steps,
            events=only.events,
            cases=results,
            coverage=coverage,
        )

    head = f"{total} 条用例：{passed} 条通过"
    if missed:
        head += f"、{missed} 条不符"
    if crashed:
        head += f"、{crashed} 条跑不通"
    rest = total - passed - missed - crashed
    if rest:
        head += f"、{rest} 条只跑了没验"

    if passed == total:
        note = ""
        holes = display.placeholders
        if holes:
            names = "、".join(item.name for item in holes)
            note = (
                f"但有 {len(holes)} 个功能还是占位（{names}），"
                "这些用例只证明了它们之前的部分——别把「用例全过」读成「功能都实现了」。"
            )
        return Proof(
            ok=True,
            verdict="已验证",
            detail=f"{head}。每一组输入都跑出了你要的结果。{note}",
            **common,
        )
    if passed:
        # 这里的措辞要分清两种"没全过"：真的不对 vs 只是没给期望。
        # 后者一条都没错，却让人去"检查期望是否写错"，是白折腾 —— 而且会让人怀疑自己的图。
        if missed or crashed:
            tail = "没通过的那几条先看两件事：期望值是否写错，功能描述里的条件是否真的写进去了。"
        else:
            tail = (
                "没有失败的，但那几条只跑了没验（没给期望输出）—— 它们不算通过；"
                "想全验完就给它们各写一句期望。"
            )
        return Proof(
            ok=False,
            verdict="部分验证通过",
            detail=f"{head}。{tail}",
            **common,
        )
    if crashed:
        return Proof(
            ok=False,
            verdict="不可实现",
            detail=f"{head}。有输入会让程序跑不下去 —— 先看那几条用例的报错，再去「人工校正」。",
            error="有用例跑不通",
            **common,
        )
    if missed:
        return Proof(
            ok=False,
            verdict="与预期不符",
            detail=f"{head}。程序是通的，但没有一组输入跑出你要的结果。",
            error="期望输出未出现",
            **common,
        )
    return _skeleton_proof(
        display,
        inputs=first.inputs,
        outputs=first.outputs,
        steps=sum(item.steps for item in results),
        events=sum(item.events for item in results),
        cases=results,
        coverage=coverage,
    )


def prove(
    graph: FlowGraph,
    inputs: dict[str, Any] | None = None,
    expect: str = "",
    cases: Sequence[Any] | None = None,
) -> Proof:
    """验证"这张图能不能变成一个跑得起来的程序"，返回结论。**永不抛。**

    ``inputs`` 不给就自己挑（边界友好的试跑值）；给了就按用户给的跑。

    ``expect`` 是**期望输出**：给了就多一关——跑出来的任意一条输出与它相等才算"已验证"。
    这是把"可实现"升级成"可验证"的唯一办法：没有期望值，系统只能证明"骨架跑得通"
    （对照 `docs/已知边界.md` #62）。

    ``cases`` 是**多条验收用例**（``Case`` / ``{"inputs":…, "expect":…}`` / ``(输入, 期望)``），
    给了就逐条跑、逐条判，``Proof.cases`` 带每条的结论。``cases`` 与 ``expect`` 同时给时
    以 ``cases`` 为准（``inputs`` / ``expect`` 被忽略）。

    **只给 inputs 不给 expect 不算一条用例**：那是一次普通试跑，结论走三段。
    用例的价值全在"期望值"上 —— 没有期望值，多跑几组也只是多跑了几组。
    """
    realized = realize(graph)
    target = realized.graph if realized else graph
    display = realized or Realized(graph=graph, functions=())

    blocks = detect_functions(graph) if graph.domain is Domain.FLOWCHART else []
    foreign = foreign_nodes(graph, blocks) if blocks else []
    if blocks and foreign:
        # 混用：展开必然丢框，所以不展开也不假装能跑——把选择权交回用户
        names = "、".join(foreign[:3]) + ("…" if len(foreign) > 3 else "")
        return Proof(
            ok=False,
            verdict="不可实现",
            detail=(
                f"这张图里既有功能框（{blocks[0].name} 这种）又有普通框（{names}）。"
                "两种写法混在一起时，展开会丢掉那些普通框——先统一成一种："
                "要么每块都写功能名，要么每块都写语句。"
            ),
            realized=display,
            error="写法混用",
        )

    issues = [i for i in validate_graph(target) if i.severity == "error"]
    if issues:
        first = issues[0]
        where = "展开后" if realized else "图里"
        return Proof(
            ok=False,
            verdict="不可实现",
            detail=(
                f"{where}有 {len(issues)} 个结构问题，卡在「{first.node_id or '图级'}」："
                f"{first.message}（{first.code}）"
            ),
            realized=display,
            error=first.message,
        )

    # 用户给了就按他给的，**没给的仍然补试跑值**。
    # 早期写成 `inputs or _trial_inputs(...)`，结果 `-i pwd=xxx` 只给一个变量时，
    # 另一个变量会退回声明里的默认值（空串），于是分支莫名其妙全走失败侧。
    defaults = _trial_inputs(target)

    try:
        plan = _plan_cases(cases, inputs, expect)
    except ValueError as exc:  # 用例写法读不懂：说清楚，不猜
        return Proof(
            ok=False,
            verdict="没验成",
            detail=f"用例没能解析：{exc}",
            realized=display,
            error=str(exc),
        )

    if plan:
        holes = len(display.placeholders)
        results = tuple(
            _run_case(target, case, defaults, index, holes)
            for index, case in enumerate(plan, start=1)
        )
        return _verdict_of_cases(display, results)

    trial = {**defaults, **(inputs or {})}
    result = execute_graph(target, trial)
    # 没写用例时的这次试跑也算一条路径：覆盖信息恰恰在这时最有用
    # （"你就这么一条输入，图里一半的分支都没走过"）。
    trial_trace = trace_from_events(
        TRIAL, result.events, result.events_truncated, origin=ORIGIN_TRIAL
    )
    coverage = analyze(target, [trial_trace])
    if not result.success:
        return Proof(
            ok=False,
            verdict="不可实现",
            detail=f"跑到一半断了：{result.error}",
            realized=display,
            inputs=trial,
            steps=result.steps,
            events=len(result.events),
            error=str(result.error or ""),
            coverage=coverage,
        )
    return _skeleton_proof(
        display,
        inputs=trial,
        outputs=dict(result.outputs),
        steps=result.steps,
        events=len(result.events),
        coverage=coverage,
    )
