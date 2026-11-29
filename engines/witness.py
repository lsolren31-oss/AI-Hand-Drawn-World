"""给「一条都没走到的分支」找一组**真的能走到它**的输入（B18 续 5）。

## 它接着哪句话往下说

分支覆盖（``engines/coverage.py``）把话说到了这里：

    判断 pwd_len >= 6 的 False 分支 —— 没人走过

然后呢？用户看着这行字，下一步仍然得自己想「那我要写一组什么样的输入」。
而他多半会猜错：他以为要写 ``pwd=abc``，实际上决定走哪条边的是 ``pwd_len``，
而 ``pwd_len`` 由 ``len(pwd)`` 算出来 —— 中间隔着两个框。

所以这一步把"❌ 没人走过"变成"这几个值能走到它"：**试出来的，不是猜出来的**。
每一条建议都对应一次真实执行，执行器自己记下了 ``next_node``，那条边确实被踩到了。

## 为什么是"搜索"而不是"求解"

真做约束求解（SMT）能一步到位，代价是要为表达式语言写一套求解器，而本项目的表达式
是白名单小语言，图也不大 —— 枚举几十组输入足够了，而且**结果一定可复现**（同样的图
永远给同样的建议）。搜不到时也说得很清楚：不是"肯定走不到"，是"我试了 N 组没走到"。

搜不到的原因有两种，必须分开说（不能混成一句"走不到"）：

1. 图的问题：前面的条件把它挡住了（先判空再判长度，空的时候永远进不了长度分支）；
2. 我搜得不够：这次只试了 N 组、只覆盖了类型给得出的那几档值。

## 三条自我约束

1. **只补输入，不替你写期望**。建议用例的 ``expect`` 永远是空串 —— 状态是「跑通」，
   不是「通过」。按现在的程序把输出抄成期望，那条用例就永远会绿，等于自己给自己盖章。
2. **不改变任何已有结论**。这只多给几条待改的用例，不动「已验证 / 部分验证通过」。
3. **试不出来就如实说试不出来**，绝不编一条"看着像能走到"的输入。
"""

from __future__ import annotations

import itertools
import re
from dataclasses import dataclass, field
from typing import Any

from engines.coverage import ORIGIN_WITNESS, Branch, branches_of, trace_from_events
from engines.execution_engine import execute_graph
from ir import FlowGraph, NodeKind

__all__ = ["MAX_ATTEMPTS", "Found", "Suggestion", "search", "trial_inputs"]

#: 最多试多少组输入。60 组足够走遍常见图的两三个判断，又不至于让页面卡住。
MAX_ATTEMPTS = 60

#: 候选值乘积的上限。超过就退回"一次只改一个变量"，否则光生成候选就要跑几秒。
_MAX_PRODUCT = 4000

#: 按类型给候选值。顺序就是试的顺序，所以"极端值"排在后面：
#: 空串先试的话，每条分支都会得到 ``pwd=''`` 这种答案 —— 那验的是"什么都不填"，
#: 与用户真正想补的"密码太短"是两件事。字符串那几档长度（1/3/7/8）对应
#: 「至少 6 位」两类判断的两侧，边界值另由 ``_pool_for`` 按图里的数字补。
_POOL: dict[str, tuple[Any, ...]] = {
    "str": ("a", "abc", "demo123", "abcdefgh", ""),
    "int": (1, 2, 5, 10, 0, -1),
    "float": (1.5, 2.5, 10.0, 0.0),
    "bool": (False, True),
    "list": ([1, 2, 3], []),
}

#: 边界字符串最多造多长（图里写 `len(pwd) >= 40` 时别真去造 40 个字符）
_MAX_LEN = 24

#: 试跑值：没给值的输入按类型挑一个"看得出东西"的值（与 ``blueprint`` 同一口径）。
_TRIAL: dict[str, Any] = {"int": 5, "float": 2.5, "str": "demo123", "bool": True, "list": [1, 2, 3]}

#: 从条件表达式里抠出数字，用来补边界值（`n >= 15` 里 14/15/16 才是有用的候选）
_NUMBER = re.compile(r"(?<![\w.])(\d+)(?![\w.])")


