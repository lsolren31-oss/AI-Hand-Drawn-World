"""可点画布（``interface.graph_edit``）的纯逻辑。

"点图上的框 → 右边改它"这条链在浏览器里已经实测过（无头 Edge + CDP，点第一个框，
Python 收到 ``start``）。这里钉住的是它旁边那些**不需要浏览器**的判定：

1. 点到的 id 和图对不上时怎么办（刚删了那个节点、换了图）；
2. 画布用的 SVG 必须带 ``data-node``，且**不带**内部编号（那是给对照事件流的人看的）。
"""

from __future__ import annotations

import pytest

from interface import graph_edit
from ir import load_graph

ODD_EVEN = load_graph("tests/fixtures/ir/odd_even.flow.json")


# ---------------------------------------------------------------- 选中项


@pytest.mark.parametrize(
    ("clicked", "current", "ids", "expected"),
    [
        # 点了一个还在的节点：换过去
        ("cond", "start", {"start", "cond"}, "cond"),
        # 什么都没点（每次重跑都会拿到 None）：别把正在改的那张卡甩掉
        (None, "cond", {"start", "cond"}, "cond"),
        # 点了但图上已经没有它（刚在自己的面板里删了它 / 换了图）：保持原样
        ("gone", "cond", {"start", "cond"}, "cond"),
        ("gone", None, {"start"}, None),
        # 第一次点
        ("start", None, {"start"}, "start"),
        # 空图
        ("start", None, set(), None),
    ],
)
def test_selected_node_folds_a_click_into_the_current_selection(
    clicked: str | None, current: str | None, ids: set[str], expected: str | None
) -> None:
    assert graph_edit.selected_node(clicked, current, ids) == expected


# ---------------------------------------------------------------- 画布 SVG


def test_canvas_svg_marks_every_node_as_clickable() -> None:
    svg = graph_edit.svg_for_canvas(ODD_EVEN, None)
    assert svg.count('data-node="') == len(ODD_EVEN.nodes)
    for node in ODD_EVEN.nodes:
        assert f'data-node="{node.id}"' in svg


def test_canvas_svg_hides_internal_ids() -> None:
    """``n0`` 这种技术标识只给对照事件流的人看，校正时一律不出现。"""
    svg = graph_edit.svg_for_canvas(ODD_EVEN, None)
    assert 'font-family="monospace"' not in svg
    assert ">start<" not in svg


def test_canvas_svg_glows_on_the_selected_node() -> None:
    plain = graph_edit.svg_for_canvas(ODD_EVEN, None)
    hot = graph_edit.svg_for_canvas(ODD_EVEN, "cond")
    # 选中项多出一圈软光（软光矩形 + 描边矩形）
    assert 'opacity="0.08"' not in plain
    assert hot.count('opacity="0.08"') == 1


def test_canvas_svg_is_empty_for_an_empty_graph() -> None:
    assert graph_edit.svg_for_canvas(None, None) == ""


# ---------------------------------------------------------------- 挂载


def test_canvas_says_so_instead_of_rendering_an_empty_box() -> None:
    """空图不能挂一个空白组件（看上去像坏了）。"""
    from streamlit.testing.v1 import AppTest

    script = """
import streamlit as st
from interface import graph_edit

st.session_state["picked"] = graph_edit.canvas("", key="empty_canvas")
"""
    app = AppTest.from_string(script, default_timeout=60).run()
    assert [e.value for e in app.exception] == []
    assert app.session_state["picked"] is None
    assert any("先加一个步骤" in c.value for c in app.caption)
