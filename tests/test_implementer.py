"""补全实现：规则先吃、模型兜底、出来必须过白名单（不联网，注入假 client）。

为什么值得单独测：这一步直接决定"下载到的程序能不能算东西"。模型很爱产出
`going_down(S-1)`、`print(...)`、`return`、列表推导式——全是执行内核拒收的语法。
不校验就等于交付一个"能下载、一跑就报错"的程序，比保留占位更误导。
"""

from __future__ import annotations

from typing import Any

import pytest

from engines.implementer import implement
from ir.flow_ir import parse_graph


class FakeClient:
    """替身模型：按顺序吐预设 payload（异常可以混在里面）。"""

    def __init__(self, payloads: list[Any]) -> None:
        self.payloads = list(payloads)
        self.calls: list[list[dict[str, str]]] = []
        self.timeouts: list[float | None] = []

    def chat_json(self, messages, schema=None, *, timeout=None):
        self.calls.append(messages)
        self.timeouts.append(timeout)
        item = self.payloads.pop(0)
        if isinstance(item, Exception):
            raise item
        return item


def _graph(nodes: list[dict], edges: list[tuple[str, str, str | None]],
           variables: dict | None = None) -> Any:
    """按节点/边造一张能过结构校验的 flowchart。"""
    return parse_graph({
        "schema_version": "1.0",
        "domain": "flowchart",
        "name": "补全测试",
        "nodes": nodes,
        "edges": [
            {"from": a, "to": b, **({"label": lb, "type": "conditional"} if lb else {})}
            for a, b, lb in edges
        ],
        "variables": variables or {},
        "provenance": {"source": "sketch", "confidence": 0.5, "needs_review": True},
    })


def _branch_graph(process_params: str) -> Any:
    """start → p1 → cond → (True) end / (False) p2 → end。"""
    return _graph(
        [
            {"id": "n0", "kind": "START", "label": "开始", "params": {}, "position": {"x": 0, "y": 0}},
            {"id": "n1", "kind": "PROCESS", "label": "做一步", "params": {"assign": process_params},
             "position": {"x": 100, "y": 0}},
            {"id": "n2", "kind": "CONDITION", "label": "S<0?", "params": {"expr": "S<0"},
             "position": {"x": 200, "y": 0}},
            {"id": "n3", "kind": "END", "label": "结束", "params": {}, "position": {"x": 300, "y": 0}},
            {"id": "n4", "kind": "PROCESS", "label": "再来一步", "params": {"assign": "x = 1"},
             "position": {"x": 300, "y": 100}},
        ],
        [("n0", "n1", None), ("n1", "n2", None), ("n2", "n3", "True"),
         ("n2", "n4", "False"), ("n4", "n3", None)],
        {"S": {"type": "int", "default": 0}},
    )


# ==================== 规则能认的，不该花钱问模型 ====================


def test_rule_parses_pseudo_code_without_calling_model() -> None:
    graph = _branch_graph("step1 = 'S = S - 1'")
    graph.nodes[1].label = "S = S - 1"

    client = FakeClient([])
    new_graph, report = implement(graph, client=client)

    assert client.calls == [], "规则能认的语句不该发请求"
    assert new_graph.node("n1").params == {"assign": "S = S - 1"}
    assert [e.node_id for e in report.by_rule] == ["n1"]
    assert report.by_model == []
    assert report.error == ""


def test_condition_is_normalized_by_rule() -> None:
    graph = _branch_graph("step1 = 'x'")
    graph.nodes[2].label = "S = 0?"
    graph.nodes[2].params = {"expr": "S = 0"}  # 手写的单等号，执行内核判语法错

    new_graph, report = implement(graph, client=FakeClient([]))
    assert new_graph.node("n2").params == {"expr": "S == 0"}
    assert report.by_rule


def test_already_implemented_node_is_left_alone() -> None:
    """文字通道 / 手工搭的图本来就带着真语句，别拿 label 覆盖它。"""
    graph = _branch_graph("总面积 = 3.14 * r * r")
    graph.nodes[1].label = "计算面积"

    new_graph, report = implement(graph, client=FakeClient([]))
    assert new_graph.node("n1").params == {"assign": "总面积 = 3.14 * r * r"}
    assert report.changed == 0


# ==================== 模型兜底 ====================