@dataclass(frozen=True)
class Suggestion:
    """一条建议用例：一组**走到过某条分支**的输入。

    ``outputs`` / ``actual`` 是这组输入现在的真实输出 —— 只作参考，
    绝不自动变成 ``expect``（见模块文档第 1 条）。
    """

    branch: Branch
    inputs: dict[str, Any] = field(default_factory=dict)
    outputs: dict[str, Any] = field(default_factory=dict)
    actual: str = ""
    truncated: bool = False

    @property
    def label(self) -> str:
        """写进用例文件 ``label`` 的一句话：它为什么被造出来。"""
        return f"覆盖 {self.branch.name}"

    @property
    def case(self) -> dict[str, Any]:
        """可以直接扔给 ``prove(cases=…)`` 或写进 ``.cases.json`` 的形态。

        ``expect`` 是空串：这条用例只证明"这组输入走到了那条分支"，
        没验结果 —— 想验，就把上面那个 ``actual`` 抄进去再跑一遍。

        ``origin`` 标成 ``witness``：覆盖看板要能把"机器为踩到那条边挑的输入"
        和"用户自己想出来的用例"分开算（``docs/已知边界.md`` #77/#81）。
        """
        return {
            "label": self.label,
            "inputs": dict(self.inputs),
            "expect": "",
            "origin": ORIGIN_WITNESS,
        }

    @property
    def note(self) -> str:
        if not self.actual:
            return "这组输入走到了这条分支，但它没有产生输出 —— 期望留空，你自己定。"
        return (
            f"这组输入走到了这条分支，现在跑出来是「{self.actual}」。"
            "对得上就把它抄进期望；不对，那正是它要帮你找出来的 bug。"
        )


@dataclass(frozen=True)
class Found:
    """一次搜索的结果：补出了几条、还有哪几条试不出来。

    ``crashed`` 是"试了但程序当场跑挂"的次数，单独记着：那种组如果混进建议里，
    用户拿去跑只会看到一片💥 —— 而真正的原因是他该先修图，不是用例写得不够。
    """

    suggestions: tuple[Suggestion, ...] = ()
    unreached: tuple[Branch, ...] = ()
    attempts: int = 0
    crashed: int = 0
    exhausted: bool = False

    @property
    def cases(self) -> list[dict[str, Any]]:
        """建议用例的统一形态：``prove(cases=…)`` 直接吃。

        要写进 ``.cases.json`` 得先转成 ``Case``（``save_cases`` 只收 ``Case``，
        它不该为了这里放宽自己的严格性）。
        """
        return [item.case for item in self.suggestions]

    @property
    def empty(self) -> bool:
        return not self.suggestions and not self.unreached

    @property
    def summary(self) -> str:
        if self.empty:
            return "没有要补的分支"
        head = f"补出 {len(self.suggestions)} 条" if self.suggestions else "一条都没补出来"
        if self.unreached:
            head += f"，{len(self.unreached)} 条分支试了 {self.attempts} 组输入也没走到"
        return head

    @property
    def advice(self) -> str:
        if self.empty:
            return "图里每条分支都走过了，不用补。"
        parts: list[str] = []
        if self.suggestions:
            parts.append(
                "这些输入是「试出来」的（每组都真跑过，那条边确实被踩到了）；"
                "期望输出故意留空 —— 你没告诉我它该输出什么，我不替你写。"
            )
        if self.unreached:
            names = "；".join(item.name for item in self.unreached[:3])
            more = f"（还有 {len(self.unreached) - 3} 条）" if len(self.unreached) > 3 else ""
            reason = (
                f"这次试到上限（{self.attempts} 组）就停了，可能再多试几组就有了"
                if self.exhausted
                else f"我按类型试了 {self.attempts} 组值，都走不到"
            )
            parts.append(
                f"这几条{reason}：{names}{more}。"
                "先看是不是前面的条件把它挡住了 —— 那种情况任何输入都到不了，是图的问题，不是用例的问题。"
            )
        if self.crashed:
            parts.append(
                f"另外有 {self.crashed} 组输入让程序当场跑挂了，没敢当建议 —— "
                "跑挂的那组拿去改只会误导你；先按报错把图修好，再回来补用例。"
            )
        return " ".join(parts)


