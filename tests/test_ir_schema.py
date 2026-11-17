"""IR v1.0 冻结的契约测试（A2 验收）。

覆盖三层：
1. 字段级约束——pydantic 校验器；
2. 图级结构约束——``ir.validation`` 的 S001~S011；
3. 序列化 / CLI / JSON Schema 的稳定性——防止 schema 与文档漂移。

运行：``pytest tests/test_ir_schema.py -q``
"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest
from pydantic import ValidationError

from ir.flow_ir import (
    SCHEMA_VERSION,
    Domain,
    Edge,
    FlowGraph,
    NodeKind,
    diagnose_payload,
    export_json_schema,
    load_graph,
    parse_graph,
    parse_graph_soft,
)
from ir.validation import REQUIRED_PARAMS

ROOT = Path(__file__).resolve().parents[1]
FIXTURES = Path(__file__).resolve().parent / "fixtures" / "ir"

# 无需必填参数的节点类型（新增 NodeKind 时必须在这里或 REQUIRED_PARAMS 里出现）
_PARAM_EXEMPT = {
    NodeKind.START,
    NodeKind.END,
    NodeKind.PARALLEL,
    NodeKind.JOIN,
    NodeKind.TRY,
}


def payload(**overrides) -> dict:
    """最小合法图，测试时按需覆盖字段构造异常场景。"""
    base = {
        "schema_version": SCHEMA_VERSION,
        "domain": "flowchart",
        "name": "t",
        "nodes": [{"id": "s", "kind": "START"}, {"id": "e", "kind": "END"}],
        "edges": [{"from": "s", "to": "e"}],
        "provenance": {"source": "manual"},
    }
    base.update(overrides)
    return base


def errors_of(data: dict) -> list[str]:
    """软诊断拿错误列表（不抛异常）。"""
    return diagnose_payload(data)


# ==================== 1. A2 验收：两个示例图 ====================

def test_odd_even_example_is_valid() -> None:
    graph = load_graph(FIXTURES / "odd_even.flow.json")
    assert graph.domain is Domain.FLOWCHART
    assert graph.name == "判断奇偶数"
    cond = graph.node("cond")
    labels = sorted(e.label for e in graph.out_edges(cond.id))
    assert labels == ["False", "True"], "判断节点必须有 True/False 两条出口"
    assert graph.start_node is not None
    assert len(graph.end_nodes) == 1


def test_sum_to_n_example_is_valid() -> None:
    graph = load_graph(FIXTURES / "sum_to_n.flow.json")
    assert graph.node("loop").kind is NodeKind.WHILE
    # 存在回边 inc -> loop，形成循环
    back_edges = [e for e in graph.edges if e.from_ == "inc" and e.to == "loop"]
    assert len(back_edges) == 1
    # while 节点两条出口，body / 出口
    assert sorted(e.label for e in graph.out_edges("loop")) == ["False", "True"]
    # 变量声明式契约：每个变量都有 type 键
    assert all("type" in spec for spec in graph.variables.values())


def test_examples_have_no_workflow_only_nodes() -> None:
    for name in ("odd_even.flow.json", "sum_to_n.flow.json"):
        graph = load_graph(FIXTURES / name)
        assert all(
            n.kind not in {NodeKind.TOOL_CALL, NodeKind.PARALLEL, NodeKind.JOIN}
            for n in graph.nodes
        )


def test_minimal_graph_passes() -> None:
    graph = parse_graph(payload())
    assert graph.schema_version == SCHEMA_VERSION
    assert graph.start_node.id == "s"


# ==================== 2. 结构规则 S001~S011 ====================

def test_s001_empty_graph() -> None:
    assert any("S001" in e for e in errors_of(payload(nodes=[], edges=[])))


def test_s002_missing_start() -> None:
    data = payload(
        nodes=[{"id": "p", "kind": "PROCESS", "params": {"assign": "x = 1"}}, {"id": "e", "kind": "END"}],
        edges=[{"from": "p", "to": "e"}],
    )
    assert any("S002" in e for e in errors_of(data))


def test_s003_multiple_starts() -> None:
    data = payload(
        nodes=[
            {"id": "s1", "kind": "START"},
            {"id": "s2", "kind": "START"},
            {"id": "e", "kind": "END"},
        ],
        edges=[{"from": "s1", "to": "e"}, {"from": "s2", "to": "e"}],
    )
    assert any("S003" in e for e in errors_of(data))


def test_s004_missing_end() -> None:
    data = payload(
        nodes=[{"id": "s", "kind": "START"}, {"id": "p", "kind": "PROCESS", "params": {"assign": "x = 1"}}],
        edges=[{"from": "s", "to": "p"}],
    )
    assert any("S004" in e for e in errors_of(data))


def test_s005_dangling_edge() -> None:
    data = payload(edges=[{"from": "s", "to": "ghost"}])
    assert any("S005" in e and "ghost" in e for e in errors_of(data))


def test_s006_duplicate_edge() -> None:
    data = payload(
        nodes=[
            {"id": "s", "kind": "START"},
            {"id": "p", "kind": "PROCESS", "params": {"assign": "x = 1"}},
            {"id": "e", "kind": "END"},
        ],
        edges=[
            {"from": "s", "to": "p"},
            {"from": "p", "to": "e"},
            {"from": "p", "to": "e"},
        ],
    )
    assert any("S006" in e for e in errors_of(data))


def test_s007_flowchart_rejects_workflow_node() -> None:
    data = payload(
        nodes=[
            {"id": "s", "kind": "START"},
            {"id": "t", "kind": "TOOL_CALL", "params": {"tool": "http"}},
            {"id": "e", "kind": "END"},
        ],
        edges=[{"from": "s", "to": "t"}, {"from": "t", "to": "e"}],
    )
    assert any("S007" in e for e in errors_of(data))


def test_s007_workflow_rejects_while() -> None:
    data = payload(
        domain="workflow",
        nodes=[
            {"id": "s", "kind": "START"},
            {"id": "w", "kind": "WHILE", "params": {"expr": "i < 3"}},
            {"id": "e", "kind": "END"},
        ],
        edges=[{"from": "s", "to": "w"}, {"from": "w", "to": "e"}],
    )
    assert any("S007" in e for e in errors_of(data))


def test_s008_missing_param() -> None:
    data = payload(
        nodes=[
            {"id": "s", "kind": "START"},
            {"id": "in", "kind": "INPUT"},
            {"id": "e", "kind": "END"},
        ],
        edges=[{"from": "s", "to": "in"}, {"from": "in", "to": "e"}],
    )
    errors = errors_of(data)
    assert any("S008" in e and "var" in e for e in errors)


def test_s008_param_alias_accepted() -> None:
    """PROCESS 允许 assign / expr / code 三种写法。"""
    for key in ("assign", "expr", "code"):
        data = payload(
            nodes=[
                {"id": "s", "kind": "START"},
                {"id": "p", "kind": "PROCESS", "params": {key: "x = 1"}},
                {"id": "e", "kind": "END"},
            ],
            edges=[{"from": "s", "to": "p"}, {"from": "p", "to": "e"}],
        )
        assert errors_of(data) == [], f"{key} 应被接受"


def test_s009_branch_needs_two_labeled_edges() -> None:
    data = payload(
        nodes=[
            {"id": "s", "kind": "START"},
            {"id": "c", "kind": "CONDITION", "params": {"expr": "n > 0"}},
            {"id": "e", "kind": "END"},
        ],
        edges=[
            {"from": "s", "to": "c"},
            {"from": "c", "to": "e", "label": "True", "type": "conditional"},
        ],
    )
    errors = errors_of(data)
    assert any("S009" in e for e in errors)


def test_s010_conditional_edge_from_non_branch() -> None:
    data = payload(
        nodes=[
            {"id": "s", "kind": "START"},
            {"id": "p", "kind": "PROCESS", "params": {"assign": "x = 1"}},
            {"id": "e", "kind": "END"},
        ],
        edges=[
            {"from": "s", "to": "p"},
            {"from": "p", "to": "e", "label": "True", "type": "conditional"},
        ],
    )
    assert any("S010" in e for e in errors_of(data))


def test_s011_self_loop() -> None:
    data = payload(
        nodes=[
            {"id": "s", "kind": "START"},
            {"id": "p", "kind": "PROCESS", "params": {"assign": "x = 1"}},
            {"id": "e", "kind": "END"},
        ],
        edges=[
            {"from": "s", "to": "p"},
            {"from": "p", "to": "p"},
            {"from": "p", "to": "e"},
        ],
    )
    assert any("S011" in e for e in errors_of(data))


# ==================== 3. 字段级约束 ====================

def test_duplicate_node_id_rejected() -> None:
    data = payload(
        nodes=[{"id": "dup", "kind": "START"}, {"id": "dup", "kind": "END"}],
        edges=[],
    )
    with pytest.raises(ValidationError) as exc:
        parse_graph(data)
    assert "唯一" in str(exc.value)


def test_node_id_with_space_rejected() -> None:
    with pytest.raises(ValidationError):
        parse_graph(payload(nodes=[{"id": "my node", "kind": "START"}, {"id": "e", "kind": "END"}]))


def test_conditional_label_case_is_normalized() -> None:
    edge = Edge(**{"from": "a", "to": "b", "type": "conditional", "label": "true"})
    assert edge.label == "True"


def test_conditional_label_chinese_rejected() -> None:
    """中文「是/否」不做翻译，直接拒绝——契约要确定。"""
    with pytest.raises(ValidationError) as exc:
        Edge(**{"from": "a", "to": "b", "type": "conditional", "label": "是"})
    assert "True" in str(exc.value)


def test_conditional_edge_without_label_rejected() -> None:
    with pytest.raises(ValidationError):
        Edge(**{"from": "a", "to": "b", "type": "conditional"})


def test_join_edge_requires_join_key() -> None:
    with pytest.raises(ValidationError):
        Edge(**{"from": "a", "to": "b", "type": "join"})


def test_confidence_out_of_range_rejected() -> None:
    with pytest.raises(ValidationError):
        parse_graph(payload(provenance={"source": "manual", "confidence": 1.5}))


def test_position_is_completed() -> None:
    node = parse_graph(
        payload(
            nodes=[
                {"id": "s", "kind": "START", "position": {"x": 30}},
                {"id": "e", "kind": "END"},
            ]
        )
    ).node("s")
    assert node.position == {"x": 30.0, "y": 0.0}


def test_schema_version_format() -> None:
    with pytest.raises(ValidationError):
        parse_graph(payload(schema_version="1"))


# ==================== 4. 序列化 / 软解析 / CLI / Schema ====================

def test_alias_serialization_uses_from() -> None:
    graph = load_graph(FIXTURES / "odd_even.flow.json")
    data = graph.to_dict()
    assert data["edges"][0]["from"] == "start"
    assert "from_" not in data["edges"][0]


def test_roundtrip_is_idempotent() -> None:
    graph = load_graph(FIXTURES / "sum_to_n.flow.json")
    once = graph.to_dict()
    twice = FlowGraph.model_validate(once).to_dict()
    assert once == twice
    assert json.loads(graph.to_json()) == once


def test_diagnose_payload_never_raises() -> None:
    assert diagnose_payload("{不是 json") != []
    assert diagnose_payload({"domain": "unknown"}) != []
    assert diagnose_payload(payload(nodes=[])) != []
    assert diagnose_payload(payload()) == []


def test_soft_parse_allows_draft() -> None:
    """画到一半的图（判断只连了一条出口）能存草稿，但严格模式拒绝。"""
    draft = payload(
        nodes=[
            {"id": "s", "kind": "START"},
            {"id": "c", "kind": "CONDITION", "params": {"expr": "n > 0"}},
            {"id": "e", "kind": "END"},
        ],
        edges=[
            {"from": "s", "to": "c"},
            {"from": "c", "to": "e", "label": "True", "type": "conditional"},
        ],
    )
    graph, errors = parse_graph_soft(draft)
    assert graph is not None
    assert any("S009" in e for e in errors)
    with pytest.raises(ValidationError):
        parse_graph(draft)


def test_soft_parse_returns_none_on_field_error() -> None:
    graph, errors = parse_graph_soft({"domain": "nope", "nodes": [], "edges": []})
    assert graph is None
    assert errors and errors[0].startswith("[字段]")


def test_node_map_and_edge_helpers() -> None:
    graph = load_graph(FIXTURES / "sum_to_n.flow.json")
    assert set(graph.node_map) == {n.id for n in graph.nodes}
    with pytest.raises(KeyError):
        graph.node("nope")
    assert [e.to for e in graph.in_edges("loop")] == [] or all(
        e.to == "loop" for e in graph.in_edges("loop")
    )


def test_schema_file_in_sync() -> None:
    """ir/flow_graph.schema.json 必须与当前模型一致，防止契约漂移。"""
    path = ROOT / "ir" / "flow_graph.schema.json"
    assert path.exists(), "缺少 schema 文件，请运行 python -m ir --dump-schema"
    on_disk = json.loads(path.read_text(encoding="utf-8"))
    assert on_disk == export_json_schema(), (
        "schema 文件与模型不一致，请重新生成：python -m ir --dump-schema"
    )


def test_schema_uses_from_alias() -> None:
    schema = export_json_schema()
    edge_props = schema["$defs"]["Edge"]["properties"]
    assert "from" in edge_props
    assert "from_" not in edge_props


def test_cli_check_passes_on_examples() -> None:
    proc = subprocess.run(
        [
            sys.executable,
            "-m",
            "ir",
            "--check",
            str(FIXTURES / "odd_even.flow.json"),
            str(FIXTURES / "sum_to_n.flow.json"),
        ],
        cwd=ROOT,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert proc.stdout.count("[ OK ]") == 2


def test_required_params_cover_all_kinds() -> None:
    """新增 NodeKind 时若忘了定参数契约，这条会失败。"""
    missing = {
        kind for kind in NodeKind if kind not in REQUIRED_PARAMS and kind not in _PARAM_EXEMPT
    }
    assert not missing, f"以下节点类型缺少必填参数定义或未登记豁免：{missing}"
