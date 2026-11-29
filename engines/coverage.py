"""分支覆盖：这一组用例到底走过了图里的哪几条路（B18 续）。

## 它回答的那个问题

「5 条用例全过」到底证明了什么？答案是：**只证明了这 5 条路**。
注册的 `pwd_len >= 6` 有真有假两条分支，如果 5 条用例的密码都超过 6 位，
那条假分支一次都没被走过 —— 而它恰恰是最容易藏 bug 的地方（错误提示、回滚、
`registered = False` 之后的行为）。

所以这里不猜、不说"用例越多越好"，而是把**图的分支**和**走过的路径**对齐，
直接点名：哪条分支被走过了、被哪几条用例走的、哪条一次都没走。

## 数据从哪来

执行引擎的每个事件都带 `next_node`，所以「走过哪条边」是执行器**自己记下来的**，
不需要在表达式里埋点、也不需要第二次执行。`RunTrace` 就是一条路径的摘要。

## 三条边界（写在这里，也写进 docs/已知边界.md）

1. **只统计图里画出来的分支**：图里没有的判断（"密码要含大写字母"）这里看不到；
2. **事件流被截断时覆盖率不准**：长循环会把事件流截到前 N 条（`events_truncated`），
   那时"没走到的分支"可能只是没统计到 —— 所以 `truncated` 要跟着一起显示，
   不能拿一个失真的百分比去下结论；
3 **没走到 ≠ 错了**：有些分支被前面的条件挡住（比如"先判空再判长度"里的长度分支），
   任何输入都到不了。这类是**图的问题**，不是用例的问题。这里如实报"没走到"，
   不擅自判定它是坏图。

## 这条分支是谁走到的一（覆盖看板的来历）

`分支 4/4 走到` 可能有两种完全不同的来历：4 条用例都是你自己想的，或者其中 2 条是
系统按没走到的分支补出来的（`engines/witness.py`）。后者不是坏事，但**是两回事**：
补出来的那几条，输入是机器为了"踩到那条边"挑的，业务上还有没有别的等价输入
（空值、超长、重复提交）机器并不知道。把它混进一个 4/4 里，用户会以为"我自己想全了"。

所以每条路径都记着 `origin`（谁挑的输入）：``user`` 自己写的 / ``witness`` 补的 /
``trial`` 系统试跑。一条分支如果**被你自己的用例走过**就算你的；只在补出来的用例里
出现过，就明说是"靠补的"。这不是扣分，是把话说全。
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field, replace
from typing import Any

from ir import FlowGraph, NodeKind

__all__ = [
    "ORIGIN_TRIAL",
    "ORIGIN_USER",
    "ORIGIN_WITNESS",
    "Branch",
    "Coverage",
    "RunTrace",
    "analyze",
    "branches_of",
]

#: 会产生分叉的节点类型。`FOR` 不在此列：它的出边是"循环体 / 循环后"，但
#: 循环次数由 range 决定，没有"另一条分支"可谈（见 #74）。
_BRANCHING = (NodeKind.CONDITION, NodeKind.WHILE)

#: 走这条分支的用例编号里，0 表示"系统自己挑值的试跑"（还没写用例时）。
TRIAL = 0

#: 一条路径的记录者：谁挑的这组输入。**三选一，不许留空**。
ORIGIN_USER = "user"
ORIGIN_WITNESS = "witness"
ORIGIN_TRIAL = "trial"

#: 写进文件 / 传给 `prove` 时认的全部取值（别的值会被明确拒掉，不默认成 user）。
ORIGINS = (ORIGIN_USER, ORIGIN_WITNESS, ORIGIN_TRIAL)


@dataclass(frozen=True)
class RunTrace:
    """一条用例走过的路径。

    ``edges`` 是执行器记下来的 `(从, 到)` 对，重复出现只保留一次 ——
    覆盖关心"走到过没有"，不关心循环走了几轮（轮次看 `steps`）。

    ``origin`` 记这组输入是谁挑的（自己写的 / 补出来的 / 试跑）—— 看板靠它分账。
    """

    index: int
    visited: tuple[str, ...] = ()
    edges: tuple[tuple[str, str], ...] = ()
    truncated: bool = False
    origin: str = ORIGIN_USER

    @property
    def label(self) -> str:
        return "试跑" if self.index == TRIAL else f"第 {self.index} 条"


@dataclass(frozen=True)
class Branch:
    """一条分支 = 某个判断/循环节点的一条出边。"""

    node_id: str
    node_label: str
    kind: str
    label: str
    target: str
    taken_by: tuple[int, ...] = ()
    target_label: str = ""

    @property
    def taken(self) -> bool:
        return bool(self.taken_by)

    @property
    def name(self) -> str:
        """`判断 pwd_len >= 6 的 False 分支 → msg = '密码太短'`。"""
        head = f"{self.kind} {self.node_label}".strip()
        side = f" 的 {self.label} 分支" if self.label else " 的这条出边"
        tail = self.target_label or self.target
        return f"{head}{side} → {tail}"

    @property
    def who(self) -> str:
        """走过它的用例：`第 1、2 条` / `试跑` / 空串。"""
        if not self.taken_by:
            return ""
        if TRIAL in self.taken_by and len(self.taken_by) == 1:
            return "试跑"
        return "、".join(f"第 {index} 条" for index in self.taken_by if index != TRIAL) or "试跑"


@dataclass(frozen=True)
class Coverage:
    """一次运行（可能包含多条用例）覆盖到了哪些分支。"""

    branches: tuple[Branch, ...] = ()
    never_visited: tuple[str, ...] = ()
    labels: dict[str, str] = field(default_factory=dict)
    traces: tuple[RunTrace, ...] = ()
    truncated: bool = False

    @property
    def total(self) -> int:
        return len(self.branches)

    @property
    def covered(self) -> int:
        return sum(1 for item in self.branches if item.taken)

    @property
    def missing(self) -> tuple[Branch, ...]:
        return tuple(item for item in self.branches if not item.taken)

    @property
    def percent(self) -> float:
        return 100.0 if not self.total else round(self.covered * 100.0 / self.total)

    @property
    def complete(self) -> bool:
        """分支全走到了，且没有节点被漏掉。**没有运行数据时不算齐全。**"""
        if not self.traces:
            return False
        return not self.missing and not self.never_visited

    @property
    def empty(self) -> bool:
        """这张图没有分支也没有漏掉的节点（线性流程且都走到了）。"""
        return not self.branches and not self.never_visited

    def name_of(self, node_id: str) -> str:
        return self.labels.get(node_id) or node_id

    def origin_of(self, index: int) -> str:
        """第几号用例是谁挑的输入（``user`` / ``witness`` / ``trial``）。

        找不到那条 trace 时按 ``user`` 算：这是"宁可不算成补的"的那一侧 ——
        把用户的用例误标成机器补的，比反过来更伤（他会以为自己没想全）。
        """
        if index == TRIAL:
            return ORIGIN_TRIAL
        for trace in self.traces:
            if trace.index == index:
                return trace.origin
        return ORIGIN_USER

    def _origins_of(self, branch: Branch) -> set[str]:
        return {self.origin_of(index) for index in branch.taken_by}

    @property
    def mine(self) -> tuple[Branch, ...]:
        """**你自己写的用例**走到的分支（同时被补出来的走过也算你的）。"""
        return tuple(
            item for item in self.branches if item.taken and ORIGIN_USER in self._origins_of(item)
        )

    @property
    def borrowed(self) -> tuple[Branch, ...]:
        """**只靠补出来的用例**走到的分支 —— 覆盖数是够了，但输入不是你挑的。"""
        return tuple(
            item
            for item in self.branches
            if item.taken
            and ORIGIN_USER not in self._origins_of(item)
            and ORIGIN_WITNESS in self._origins_of(item)
        )

    @property
    def trial_only(self) -> tuple[Branch, ...]:
        """只有系统试跑走过、还没写用例的分支。"""
        return tuple(
            item
            for item in self.branches
            if item.taken and ORIGIN_USER not in self._origins_of(item)
            and ORIGIN_WITNESS not in self._origins_of(item)
        )

    def who_of(self, branch: Branch) -> str:
        """`第 1 条、第 2 条 · 补的` —— 补出来的那几条要跟着标一下。

        标的是"这组输入不是你挑的"，不是"这条用例不算数"：它照样证明那条边被走到了。
        """
        who = branch.who
        if not who:
            return ""
        origins = self._origins_of(branch)
        if ORIGIN_WITNESS in origins and ORIGIN_USER not in origins:
            return f"{who} · 补的"
        return who

    @property
    def dashboard(self) -> dict[str, int]:
        """看板用的四个数：自己写的 / 靠补的 / 只有试跑 / 没人走过。"""
        return {
            "mine": len(self.mine),
            "borrowed": len(self.borrowed),
            "trial_only": len(self.trial_only),
            "missing": len(self.missing),
        }

    @property
    def summary(self) -> str:
        """一句话：`分支 3/4 走到`（有靠补的就在后面挂一句，不藏起来）。"""
        if not self.branches:
            if self.never_visited:
                return f"这张图没有分支，但有 {len(self.never_visited)} 个框没被走到"
            return "这张图没有分支（线性流程），全走完了"
        head = f"分支 {self.covered}/{self.total} 走到"
        if self.borrowed:
            head += f"（其中 {len(self.borrowed)} 条只靠补出来的用例走到）"
        if self.never_visited:
            head += f"，{len(self.never_visited)} 个框没走到"
        return head

    @property
    def advice(self) -> str:
        """给人看的一句建议。**没走到的分支要点名**，否则等于没说。"""
        if self.missing:
            names = "；".join(item.name for item in self.missing[:3])
            more = f"（还有 {len(self.missing) - 3} 条）" if len(self.missing) > 3 else ""
            return f"这几条路一条用例都没走过：{names}{more}。给它们各写一条用例，才算真的验过。"
        if self.never_visited:
            names = "、".join(self.name_of(node) for node in self.never_visited[:3])
            more = f"（还有 {len(self.never_visited) - 3} 个）" if len(self.never_visited) > 3 else ""
            return f"这几个框一次都没被执行到：{names}{more}。先看它们是不是根本走不到。"
        if self.borrowed:
            names = "；".join(item.name for item in self.borrowed[:2])
            more = f"（还有 {len(self.borrowed) - 2} 条）" if len(self.borrowed) > 2 else ""
            return (
                f"这几条分支是靠补出来的用例走到的：{names}{more}。覆盖数够了，但那些输入是"
                "为了踩到那条边挑的 —— 业务上还有没有别的等价输入（空值、超长、重复提交），"
                "得你自己想。"
            )
        return "图里每条分支都至少走过一次。"


def _display_of(node: Any) -> str:
    """给人看的节点名：有 label 用 label，否则用它的**语义**（表达式 / 赋值 / 变量名）。

    为什么不用 id：`f_n0_ok` 这种 id 只对机器有意义，界面上跟用户说"判断 f_n0_ok 的
    False 分支没走过"，他得先回图里去找哪个框叫 f_n0_ok。用表达式就一眼认得出。
    """
    label = str(getattr(node, "label", "") or "").strip()
    if label:
        return label
    params = getattr(node, "params", {}) or {}
    for key in ("expr", "assign", "var", "prompt", "url"):
        value = str(params.get(key) or "").strip()
        if value:
            return value
    return node.id


def branches_of(graph: FlowGraph) -> tuple[Branch, ...]:
    """把图里所有"分叉点"列出来（每条出边一个 ``Branch``，``taken_by`` 先留空）。

    这一步**不看运行数据**，所以它能在"还没跑过"的时候用：
    补用例（``engines/witness.py``）要的正是"图上一共有哪些分支"，
    而不是"跑过之后还剩哪些" —— 后者是 ``analyze`` 的事。
    """
    labels = {node.id: _display_of(node) for node in graph.nodes}
    branches: list[Branch] = []
    for node in graph.nodes:
        if node.kind not in _BRANCHING:
            continue
        for edge in graph.out_edges(node.id):
            branches.append(
                Branch(
                    node_id=node.id,
                    node_label=labels.get(node.id, node.id),
                    kind="判断" if node.kind is NodeKind.CONDITION else "循环",
                    label=str(edge.label or ""),
                    target=edge.to,
                    target_label=labels.get(edge.to, edge.to),
                )
            )
    return tuple(branches)


def analyze(graph: FlowGraph, traces: list[RunTrace] | tuple[RunTrace, ...]) -> Coverage:
    """把「图的分支」和「用例走过的路径」对齐。

    `traces` 空列表时返回空覆盖（不是"全覆盖"——那是最危险的一种默认值）。
    """
    if not traces:
        return Coverage()

    hits: dict[tuple[str, str], list[int]] = defaultdict(list)
    visited: set[str] = set()
    for trace in traces:
        visited.update(trace.visited)
        for edge in trace.edges:
            if trace.index not in hits[edge]:
                hits[edge].append(trace.index)

    labels = {node.id: _display_of(node) for node in graph.nodes}
    branches = [
        replace(item, taken_by=tuple(sorted(hits.get((item.node_id, item.target), ()))))
        for item in branches_of(graph)
    ]

    # start / end 永远会被走到，留着它们只会让"没走到"的名单莫名其妙
    never = (
        tuple(
            node.id
            for node in graph.nodes
            if node.id not in visited and node.kind not in (NodeKind.START, NodeKind.END)
        )
        if traces
        else ()
    )
    return Coverage(
        branches=tuple(branches),
        never_visited=never,
        labels=labels,
        traces=tuple(traces),
        truncated=any(trace.truncated for trace in traces),
    )


def trace_from_events(
    index: int,
    events: list[Any],
    truncated: bool = False,
    origin: str = ORIGIN_USER,
) -> RunTrace:
    """把执行事件流压成一条 `RunTrace`（引擎那边只负责给事件，解释在这里）。

    用 ``next_node`` 而不是"相邻两个事件的节点"来还原边：截断/跳转的情况下
    相邻事件不一定是相邻节点，``next_node`` 是执行器当时真实的走法。

    `visited` 与 `edges` 都**去重**（保序）：覆盖只关心"走到过没有"，
    而一个循环跑一万轮会产生两万条事件 —— 全留就是白白吃内存。

    ``origin`` 原样带进去（谁挑的这组输入），看板靠它把"自己写的"和"补的"分开算。
    """
    visited: list[str] = []
    seen_nodes: set[str] = set()
    edges: list[tuple[str, str]] = []
    seen_edges: set[tuple[str, str]] = set()
    for event in events:
        node_id = getattr(event, "node_id", "")
        if node_id and node_id not in seen_nodes:
            seen_nodes.add(node_id)
            visited.append(node_id)
        nxt = getattr(event, "next_node", None)
        if node_id and nxt and (node_id, nxt) not in seen_edges:
            seen_edges.add((node_id, nxt))
            edges.append((node_id, nxt))
    return RunTrace(
        index=index,
        visited=tuple(visited),
        edges=tuple(edges),
        truncated=truncated,
        origin=origin,
    )