def trial_inputs(graph: FlowGraph) -> dict[str, Any]:
    """给每个 INPUT 变量挑一个"看得出东西"的试跑值。

    不用变量声明里的 ``default``：多数图的默认值是 0，而 0 常让循环一次都不进
    （``sum_to_n`` 在 n=0 时一步都不算），跑通了也证明不了什么。
    """
    inputs: dict[str, Any] = {}
    for node in graph.nodes:
        if node.kind is not NodeKind.INPUT:
            continue
        var = node.params.get("var")
        if not var or var in inputs:
            continue
        decl = graph.variables.get(var) or {}
        inputs[var] = _TRIAL.get(str(decl.get("type") or "int"), 5)
    return inputs


def _literals(graph: FlowGraph) -> list[int]:
    """图里条件表达式出现过的数字（用来把候选值对准真正的边界）。"""
    found: list[int] = []
    for node in graph.nodes:
        if node.kind not in (NodeKind.CONDITION, NodeKind.WHILE):
            continue
        for text in _NUMBER.findall(str(node.params.get("expr") or "")):
            value = int(text)
            if value <= 1000 and value not in found:
                found.append(value)
    return found


def _pool_for(kind: str, seed: Any, literals: list[int]) -> list[Any]:
    """给一个变量准备候选值：类型基准值 + 图里数字的边界 + 试跑值本身。"""
    values: list[Any] = [seed]
    for value in _POOL.get(kind, _POOL["str"]):
        values.append(value)
    if kind in ("int", "float"):
        for literal in literals:
            for edge in (literal - 1, literal, literal + 1):
                if edge not in values:
                    values.append(edge)
    elif kind == "str":
        # 字符串的边界在**长度**上：图里写 `pwd_len >= 6`，真正该试的是 5 位和 6 位。
        # 不这么做，"密码恰好够长 / 差一位"这种最容易出错的输入永远被试跑值盖过去。
        for literal in literals:
            for edge in (literal - 1, literal, literal + 1):
                if 0 <= edge <= _MAX_LEN and "x" * edge not in values:
                    values.append("x" * edge)
    return _dedupe(values)


def _dedupe(values: list[Any]) -> list[Any]:
    """去重但保住顺序。``True`` 与 ``1`` 在 Python 里相等，所以键要带上类型名。"""
    seen: set[str] = set()
    result: list[Any] = []
    for value in values:
        key = f"{type(value).__name__}:{value!r}"
        if key in seen:
            continue
        seen.add(key)
        result.append(value)
    return result


def _pools(graph: FlowGraph, seed: dict[str, Any]) -> dict[str, list[Any]]:
    literals = _literals(graph)
    pools: dict[str, list[Any]] = {}
    for var, value in seed.items():
        decl = graph.variables.get(var) or {}
        pools[var] = _pool_for(str(decl.get("type") or "int"), value, literals)
    return pools


def _distance(combo: tuple[Any, ...], baseline: tuple[Any, ...]) -> int:
    """这组候选值相对试跑值改了几个变量。"""
    return sum(
        1
        for got, want in zip(combo, baseline, strict=False)
        if f"{type(got).__name__}:{got!r}" != f"{type(want).__name__}:{want!r}"
    )


def _candidates(pools: dict[str, list[Any]]) -> list[dict[str, Any]]:
    """候选输入的**顺序**就是搜索策略：改动越少越先试。

    先试"只改一个变量"的那几组，是因为绝大多数分支只由一两个输入决定 ——
    一上来就摊开全部组合，前几十组可能全是无关变量在乱变，白烧执行次数。
    """
    if not pools:
        return [{}]
    names = list(pools)
    sizes = [len(pools[name]) for name in names]
    total = 1
    for size in sizes:
        total *= size
    if total > _MAX_PRODUCT:  # 组合太大：退回"一次只改一个变量"
        baseline = tuple(pools[name][0] for name in names)
        combos: list[tuple[Any, ...]] = [baseline]
        for index, name in enumerate(names):
            for value in pools[name][1:]:
                combo = list(baseline)
                combo[index] = value
                combos.append(tuple(combo))
        return [dict(zip(names, combo, strict=False)) for combo in combos]

    baseline = tuple(pools[name][0] for name in names)
    ordered = sorted(
        itertools.product(*(pools[name] for name in names)),
        key=lambda combo: _distance(combo, baseline),
    )
    return [dict(zip(names, combo, strict=False)) for combo in ordered]


