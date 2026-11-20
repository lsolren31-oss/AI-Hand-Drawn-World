"""A1 骨架冒烟测试：保证"新同学 clone 后能 import、能序列化"。

运行：pytest -q
不属于 A10 的完整单测体系，只锁死骨架与 IR 契约的可用性。
"""

from __future__ import annotations

import json

import pytest


def test_import_ir() -> None:
    """A1 验收：python -c "import ir.flow_ir" 必须无报错。"""
    import ir.flow_ir as flow_ir

    assert flow_ir.FlowGraph is not None


def test_import_modules() -> None:
    """门面与共享类型也必须可 import（无副作用、不联网）。"""
    import config
    import engines.types
    import services

    assert callable(config.get_settings)
    assert services.AppService is not None
    assert engines.types.StepEvent is not None


def _tiny_graph():
    """最小**合法**图：判断奇偶数。结构校验（S001~S010）要求分支恰好两条命名出口。"""
    from ir.flow_ir import Domain, Edge, EdgeType, FlowGraph, Node, NodeKind, Provenance

    return FlowGraph(
        domain=Domain.FLOWCHART,
        name="odd_even",
        nodes=[
            Node(id="n1", kind=NodeKind.START, label="开始"),
            Node(id="n2", kind=NodeKind.INPUT, label="输入 n", params={"var": "n"}),
            Node(id="n3", kind=NodeKind.CONDITION, label="n 是偶数?", params={"expr": "n % 2 == 0"}),
            Node(id="n4", kind=NodeKind.OUTPUT, label="偶数", params={"expr": "'偶数'"}),
            Node(id="n5", kind=NodeKind.OUTPUT, label="奇数", params={"expr": "'奇数'"}),
            Node(id="n6", kind=NodeKind.END, label="结束"),
        ],
        edges=[
            Edge(**{"from": "n1", "to": "n2"}),
            Edge(**{"from": "n2", "to": "n3"}),
            Edge(**{"from": "n3", "to": "n4"}, type=EdgeType.CONDITIONAL, label="True"),
            Edge(**{"from": "n3", "to": "n5"}, type=EdgeType.CONDITIONAL, label="False"),
            Edge(**{"from": "n4", "to": "n6"}),
            Edge(**{"from": "n5", "to": "n6"}),
        ],
        provenance=Provenance(source="text", confidence=1.0, needs_review=False),
    )


def test_edge_alias_serialization() -> None:
    """对外 JSON 必须出现 "from" 键，而不是 "from_"。"""
    graph = _tiny_graph()
    payload = json.loads(json.dumps(graph.model_dump(by_alias=True, mode="json")))

    assert payload["domain"] == "flowchart"
    assert payload["edges"][0]["from"] == "n1"
    assert "from_" not in payload["edges"][0]


def test_round_trip() -> None:
    """dump → validate → 再 dump 必须完全一致（存档 .flow.json 的基础）。"""
    from ir.flow_ir import FlowGraph

    graph = _tiny_graph()
    first = graph.model_dump(by_alias=True, mode="json")
    again = FlowGraph.model_validate(first).model_dump(by_alias=True, mode="json")
    assert first == again


def test_duplicate_node_ids_rejected() -> None:
    """节点 id 唯一性校验必须生效。"""
    from ir.flow_ir import Domain, FlowGraph, Node, NodeKind, Provenance

    with pytest.raises(ValueError):
        FlowGraph(
            domain=Domain.FLOWCHART,
            nodes=[Node(id="dup", kind=NodeKind.START), Node(id="dup", kind=NodeKind.END)],
            edges=[],
            provenance=Provenance(source="manual"),
        )


def test_settings_lazy_and_immutable() -> None:
    """config 不因 import 就建目录；Settings 为不可变快照。"""
    import dataclasses

    import config

    settings = config.get_settings()
    assert settings.exec_max_steps == 100_000, "D10 把默认配额从 1000 提到 10 万"
    assert settings.exec_max_events == 20_000
    assert settings.base_dir == config.BASE_DIR
    with pytest.raises(dataclasses.FrozenInstanceError):
        settings.exec_max_steps = 1  # type: ignore[misc]
