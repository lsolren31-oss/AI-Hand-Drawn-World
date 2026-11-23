"""数据结构视图（``interface/ds_view.py``）的回归锁。

这个模块最容易犯的错不是"画得不好看"，而是**认错了还照画**：
把所有 list 都当栈，回放页就会冒出一堆意义不明的方框，比原始 JSON 更难读。
所以这里的重点是"不该画的坚决不画"，其次才是形状与差值高亮。
"""

from __future__ import annotations

import xml.etree.ElementTree as ET

import pytest

from interface.ds_view import View, compare, detect, to_svg

# ---------------------------------------------------------------- 识别


@pytest.mark.parametrize(
    ("name", "value", "kind"),
    [
        ("stack", [1, 2, 3], "stack"),
        ("stack_括号", ["("], "stack"),
        ("队列", [1, 2], "queue"),
        ("queue", [1, 2], "queue"),
        ("heap", [9, 5, 8], "heap"),
        ("大顶堆", [9, 5], "heap"),
    ],
)
def test_recognises_by_name(name: str, value: list, kind: str) -> None:
    view = detect(name, value)
    assert view is not None and view.kind == kind


def test_explicit_declaration_wins_over_name() -> None:
    """``variables[name]["structure"]`` 是显式声明，名字像什么都不重要。"""
    view = detect("随便一个名字", [1, 2], {"structure": "stack"})
    assert view is not None and view.kind == "stack"


def test_linked_list_recognised_by_shape() -> None:
    """``{id: {"val": .., "next": ..}}`` 就是链表——即使变量名叫 heap。"""
    nodes = {1: {"val": 3, "next": 2}, 2: {"val": 9, "next": 0}}
    view = detect("heap", nodes)
    assert view is not None and view.kind == "linkedlist"
    assert [cell.label for cell in view.cells] == ["3", "9"]


def test_plain_list_is_not_drawn() -> None:
    """普通数组不画：这一条是"宁可不画"原则的守卫。"""
    assert detect("vals", [1, 2, 3]) is None
    assert detect("total", 42) is None
    assert detect("nodes", {"a": 1}) is None


def test_internal_engine_variables_are_ignored() -> None:
    """引擎内部游标（``__s2w_for_*``）不是用户的变量，不能出现在视图里。"""
    assert detect("__s2w_for_loop", [1, 2]) is None


def test_linked_list_survives_a_cycle() -> None:
    """成环的链表要能画出来并标注，不能死循环。"""
    nodes = {1: {"val": 1, "next": 2}, 2: {"val": 2, "next": 1}}
    view = detect("nodes", nodes)
    assert view is not None and len(view.cells) == 2
    assert "环" in view.note


def test_long_sequences_are_truncated() -> None:
    """超过上限只画前若干个：回放页不能被一张大图拖死。"""
    view = detect("stack", list(range(100)))
    assert view is not None and len(view.cells) == 24
    assert "只画前" in view.note


# ---------------------------------------------------------------- 差值高亮


def test_compare_marks_new_elements() -> None:
    before = detect("stack", [3, 5])
    after = compare(before, detect("stack", [3, 5, 7]))
    assert [cell.state for cell in after.cells] == ["", "", "new"]


def test_compare_marks_changed_value() -> None:
    before = detect("heap", [9, 5, 8])
    after = compare(before, detect("heap", [9, 8, 5]))
    assert [cell.state for cell in after.cells] == ["", "changed", "changed"]


def test_compare_mentions_removed_position() -> None:
    """出栈的提示只能来自差值：引擎事件里没有"刚才弹了谁"。"""
    before = detect("stack", [3, 5, 7])
    after = compare(before, detect("stack", [3, 5]))
    assert "刚移除" in after.note


def test_compare_without_previous_is_identity() -> None:
    view = detect("stack", [1, 2])
    assert compare(None, view) == view


def test_compare_across_kinds_does_not_mark() -> None:
    """上一步是栈、这步变链表：没有可比性，不要瞎标高亮。"""
    before = detect("x", [1, 2], {"structure": "stack"})
    after = compare(before, detect("nodes", {1: {"val": 1, "next": 0}}))
    assert all(cell.state == "" for cell in after.cells)


# ---------------------------------------------------------------- 渲染


@pytest.mark.parametrize(
    ("name", "value"),
    [
        ("stack", [3, 5, 7]),
        ("queue", [1, 2, 3]),
        ("heap", [9, 5, 8, 1, 3, 7]),
        ("nodes", {1: {"val": 3, "next": 2}, 2: {"val": 9, "next": 0}}),
        ("stack", []),          # 空栈
        ("heap", []),           # 空堆
    ],
)
def test_svg_is_well_formed(name: str, value: object) -> None:
    """每个视图都要产出**合法** SVG（自闭合、转义、属性齐全）。

    用 XML 解析器验，而不是 `assert "<svg" in text` —— 后者连标签不闭合都发现不了。
    """
    view = detect(name, value)
    assert view is not None
    ET.fromstring(to_svg(view))


def test_svg_escapes_user_values() -> None:
    """栈里放一段 HTML，不能把标签注入进 SVG。"""
    view: View = detect("stack", ["<script>alert(1)</script>"])
    assert view is not None
    svg = to_svg(view)
    assert "<script>" not in svg
    assert "&lt;script&gt;" in svg
    ET.fromstring(svg)


def test_svg_shows_all_visible_values() -> None:
    view = detect("heap", [9, 5, 8])
    svg = to_svg(view)
    for value in ("9", "5", "8"):
        assert f">{value}<" in svg


def test_svg_respects_light_mode() -> None:
    """深浅色跟随主题：浅色下文字必须是深色，否则白底白字等于没写。"""
    view = detect("stack", [1])
    dark = to_svg(view, mode="dark")
    light = to_svg(view, mode="light")
    assert dark != light
    assert "#0F172A" in light   # light 的 text 色
    assert "#E9EEFA" in dark    # dark 的 text 色
