"""IR → 技术路线图投影：每个节点都得进图，分支 / 循环各得其所。"""

from __future__ import annotations

import json
import pathlib

import pytest

from diagram import from_ir
from diagram import svg as diagram_svg
from ir import Domain
from ir.flow_ir import Edge, FlowGraph, Node, NodeKind, Provenance

FIX = pathlib.Path(__file__).parent / "fixtures" / "ir"
_FIXTURES = sorted(p.name for p in FIX.glob("*.flow.json"))


def _load(name: str) -> FlowGraph:
    raw = json.loads((FIX / name).read_text(encoding="utf-8"))
    return FlowGraph.model_validate(raw)


def _matrix_labels(graph: FlowGraph) -> set[str]:
    skip = (NodeKind.START, NodeKind.END, NodeKind.INPUT, NodeKind.OUTPUT)
    return {n.label or n.id for n in graph.nodes if n.kind not in skip}


def _shown_labels(roadmap) -> set[str]:
    return {
        step.label
        for row in roadmap.rows
        for cell in row.cells
        if cell
        for step in cell.steps
    }


@pytest.mark.parametrize("name", _FIXTURES)
def test_fixture_keeps_every_node(name: str) -> None:
    graph = _load(name)
    roadmap = from_ir.roadmap_from_graph(graph)
    roadmap.validate()
    assert _matrix_labels(graph) <= _shown_labels(roadmap)


@pytest.mark.parametrize("name", _FIXTURES)
def test_fixture_renders_svg(name: str) -> None:
    roadmap = from_ir.roadmap_from_graph(_load(name))
    svg = diagram_svg.render(roadmap)
    assert svg.startswith("<svg")
    assert diagram_svg.svg_document(roadmap).startswith("<?xml")


def test_loop_opens_a_body_column_and_keeps_main_flow() -> None:
    graph = _load("sum_to_n.flow.json")
    roadmap = from_ir.roadmap_from_graph(graph)
    assert len(roadmap.columns) == 2
    # 循环体在分支列，出口（输出 total）留在主流程收口进 footer
    body = _shown_labels(roadmap)
    assert "total = total + i" in body
    assert roadmap.footer is not None and roadmap.footer.center == "结束"
    # 输入节点上移成表头卡
    want = [n.label for n in graph.nodes if n.kind is NodeKind.INPUT]
    assert [p.title for p in roadmap.panels] == want
    # band 版式：连续节点并进阶段色带（带内小流程），分支泳道名进格子表头
    assert len(roadmap.rows) == 3  # [初始化] [循环判断] [循环体]
    assert any(len(c.steps) >= 2 for r in roadmap.rows for c in r.cells if c)
    assert any(c.header == "True" for r in roadmap.rows for c in r.cells if c)


def test_condition_branch_gets_its_own_column() -> None:
    names = [
        n for n in _FIXTURES
        if any(node.kind is NodeKind.CONDITION for node in _load(n).nodes)
    ]
    assert names, "fixture 里该有一张带条件判断的图"
    for name in names:
        roadmap = from_ir.roadmap_from_graph(_load(name))
        forked = any(c.branch is not None for r in roadmap.rows for c in r.cells if c)
        # 分叉要么开泳道（分支链较长），要么画格内分叉（两岔直接收尾）
        assert len(roadmap.columns) >= 2 or forked, name


def test_placeholder_assign_stays_out_of_the_delivery_view() -> None:
    """手绘读图塞的 ``stepN='原文'`` 是给解释器兜底的，不是图上的内容。

    投影里出现 ``assign=step7=...`` 会让读者以为是识别乱码；真正写流程的
    赋值（如 ``total = total + i``）必须照常显示，不能一刀切。
    """
    raw = json.loads((FIX / "sum_to_n.flow.json").read_text(encoding="utf-8"))
    for node in raw["nodes"]:
        if node["id"] == "init_total":
            node["params"] = {"assign": "step1 = '把 n 存下来'"}
    graph = FlowGraph.model_validate(raw)
    roadmap = from_ir.roadmap_from_graph(graph)
    svg = diagram_svg.svg_document(roadmap)
    assert "step1" not in svg
    assert "把 n 存下来" not in svg
    # 真实赋值照常投影：过滤的是执行占位，不是 assign 这个字段
    assert "assign=i = 1" in svg
    assert "total = total + i" in svg


