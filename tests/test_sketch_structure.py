"""手绘识别结果的**结构收敛**（纯 payload 运算，不需要 cv2 / 网络）。

覆盖两条实测出来的坑：

1. 悬空节点不能"按阅读顺序接下一个"——并列分支的末端会被接成一条假链；
2. 非分支节点的多出口（产品首页并列三个入口）在流程图 IR 里无处安放，
   必须收敛成二叉判断链，否则一张读得完全正确的图最后卡在 E003。
"""

from __future__ import annotations

import copy
from typing import Any

import pytest

from inputs.sketch_adapter import _all_reachable, _converge_fanout, _repair_structure


def _payload(nodes: list[str], edges: list[tuple[str, str]],
             kinds: dict[str, str] | None = None) -> dict[str, Any]:
    """按 id 列表与边列表造一个最小 payload（位置按阅读顺序递增）。"""
    kind_map = kinds or {}
    return {
        "schema_version": "1.0",
        "domain": "flowchart",
        "name": "测试图",
        "nodes": [
            {
                "id": nid,
                "kind": kind_map.get(nid, "START" if i == 0 else "PROCESS"),
                "label": nid,
                "params": {} if kind_map.get(nid) in ("START", "END") else {"assign": "x = 1"},
                "position": {"x": float(i * 200), "y": 0.0},
            }
            for i, nid in enumerate(nodes)
        ],
        "edges": [{"from": a, "to": b} for a, b in edges],
        "variables": {},
        "provenance": {"source": "sketch", "confidence": 0.5, "needs_review": True},
    }


def _ends(payload: dict[str, Any]) -> list[tuple[str, str]]:
    """取所有指向自动补出的 END 的边。"""
    return [(e["from"], e["to"]) for e in payload["edges"] if e["to"] == "end_auto"]


# ==================== 分支末端：接 END，不接下一个 ====================


def test_leaf_of_a_branch_ends_instead_of_chaining_to_the_next_branch() -> None:
    """三段并列流程的末端必须各自接 END。

    实测回归：`首页` 分别引出 创意 / 拍照 / 个人 三段，段尾的 `创意编辑`、`拍照界面`、
    `登录界面` 都没有画出去向。原来的"按阅读顺序接下一个"把它们串成了
    创意编辑 → 拍照 → … → 个人界面 这样一条根本不存在的链，三段并列被读成一条主线。
    """
    payload = _payload(
        ["s", "hub", "b1", "b2", "b3"],
        [("s", "hub"), ("hub", "b1"), ("hub", "b2"), ("hub", "b3")],
    )
    _repair_structure(payload)

    assert ("b1", "b2") not in {(e["from"], e["to"]) for e in payload["edges"]}
    assert _ends(payload) == [("b1", "end_auto"), ("b2", "end_auto"), ("b3", "end_auto")]


def test_missing_link_in_a_chain_is_still_stitched_by_reading_order() -> None:
    """漏了一条中间连线的直链，仍要按阅读顺序接上——别把好用的老行为改没了。"""
    payload = _payload(["s", "n1", "n2", "n3"], [("s", "n1"), ("n1", "n2")])
    _repair_structure(payload)

    pairs = {(e["from"], e["to"]) for e in payload["edges"]}
    assert ("n2", "n3") in pairs
    assert ("n3", "end_auto") in pairs


def test_orphan_gets_an_in_edge_before_leaf_judgement() -> None:
    """孤岛先补上游，再判末端：顺序反了会把孤岛直接判成"收尾"。"""
    payload = _payload(["s", "n1", "n2"], [("s", "n1"), ("n1", "n2")])
    _repair_structure(payload)

    assert [e for e in payload["edges"] if e["to"] == "n2"]


# ==================== 多路分叉：铺二叉判断链 ====================


def test_three_way_fanout_becomes_binary_judgements() -> None:
    """三路分叉 → 两个分叉点，每条分支都还在、还能从 START 走到。"""
    payload = _payload(
        ["s", "hub", "b1", "b2", "b3"],
        [("s", "hub"), ("hub", "b1"), ("hub", "b2"), ("hub", "b3")],
    )
    _repair_structure(payload)
    added_nodes, added_edges = _converge_fanout(payload)

    assert (added_nodes, added_edges) == (2, 5)
    assert _all_reachable(payload, "s")
    hub_outs = [e for e in payload["edges"] if e["from"] == "hub"]
    assert len(hub_outs) == 1, "原节点只留一条出边通到合成分叉点"
    assert all("label" not in e for e in hub_outs), "原节点不是分支节点，不能带 True/False"

    splits = [n for n in payload["nodes"] if n["kind"] == "CONDITION"]
    assert len(splits) == 2
    for split in splits:
        outs = [e for e in payload["edges"] if e["from"] == split["id"]]
        assert sorted(e["label"] for e in outs) == ["False", "True"]
        # 占位条件要声明对应变量，否则生成的代码会在求值时炸掉
        assert split["params"]["expr"] == "flag == True"
    assert payload["variables"]["flag"] == {"type": "bool", "default": True}