def _show(value: Any) -> str:
    """输出值显示成人能抄的样子（与出题 / 用例判定同一口径：整数不带小数点）。"""
    if isinstance(value, bool):
        return "真" if value else "假"
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    return str(value)


def _inputs_of(raw: Any) -> dict[str, Any]:
    """从 ``Case`` / 用例字典里只取输入。**覆盖只跟输入有关**，期望值在这里没用。"""
    if isinstance(raw, dict):
        given = raw.get("inputs")
        return dict(given) if isinstance(given, dict) else dict(raw)
    return dict(getattr(raw, "inputs", None) or {})


def _covered_by(graph: FlowGraph, cases: Any, seed: dict[str, Any]) -> set[tuple[str, str]]:
    """把已有的用例跑一遍，得到「这些边已经有人走过了」。"""
    taken: set[tuple[str, str]] = set()
    for raw in cases or ():
        inputs = {**seed, **_inputs_of(raw)}  # 只给一部分输入时，其余仍用试跑值
        try:
            result = execute_graph(graph, inputs)
        except Exception:  # noqa: BLE001 - 已有用例跑挂了不该拖垮"补用例"这件事
            continue
        trace = trace_from_events(0, result.events, result.events_truncated)
        taken.update(trace.edges)
    return taken


def search(
    graph: FlowGraph,
    *,
    cases: Any = None,
    skip: Any = (),
    limit: int = MAX_ATTEMPTS,
) -> Found:
    """给没走到的分支各试一组能走到它的输入。**永不抛。**

    ``cases`` 是已有的验收用例（``Case`` 或 ``{"inputs":…}`` 字典）：先跑一遍算出哪几条边
    已经有人走过，只给剩下的分支找输入。``skip`` 是已知走通的边（``(node_id, target)``），
    不用再算一遍覆盖时用它。

    试不出来就说试不出来：``unreached`` 里带着那几条分支，``exhausted`` 说明是撞到
    ``limit`` 了还是候选值试完了 —— 这两种"没补出来"对用户的意义完全不同。
    """
    limit = max(1, int(limit))
    seed = trial_inputs(graph)
    taken = set(skip)
    if cases:
        taken |= _covered_by(graph, cases, seed)

    targets = [item for item in branches_of(graph) if (item.node_id, item.target) not in taken]
    if not targets:
        return Found()

    pools = _pools(graph, seed)
    hits: dict[tuple[str, str], Suggestion] = {}
    attempts = 0
    crashed = 0
    exhausted = False
    for inputs in _candidates(pools):
        if len(hits) >= len(targets):
            break
        if attempts >= limit:
            exhausted = True
            break
        attempts += 1
        try:
            result = execute_graph(graph, inputs)
        except Exception:  # noqa: BLE001 - 某一组值把引擎弄炸，换下一组就是了
            crashed += 1
            continue
        if not result.success:  # 跑挂的那组输入不能当建议：建议是要拿去改的
            crashed += 1
            continue
        trace = trace_from_events(attempts, result.events, result.events_truncated)
        walked = set(trace.edges)
        for branch in targets:
            key = (branch.node_id, branch.target)
            if key in hits or key not in walked:
                continue
            outputs = dict(result.outputs)
            hits[key] = Suggestion(
                branch=branch,
                inputs=dict(inputs),
                outputs=outputs,
                actual="、".join(_show(value) for value in outputs.values()),
                truncated=trace.truncated,
            )

    # 结果按图里的分支顺序排，不按"谁先被试出来"——顺序稳定，用户两次看到的一样
    ordered: list[Suggestion] = []
    for item in targets:
        found = hits.get((item.node_id, item.target))
        if found is not None:
            ordered.append(found)
    suggestions = tuple(ordered)
    unreached = tuple(item for item in targets if (item.node_id, item.target) not in hits)
    if not unreached:
        exhausted = False
    return Found(
        suggestions=suggestions,
        unreached=unreached,
        attempts=attempts,
        crashed=crashed,
        exhausted=exhausted,
    )
