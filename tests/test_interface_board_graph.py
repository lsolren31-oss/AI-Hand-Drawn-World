"""画板 payload → IR 的转换测试（C）。

画板是"用户亲手画的"，所以这里没有"识别置信度"可言，但**自动补齐**必须留痕：
缺开始/缺结束/判断框只画了一条分支，都要补出来并标成 ``inferred``，
否则用户会以为图上那条虚线也是自己画的。
"""

from __future__ import annotations

import pytest

from interface.board_graph import graph_from_board
from interface.mock_service import MockAppService


def shape(sid: str, kind: str, x: int, y: int, text: str = "") -> dict:
    return {"id": sid, "type": kind, "x": x, "y": y, "w": 158, "h": 58, "text": text}


def link(a: str, b: str) -> dict:
    return {"id": f"{a}-{b}", "from": a, "to": b}


def circle_payload() -> dict:
    """用户照着我们给的例子画的那张图：开始→输入 r→算面积→输出→结束。"""
    return {
        "stamp": 1,
        "title": "圆的面积",
        "shapes": [
            shape("s1", "start", 60, 240, "开始"),
            shape("s2", "input", 250, 236, "输入 r"),
            shape("s3", "process", 460, 236, "面积 = 3.14*r*r"),
            shape("s4", "output", 690, 236, "输出 面积"),
            shape("s5", "end", 900, 240, "结束"),
        ],
        "links": [link("s1", "s2"), link("s2", "s3"), link("s3", "s4"), link("s4", "s5")],
    }


# ---------------------------------------------------------------- 干净的一张图


def test_clean_board_becomes_executable_graph() -> None:
    graph, warnings, errors = graph_from_board(circle_payload())
    assert errors == []
    assert warnings == []
    assert graph is not None
    assert graph.name == "圆的面积"
    assert graph.provenance.source == "canvas"
    assert graph.provenance.needs_review is False
    assert [n.kind.value for n in graph.nodes] == ["START", "INPUT", "PROCESS", "OUTPUT", "END"]
    assert graph.node_map["b2"].params == {"var": "r"}
    assert graph.node_map["b3"].params == {"assign": "面积 = 3.14*r*r"}
    assert graph.node_map["b4"].params == {"expr": "面积"}


def test_clean_board_runs_for_real() -> None:
    graph, _, _ = graph_from_board(circle_payload())
    assert graph is not None
    result = MockAppService().execute(graph, {"r": 2})
    assert result.success is True
    assert result.outputs["b4"] == pytest.approx(12.56)


def test_board_positions_are_preserved() -> None:
    """画板上的坐标要原样带进 IR，否则预览会重排成另一张图。"""
    graph, _, _ = graph_from_board(circle_payload())
    assert graph is not None
    assert graph.node_map["b3"].position == {"x": 460.0, "y": 236.0}


def test_board_derives_variable_names_from_text() -> None:
    payload = {
        "shapes": [shape("s1", "input", 0, 0, "输入半径 r")],
        "links": [],
    }
    graph, warnings, errors = graph_from_board(payload)
    assert errors == []
    assert graph is not None
    assert graph.node_map["b1"].params["var"] == "r"


# ---------------------------------------------------------------- 自动补齐


def test_missing_branch_is_added_and_marked_inferred() -> None:
    """判断框只画了一条出边：IR 要恰好两条 True/False，缺的补到结束并标推断。"""
    payload = {
        "shapes": [
            shape("s1", "start", 0, 200, "开始"),
            shape("s2", "decision", 200, 180, "r > 0 ?"),
            shape("s3", "output", 400, 200, "输出 面积"),
            shape("s4", "end", 600, 240, "结束"),
        ],
        "links": [link("s1", "s2"), link("s2", "s3"), link("s3", "s4")],
    }
    graph, warnings, errors = graph_from_board(payload)
    assert errors == []
    assert graph is not None
    outs = graph.out_edges("b2")
    assert sorted(edge.label or "" for edge in outs) == ["False", "True"]
    assert all(edge.type.value == "conditional" for edge in outs)
    assert any(edge.inferred for edge in outs), "补出来的分支必须标记 inferred"
    assert graph.provenance.needs_review is True
    assert warnings and "分支" in warnings[0]


def test_extra_branch_is_dropped_with_warning() -> None:
    payload = {
        "shapes": [
            shape("s1", "start", 0, 200, "开始"),
            shape("s2", "decision", 200, 180, "r > 0 ?"),
            shape("s3", "process", 400, 100, "a = 1"),
            shape("s4", "process", 400, 240, "b = 2"),
            shape("s5", "process", 400, 380, "c = 3"),
            shape("s6", "end", 700, 240, "结束"),
        ],
        "links": [
            link("s1", "s2"),
            link("s2", "s3"),
            link("s2", "s4"),
            link("s2", "s5"),
            link("s3", "s6"),
        ],
    }
    graph, warnings, _ = graph_from_board(payload)
    assert graph is not None
    assert len(graph.out_edges("b2")) == 2
    assert any("只保留前两条" in w for w in warnings)