def test_two_way_fanout_needs_only_one_split() -> None:
    """两条出口只需要一个分叉点：True/False 各接一条。"""
    payload = _payload(
        ["s", "hub", "b1", "b2"], [("s", "hub"), ("hub", "b1"), ("hub", "b2")]
    )
    _repair_structure(payload)
    added_nodes, _ = _converge_fanout(payload)

    assert added_nodes == 1
    assert _all_reachable(payload, "s")


def test_redundant_out_edge_is_dropped_not_branched() -> None:
    """删掉后仍全部可达的多余出边，直接删——不许为它凭空造分叉点。

    这是"优先做不撒谎的那一步"：模型多读了一条边，就该删掉，
    而不是插一个假判断把错误固化下来。
    """
    payload = _payload(
        ["s", "a", "b", "c"], [("s", "a"), ("a", "b"), ("a", "c"), ("b", "c")]
    )
    _converge_fanout(payload)

    assert ("a", "c") not in {(e["from"], e["to"]) for e in payload["edges"]}
    assert not [n for n in payload["nodes"] if n["kind"] == "CONDITION"]
    assert _all_reachable(payload, "s")


def test_single_exit_node_is_left_alone() -> None:
    """正常节点一条边都不许加。"""
    payload = _payload(["s", "a", "b"], [("s", "a"), ("a", "b")])
    before = copy.deepcopy(payload["edges"])
    _converge_fanout(payload)

    assert payload["edges"] == before


def test_payload_without_start_is_ignored() -> None:
    """没有 START 的残缺 payload 不该在这里抛异常（自检会报，不是这里报）。"""
    payload = _payload(["a", "b", "c"], [("a", "b"), ("a", "c")])
    payload["nodes"][0]["kind"] = "PROCESS"

    assert _converge_fanout(payload) == (0, 0)


def test_start_fanout_is_converged_too() -> None:
    """START 也可能是分叉点（手绘里"首页引出三个入口"就直接画在起止框上）。"""
    payload = _payload(
        ["s", "b1", "b2", "b3"], [("s", "b1"), ("s", "b2"), ("s", "b3")]
    )
    _converge_fanout(payload)

    start_outs = [e for e in payload["edges"] if e["from"] == "s"]
    assert len(start_outs) == 1
    assert _all_reachable(payload, "s")


def test_orphan_is_paired_with_the_judgement_that_misses_an_exit() -> None:
    """孤岛要配给"缺一条出边的判断"，而不是配给阅读顺序上的前一个节点。

    实测回归：`个人界面` 是孤岛，它前面恰好是另一条分支的末梢 `登录界面`，
    照"接前一个"就长出 `登录界面 → 个人界面` 这条不存在的边；
    它真正的上游是缺 False 出口的 `是否`。
    """
    payload = _payload(
        ["s", "hub", "own", "cond", "login", "own_ui"],
        [("s", "hub"), ("hub", "own"), ("own", "cond"), ("cond", "login")],
        kinds={"cond": "CONDITION"},
    )
    payload["nodes"][4]["params"] = {}   # login 是普通处理节点
    _repair_structure(payload)

    pairs = {(e["from"], e["to"]) for e in payload["edges"]}
    assert ("cond", "own_ui") in pairs
    assert ("login", "own_ui") not in pairs
    assert ("login", "end_auto") in pairs


def test_judgement_wins_the_orphan_over_a_branch_tail() -> None:
    """一个孤岛、两个需求方时，判断节点优先——它缺的是"另一条分支"。

    实测回归：`创意编辑`（分支末梢）排在 `是否`（缺 False 出口）前面，
    按节点顺序分配就把孤岛给了末梢，长出一条跨支线的假边。
    """
    payload = _payload(
        ["s", "hub", "tail", "cond", "lost"],
        [("s", "hub"), ("hub", "tail"), ("hub", "cond")],
        kinds={"cond": "CONDITION"},
    )
    _repair_structure(payload)

    pairs = {(e["from"], e["to"]) for e in payload["edges"]}
    assert ("cond", "lost") in pairs
    assert ("tail", "lost") not in pairs


# ==================== 收敛后必须是一张合法图 ====================


def test_converged_graph_passes_structure_and_logic_checks() -> None:
    """收敛的终点是"能过校验"：结构自检与逻辑校验都要是空的。"""
    pytest.importorskip("pydantic")
    from engines.logic_validator import validate_graph
    from ir import diagnose_payload, parse_graph

    payload = _payload(
        ["s", "hub", "b1", "b2", "b3"],
        [("s", "hub"), ("hub", "b1"), ("hub", "b2"), ("hub", "b3")],
    )
    _repair_structure(payload)
    _converge_fanout(payload)

    assert diagnose_payload(payload) == []
    assert validate_graph(parse_graph(payload)) == []