def test_model_fills_prose_step() -> None:
    graph = _branch_graph("step1 = '得到一个方案'")
    graph.nodes[1].label = "得到一个方案"

    client = FakeClient([{"nodes": [{"id": "n1", "assign": "方案 = 1"}]}])
    new_graph, report = implement(graph, client=client)

    assert new_graph.node("n1").params == {"assign": "方案 = 1"}
    assert [e.node_id for e in report.by_model] == ["n1"]
    assert new_graph.variables["方案"]["type"] == "int"  # 新变量自动声明
    assert client.timeouts and client.timeouts[0] and client.timeouts[0] > 60


def test_model_output_must_pass_the_whitelist_then_retry() -> None:
    """第一次给了 `print(...)`（执行内核拒收），回喂一次后才给合法语句。"""
    graph = _branch_graph("step1 = '得到一个方案'")
    graph.nodes[1].label = "得到一个方案"

    client = FakeClient([
        {"nodes": [{"id": "n1", "assign": "print(1)"}]},
        {"nodes": [{"id": "n1", "assign": "方案 = 1"}]},
    ])
    new_graph, report = implement(graph, client=client)

    assert len(client.calls) == 2, "不合规应回喂重试一次"
    assert new_graph.node("n1").params == {"assign": "方案 = 1"}
    assert report.error == ""


def test_model_copying_the_placeholder_is_a_failure() -> None:
    """实测模型最爱干的事：把 `当前=step1 = '得到...'` 原样抄回来。语法合法但等于没补。"""
    graph = _branch_graph("step1 = '得到一个方案'")
    graph.nodes[1].label = "得到一个方案"

    client = FakeClient([
        {"nodes": [{"id": "n1", "assign": "step1 = '得到一个方案'"}]},
        {"nodes": [{"id": "n1", "assign": "step1 = '得到一个方案'"}]},
    ])
    new_graph, report = implement(graph, client=client)

    assert new_graph.node("n1").params == {"assign": "step1 = '得到一个方案'"}  # 仍是占位
    assert [e.node_id for e in report.placeholders] == ["n1"]
    assert "照抄" in report.error


def test_model_failure_leaves_placeholder_and_records_reason() -> None:
    graph = _branch_graph("step1 = '得到一个方案'")
    graph.nodes[1].label = "得到一个方案"

    new_graph, report = implement(graph, client=FakeClient([RuntimeError("网络断了")]))

    assert new_graph.node("n1").params == {"assign": "step1 = '得到一个方案'"}
    assert report.changed == 0
    assert "网络断了" in report.error
    assert report.placeholders and report.placeholders[0].node_id == "n1"


# ==================== 副作用边界 ====================


def test_implement_returns_a_new_graph_and_keeps_the_original() -> None:
    graph = _branch_graph("step1 = 'S = S - 1'")
    graph.nodes[1].label = "S = S - 1"
    before = graph.node("n1").params.copy()

    new_graph, _report = implement(graph, client=FakeClient([]))
    assert new_graph is not graph
    assert graph.node("n1").params == before


def test_unused_placeholder_variables_are_pruned() -> None:
    """补全后没人再用的 `stepN` 不该留在变量表里（否则程序里一排无意义初始化）。"""
    graph = _branch_graph("step1 = 'S = S - 1'")
    graph.nodes[1].label = "S = S - 1"
    graph.variables["step1"] = {"type": "str", "default": ""}
    graph.nodes[4].params = {"assign": "step4 = 'x'"}
    graph.nodes[4].label = "y = 2"          # 规则能认 → step4 不再被任何人使用
    graph.variables["step4"] = {"type": "str", "default": ""}

    new_graph, _report = implement(graph, client=FakeClient([]))
    assert "step1" not in new_graph.variables
    assert "step4" not in new_graph.variables


def test_report_summary_is_human_readable() -> None:
    graph = _branch_graph("step1 = '得到一个方案'")
    graph.nodes[1].label = "得到一个方案"
    _new, report = implement(graph, client=FakeClient([{"nodes": [{"id": "n1", "assign": "方案 = 1"}]}]))
    assert "补全" in report.summary()
    assert "模型" in report.summary()


@pytest.mark.parametrize("payload", [{"nodes": []}, {"nodes": "不是列表"}, {}, {"nodes": [{"id": "n99"}]}])
def test_malformed_model_payload_is_tolerated(payload: dict) -> None:
    """模型吐出乱七八糟的结构时，只当"没补出来"，不许炸。"""
    graph = _branch_graph("step1 = '得到一个方案'")
    graph.nodes[1].label = "得到一个方案"
    new_graph, report = implement(graph, client=FakeClient([payload, payload]))
    assert new_graph.node("n1").params == {"assign": "step1 = '得到一个方案'"}
    assert report.placeholders