def test_trivial_graph_still_renders() -> None:
    raw = json.loads((FIX / "sum_to_n.flow.json").read_text(encoding="utf-8"))
    keep = {"INPUT", "OUTPUT", "START", "END"}
    raw["nodes"] = [n for n in raw["nodes"] if n["kind"] in keep]
    ids = {n["id"] for n in raw["nodes"]}
    raw["edges"] = [e for e in raw["edges"] if e["from"] in ids and e["to"] in ids]
    graph = FlowGraph.model_validate(raw)
    roadmap = from_ir.roadmap_from_graph(graph)
    roadmap.validate()
    assert diagram_svg.render(roadmap).startswith("<svg")


def _fanout_with_splits() -> FlowGraph:
    """仿 adapter 二叉化产物：一个框四路扇出被铺成三个合成分叉点的链。"""
    nodes = [
        Node(id="s", kind=NodeKind.START, label="开始"),
        Node(id="hub", kind=NodeKind.PROCESS, label="样品处理",
             params={"assign": "step = 1"}),
        Node(id="split_0", kind=NodeKind.CONDITION, label="分叉点",
             params={"expr": "flag == True"}),
        Node(id="split_1", kind=NodeKind.CONDITION, label="分叉点",
             params={"expr": "flag == True"}),
        Node(id="split_2", kind=NodeKind.CONDITION, label="分叉点",
             params={"expr": "flag == True"}),
        Node(id="a1", kind=NodeKind.PROCESS, label="测：XRD", params={"assign": "m1 = 1"}),
        Node(id="a2", kind=NodeKind.PROCESS, label="测：FTIR", params={"assign": "m2 = 1"}),
        Node(id="a3", kind=NodeKind.PROCESS, label="测：SEM", params={"assign": "m3 = 1"}),
        Node(id="a4", kind=NodeKind.PROCESS, label="测：N2 吸附", params={"assign": "m4 = 1"}),
        Node(id="e", kind=NodeKind.END, label="结束"),
    ]
    edges = [
        Edge(from_="s", to="hub"),
        Edge(from_="hub", to="split_0"),
        Edge(from_="split_0", to="a1", label="True", type="conditional"),
        Edge(from_="split_0", to="split_1", label="False", type="conditional"),
        Edge(from_="split_1", to="a2", label="True", type="conditional"),
        Edge(from_="split_1", to="split_2", label="False", type="conditional"),
        Edge(from_="split_2", to="a3", label="True", type="conditional"),
        Edge(from_="split_2", to="a4", label="False", type="conditional"),
        Edge(from_="a1", to="e"),
        Edge(from_="a2", to="e"),
        Edge(from_="a3", to="e"),
        Edge(from_="a4", to="e"),
    ]
    return FlowGraph(
        name="扇出", domain=Domain.FLOWCHART, nodes=nodes, edges=edges,
        provenance=Provenance(source="sketch", confidence=0.6, needs_review=True),
    )


def test_fanout_splits_collapse_into_parallel_channels() -> None:
    roadmap = from_ir.roadmap_from_graph(_fanout_with_splits())
    roadmap.validate()
    shown = _shown_labels(roadmap)
    assert {"测：XRD", "测：FTIR", "测：SEM", "测：N2 吸附"} <= shown
    assert "分叉点" not in shown
    # 四路并列分支排在同一条色带里横排，不是一节一节的分叉点竖链
    wide = [r for r in roadmap.rows
            if sum(1 for c in r.cells if c and not c.is_empty) >= 4]
    assert wide, [[c.header if c else None for c in r.cells] for r in roadmap.rows]
    assert len(roadmap.rows) <= 4
