"""把失败缩到最小复现 —— 图版本的 delta debugging。

## 为什么需要它

``validate`` 报的是「环上节点都到不了 END」，而一张 20 节点的图里可能有 3 个节点成环；
执行报「变量未定义」，而图上有 14 个赋值框。用户拿到的是一句正确但无法定位的话。

这个模块回答的是**「最少剩几个框，还能复现同一个失败」**：

    E004 死循环  →  最小复现只剩 3 个节点（原 17 个）
        i = 0 → while i < n: i = i - 1

## 做法

对图做**贪心删减（1-minimal）**：每次尝试"绕过一个节点"（把它的所有入边接到所有出边），
删完还能复现同一个失败就留下，否则撤销；直到一轮下来删不掉任何节点。

- **oracle 是现成的**：诊断失败用 ``logic_validator``，运行失败用执行引擎 —— 不另造判定逻辑。
  这正是"判出来的问题执行时一定会以对应形式失败"那条口径的延伸。
- **只接受同一种失败**：删减后错误编码集合必须与原图**完全一致**（运行期则要求错误文本相同）。
  否则"缩着缩着换了个错误"，缩出来的东西与用户最初问的不是一件事。
- **每个候选都要重新过一遍结构校验**：绕过判断节点会让它少一条出边，这类编辑直接不通过，
  而不是硬塞一张结构非法的图给用户看。

## 不做的事

- 不改变量名、不简化表达式、不做等价变形 —— 那些都可能改变失败本身。
- 不动 ``START`` / ``END``：没有入口就没有"从哪开始跑"，复现也就无从谈起。
- ``PROCESS`` 里多行语句的框只能整块保留或整块绕过，不做逐行删减（``assign`` 是单值）。
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from engines.errors import InputError
from engines.execution_engine import execute_graph
from engines.logic_validator import validate_graph
from ir import FlowGraph, parse_graph

__all__ = [
    "MAX_CHECKS",
    "Repro",
    "minimize",
    "minimize_diagnosis",
    "minimize_failure",
]

#: 删减尝试的硬上限。真实图是几十个节点，正常几十次就收敛；
#: 留这个上限只为防"某张图每次都能删掉点东西"的病态情况烧掉整个页面。
MAX_CHECKS = 240

#: 不能删的节点：入口与终点决定"从哪跑、跑到哪停"
_KEEP_KINDS = frozenset({"START", "END"})


@dataclass(frozen=True)
class Repro:
    """一次最小复现的结果。``signal`` 是"复现的是什么失败"的人话描述。"""

    graph: FlowGraph
    signal: str
    removed: tuple[str, ...]
    original_nodes: int
    checks: int

    @property
    def nodes(self) -> int:
        """最小复现图的节点数。"""
        return len(self.graph.nodes)

    @property
    def saved(self) -> int:
        """省掉了几个节点。"""
        return self.original_nodes - self.nodes

    def summary(self) -> str:
        """一句话结论（界面与 CLI 共用）。"""
        if not self.removed:
            return f"已经是最小：{self.nodes} 个节点就能复现「{self.signal}」"
        return (
            f"最小复现只剩 {self.nodes} 个节点（原 {self.original_nodes} 个，"
            f"省掉 {self.saved} 个）仍能复现「{self.signal}」"
        )


# ---------------------------------------------------------------- 图编辑


def _bypass(payload: dict[str, Any], node_id: str) -> dict[str, Any] | None:
    """把节点 ``node_id`` 绕过去：所有入边接到所有出边。

    返回新 payload（不改入参）；绕不过去（没有入边 / 出边，或会造出自环）返回 ``None``。
    """
    edges: list[dict[str, Any]] = payload["edges"]
    incoming = [e for e in edges if e["to"] == node_id]
    outgoing = [e for e in edges if e["from"] == node_id]
    if not incoming or not outgoing:
        return None

    kept = [e for e in edges if e["to"] != node_id and e["from"] != node_id]
    added: list[dict[str, Any]] = []
    seen: set[tuple[str, str, str]] = set()
    for edge_in in incoming:
        for edge_out in outgoing:
            source, target = edge_in["from"], edge_out["to"]
            if source == target:
                continue  # 自环：绕过去等于"这一步自己回到自己"，语义上不成立
            label = edge_in.get("label")
            key = (source, target, label or "")
            if key in seen:
                continue
            seen.add(key)
            built: dict[str, Any] = {"from": source, "to": target}
            if label:
                built["label"] = label
                built["type"] = "conditional"
            elif edge_in.get("type") and edge_in["type"] != "conditional":
                built["type"] = edge_in["type"]
                if edge_in.get("join_key"):
                    built["join_key"] = edge_in["join_key"]
            added.append(built)
    if not added:
        return None
    return {
        **payload,
        "nodes": [n for n in payload["nodes"] if n["id"] != node_id],
        "edges": kept + added,
    }


def _drop(payload: dict[str, Any], node_id: str) -> dict[str, Any] | None:
    """直接删掉节点与它的所有边（不接回）。

    只对**不可达的残枝**有意义：绕过需要一个入口和一个出口，而没有入边的节点绕不过去，
    却完全可以删掉（孤立的下游本来就到不了）。能不能删仍然交给 oracle 判断 ——
    删掉之后若多出一条断路（E001），这次删减自然不被接受。
    """
    return {
        **payload,
        "nodes": [n for n in payload["nodes"] if n["id"] != node_id],
        "edges": [
            e for e in payload["edges"] if e["from"] != node_id and e["to"] != node_id
        ],
    }


def _shrink(
    payload: dict[str, Any], reproduces: Callable[[dict[str, Any]], bool]
) -> tuple[dict[str, Any], list[str], int]:
    """贪心删到不能删为止。返回（payload, 被删的 id 列表, 尝试次数）。"""
    removed: list[str] = []
    checks = 0
    changed = True
    while changed and checks < MAX_CHECKS:
        changed = False
        for node in list(payload["nodes"]):
            if node.get("kind") in _KEEP_KINDS:
                continue
            for candidate in (_drop(payload, node["id"]), _bypass(payload, node["id"])):
                if candidate is None:
                    continue
                checks += 1
                if reproduces(candidate):
                    payload = candidate
                    removed.append(node["id"])
                    changed = True
                    break
            if checks >= MAX_CHECKS:
                break
    return payload, removed, checks


# ---------------------------------------------------------------- 两种信号


def _parse(payload: dict[str, Any]) -> FlowGraph | None:
    """删减后的 payload 必须仍是合法图；不合法就当这次删减不接受。"""
    try:
        return parse_graph(payload)
    except Exception:  # noqa: BLE001 - 结构非法（如判断少了出口）一律视为"不接受"
        return None


def _diagnosis_codes(graph: FlowGraph) -> frozenset[str]:
    """诊断出的错误编码集合（warning 不算失败，不参与复现口径）。"""
    return frozenset(i.code for i in validate_graph(graph) if i.severity == "error")


def _execution_error(graph: FlowGraph, inputs: dict[str, Any]) -> str | None:
    """跑一遍，拿到失败文本；成功返回 ``None``。

    执行器对"运行期问题"是返回值而不是抛异常，但"节点没注册"这类结构问题仍会抛 ——
    这里统一压成一个字符串签名，好和原图对比"是不是同一种失败"。

    ``InputError`` 例外：它说明**输入**给错了，图本身没毛病，缩图只会把用户引到错误的方向。
    """
    try:
        result = execute_graph(graph, inputs)
    except InputError:
        raise
    except Exception as exc:  # noqa: BLE001 - 结构级异常也算一种失败签名
        return f"{type(exc).__name__}: {exc}"
    if result.success:
        return None
    return result.error or "执行失败（未提供原因）"


# ---------------------------------------------------------------- 对外入口


def minimize_diagnosis(graph: FlowGraph) -> Repro | None:
    """静态诊断失败 → 最小复现子图。没有 error 时返回 ``None``。

    典型结果：E004 缩到"只剩那个环"，E001 缩到"START 加一个没有出边的框"。
    """
    codes = _diagnosis_codes(graph)
    if not codes:
        return None
    labels = {i.code: i.message for i in validate_graph(graph) if i.severity == "error"}
    payload = graph.to_dict()

    def reproduces(candidate: dict[str, Any]) -> bool:
        rebuilt = _parse(candidate)
        return rebuilt is not None and _diagnosis_codes(rebuilt) == codes

    shrunk, removed, checks = _shrink(payload, reproduces)
    signal = "；".join(f"{code} {labels.get(code, '')}".strip() for code in sorted(codes))
    return Repro(
        graph=parse_graph(shrunk),
        signal=signal,
        removed=tuple(removed),
        original_nodes=len(graph.nodes),
        checks=checks,
    )


def minimize_failure(graph: FlowGraph, inputs: dict[str, Any] | None = None) -> Repro | None:
    """运行失败 → 最小复现子图。传的 ``inputs`` 必须能复现失败，否则返回 ``None``。

    输入本身不合法（``InputError``）时直接返回 ``None``：那不是图的问题，
    缩出来的"最小复现"会让人以为改图能解决，实际上该改的是输入。
    """
    inputs = inputs or {}
    try:
        error = _execution_error(graph, inputs)
    except InputError:
        return None
    if error is None:
        return None
    payload = graph.to_dict()

    def reproduces(candidate: dict[str, Any]) -> bool:
        rebuilt = _parse(candidate)
        if rebuilt is None:
            return False
        try:
            return _execution_error(rebuilt, inputs) == error
        except InputError:
            return False

    shrunk, removed, checks = _shrink(payload, reproduces)
    return Repro(
        graph=parse_graph(shrunk),
        signal=error,
        removed=tuple(removed),
        original_nodes=len(graph.nodes),
        checks=checks,
    )


def minimize(graph: FlowGraph, inputs: dict[str, Any] | None = None) -> Repro | None:
    """先看静态诊断，再（有输入时）看运行失败。

    顺序是刻意的：诊断不用执行、毫秒级，且它判出来的问题执行时一定会以对应形式失败。
    只有诊断干净、又确实跑挂了，才值得去缩运行期失败。
    """
    repro = minimize_diagnosis(graph)
    if repro is not None:
        return repro
    if inputs:
        return minimize_failure(graph, inputs)
    return None