def test_missing_start_and_end_are_synthesized() -> None:
    payload = {"shapes": [shape("s1", "process", 200, 200, "a = b + 1")], "links": []}
    graph, warnings, errors = graph_from_board(payload)
    assert errors == []
    assert graph is not None
    assert graph.start_node is not None
    assert graph.end_nodes
    assert any("开始" in w for w in warnings)
    assert any("结束" in w for w in warnings)
    inferred = [e for e in graph.edges if e.inferred]
    assert len(inferred) == 2
    assert graph.provenance.needs_review is True


def test_multiple_starts_are_rejected() -> None:
    payload = {
        "shapes": [
            shape("s1", "start", 0, 0, "开始"),
            shape("s2", "start", 0, 200, "开始"),
            shape("s3", "end", 300, 100, "结束"),
        ],
        "links": [],
    }
    graph, _, errors = graph_from_board(payload)
    assert graph is None
    assert errors and "开始" in errors[0]


def test_empty_board_gives_readable_error() -> None:
    for payload in (None, {}, {"shapes": [], "links": []}):
        graph, _, errors = graph_from_board(payload)
        assert graph is None
        assert errors


def test_self_loop_and_dangling_links_are_ignored() -> None:
    payload = circle_payload()
    payload["links"] = payload["links"] + [
        {"id": "x", "from": "s3", "to": "s3"},
        {"id": "y", "from": "s3", "to": "不存在"},
        link("s1", "s2"),  # 重复
    ]
    graph, _, errors = graph_from_board(payload)
    assert errors == []
    assert graph is not None
    assert len(graph.edges) == 4


# ---------------------------------------------------------------- 参数推导


def test_process_box_without_assignment_falls_back_to_constant() -> None:
    """框里写的是"计算面积"这种话而不是赋值：按常量处理并给出提示，不能崩。"""
    payload = {
        "shapes": [
            shape("s1", "start", 0, 0, "开始"),
            shape("s2", "process", 200, 0, "计算面积"),
            shape("s3", "end", 400, 0, "结束"),
        ],
        "links": [link("s1", "s2"), link("s2", "s3")],
    }
    graph, warnings, errors = graph_from_board(payload)
    assert errors == []
    assert graph is not None
    params = graph.node_map["b2"].params
    # 必须是 assign 而不是 expr：解释器只执行赋值，expr 能过结构校验但跑不起来
    assert "assign" in params
    assert params["assign"].startswith("step_")
    assert any("常量" in w for w in warnings)


def test_decision_label_is_cleaned_into_expression() -> None:
    payload = {
        "shapes": [
            shape("s1", "start", 0, 0, "开始"),
            shape("s2", "decision", 200, 0, "r > 0？"),
            shape("s3", "end", 600, 0, "结束"),
        ],
        "links": [link("s1", "s2"), link("s2", "s3")],
    }
    graph, _, errors = graph_from_board(payload)
    assert errors == []
    assert graph is not None
    assert graph.node_map["b2"].params["expr"] == "r > 0"


def test_empty_text_still_produces_a_node() -> None:
    payload = {
        "shapes": [
            shape("s1", "start", 0, 0, "开始"),
            shape("s2", "process", 200, 0, ""),
            shape("s3", "end", 400, 0, "结束"),
        ],
        "links": [link("s1", "s2"), link("s2", "s3")],
    }
    graph, warnings, errors = graph_from_board(payload)
    assert errors == []
    assert graph is not None
    assert graph.node_map["b2"].label == "处理"
    assert any("没写字" in w for w in warnings)


# ---------------------------------------------------------------- 能跑才算完


def test_output_variable_without_input_box_is_declared() -> None:
    """画板里只写「输出 n」没画输入框：n 必须补进 variables，否则执行 NameError。"""
    payload = {
        "shapes": [
            shape("s1", "start", 0, 200, "开始"),
            shape("s2", "process", 200, 200, "a = 1"),
            shape("s3", "output", 400, 200, "输出 n"),
        ],
        "links": [link("s1", "s2"), link("s2", "s3")],
    }
    graph, warnings, errors = graph_from_board(payload)
    assert errors == []
    assert graph is not None
    assert "n" in graph.variables
    assert any("n" in w and "输入" in w for w in warnings)

    result = MockAppService().execute(graph, {})
    assert result.success is True, result.error


def test_process_box_without_assignment_still_executes() -> None:
    """框里写成「a + b =」这种不是赋值的话：图必须仍然能跑，不能卡在 E005。"""
    payload = {
        "shapes": [
            shape("s1", "start", 0, 200, "开始"),
            shape("s2", "process", 200, 200, "a + b ="),
            shape("s3", "output", 400, 200, "输出 a"),
        ],
        "links": [link("s1", "s2"), link("s2", "s3")],
    }
    graph, _, errors = graph_from_board(payload)
    assert errors == []
    assert graph is not None
    result = MockAppService().execute(graph, {"a": 7})
    assert result.success is True, result.error
    assert result.outputs["b3"] == 7
