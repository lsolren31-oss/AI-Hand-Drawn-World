"""简单模式校正页的纯函数（C4）。

页面本身由 ``test_interface_pages`` 的 AppTest 用例跑，这里只钉住三件容易静默
出错的小事：

1. **params(JSON) ↔ 人话** 的往返。写错一个键名，用户填的"方案 = 1"就存在
   一个没人读的字段里 —— 页面上看得见，生成的代码里没有，比报错更糟。
2. **校验提示说人话**。"语法错误（invalid syntax）"对着不懂编程的人等于没说。
3. **枚举不漏翻**。漏一种，那种节点的下拉里就只剩 ``TOOL_CALL``。
"""

from __future__ import annotations

import json

import pytest

from interface.simple_editor import (
    _BRANCH_BACK,
    _BRANCH_CN,
    _HINTS,
    _KIND_CN,
    _PARAM_KEY,
    _explain,
    _impl_of,
    _set_impl,
    node_options,
)
from ir.flow_ir import Domain
from ir.registry import kinds_for

# ---------------------------------------------------------------- params ↔ 人话


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ('{"assign": "方案 = 1"}', ("assign", "方案 = 1")),
        ('{"expr": "n % 2 == 0"}', ("expr", "n % 2 == 0")),
        ('{"cond": "i < n"}', ("cond", "i < n")),
        ('{"var": "n"}', ("var", "n")),
        # 界面写回时存的是 dict（data_editor 回来的是 records），也得认
        ({"expr": "S == 0"}, ("expr", "S == 0")),
        # 空 / 坏 JSON / 非 dict：一律当"没填"，不能让页面抛栈
        ("", ("", "")),
        (None, ("", "")),
        ("{不是合法 JSON", ("", "")),
        ('["a"]', ("", "")),
        ('{"position": {"x": 0}}', ("", "")),
    ],
)
def test_impl_of_reads_the_implementation_field(raw, expected) -> None:
    assert _impl_of({"params": raw}) == expected


def test_impl_of_prefers_assign_over_other_keys() -> None:
    """同时有多个键时按固定优先级取 —— 否则一张图上改出来的东西会飘。"""
    raw = json.dumps({"expr": "b", "assign": "a"})
    assert _impl_of({"params": raw}) == ("assign", "a")


@pytest.mark.parametrize(
    ("kind", "text", "expected"),
    [
        ("PROCESS", "方案 = 1", '{"assign": "方案 = 1"}'),
        ("CONDITION", "S == 0", '{"expr": "S == 0"}'),
        ("WHILE", "i < n", '{"cond": "i < n"}'),
        ("INPUT", "n", '{"var": "n"}'),
        ("OUTPUT", "面积", '{"expr": "面积"}'),
        ("FOR", "range(n)", '{"iter": "range(n)"}'),
    ],
)
def test_set_impl_writes_the_key_the_kind_expects(kind: str, text: str, expected: str) -> None:
    row: dict = {"params": ""}
    _set_impl(row, kind, text)
    assert row["params"] == expected


def test_set_impl_drops_the_stale_key_when_kind_changes() -> None:
    """判断改成处理：``expr`` 必须清掉，否则 params 里两个键并存、读哪个都说不清。"""
    row = {"params": '{"expr": "S == 0", "join_key": "k"}'}
    _set_impl(row, "PROCESS", "方案 = 1")
    params = json.loads(row["params"])
    assert params["assign"] == "方案 = 1"
    assert "expr" not in params
    # 不认识的键不该被顺手删掉（以后加了新参数，这里不该悄悄丢）
    assert params["join_key"] == "k"


def test_set_impl_clears_params_when_the_box_is_emptied() -> None:
    row = {"params": '{"assign": "方案 = 1"}'}
    _set_impl(row, "PROCESS", "   ")
    assert row["params"] == ""


def test_set_impl_ignores_kinds_that_have_no_implementation() -> None:
    """开始 / 结束没有"实现"这一格，写进去就是脏数据。"""
    row = {"params": ""}
    _set_impl(row, "START", "随便写点什么")
    assert row["params"] == ""


def test_impl_of_and_set_impl_round_trip() -> None:
    """改了再读回来必须一模一样 —— 这是"卡片里看到的就是图里存的"的唯一保证。"""
    row: dict = {"params": '{"assign": "总数 = 总数 + n"}'}
    key, text = _impl_of(row)
    _set_impl(row, "PROCESS", text)
    assert _impl_of(row) == (key, text)


# ---------------------------------------------------------------- 校验提示


@pytest.mark.parametrize("kind", ["CONDITION", "WHILE", "FOR", "OUTPUT"])
def test_explain_accepts_valid_expressions(kind: str) -> None:
    assert _explain(kind, "n % 2 == 0") is None


def test_explain_accepts_a_valid_assignment() -> None:
    assert _explain("PROCESS", "方案 = 方案 + 1") is None


def test_explain_turns_a_single_equals_into_the_fixed_line() -> None:
    """最常犯的错：心里想"等于"，手上写了一个 ``=``。

    只说"语法错误"没人知道该数等号；直接把改好的那一行给出来，照着抄就行。
    """
    hint = _explain("CONDITION", "n = 0")
    assert hint is not None
    assert "`n == 0`" in hint
    assert "两个等号" in hint


@pytest.mark.parametrize("text", ["n >= 0", "n <= 0", "n != 0", "n == 0"])
def test_explain_does_not_mistake_comparisons_for_assignments(text: str) -> None:
    """``>=`` / ``<=`` / ``!=`` / ``==`` 里也含 ``=``，不能被当成"写错了一个等号"。"""
    assert _explain("CONDITION", text) is None


def test_explain_reports_a_broken_expression_in_plain_words() -> None:
    hint = _explain("CONDITION", "n % 2 ==")
    assert hint is not None
    assert "S == 0" in hint, "要示范一个正确的写法"
    assert "invalid syntax" not in hint, "别把英文报错原文丢给用户"


def test_explain_reports_a_process_line_that_is_not_an_assignment() -> None:
    hint = _explain("PROCESS", "得到一个方案")
    assert hint is not None
    assert "变量 = 算式" in hint


def test_explain_accepts_a_plain_variable_name_for_input() -> None:
    assert _explain("INPUT", "总数_2") is None


def test_explain_rejects_a_variable_name_with_spaces() -> None:
    hint = _explain("INPUT", "总数 2")
    assert hint is not None
    assert "字母、数字、下划线" in hint


def test_explain_leaves_start_and_end_alone() -> None:
    assert _explain("START", "") is None
    assert _explain("END", "") is None


# ---------------------------------------------------------------- 枚举不漏翻


@pytest.mark.parametrize("domain", list(Domain))
def test_every_kind_has_a_plain_chinese_label(domain: Domain) -> None:
    """每种节点都得有中文名，否则下拉里会露出 ``TOOL_CALL`` 这种原文。"""
    missing = [k.value for k in kinds_for(domain) if k.value not in _KIND_CN]
    assert missing == []


def test_every_kind_that_takes_params_declares_a_key_and_a_hint() -> None:
    """有参数的四种必须能填、能照抄示例；``_KIND_CN`` 里有但没这两个的，
    落到卡片上就成了"不用填东西"——用户会以为图是对的。"""
    for kind, key in _PARAM_KEY.items():
        assert kind in _KIND_CN, f"{kind} 没有中文名"
        assert key, f"{kind} 没有参数键"
        assert kind in _HINTS, f"{kind} 没有示例"


def test_branch_labels_round_trip() -> None:
    """是 / 否 ↔ True / False 必须一一对应，错一个就会把"否"那条走成"是"。"""
    assert [v for v in _BRANCH_CN.values() if v] == ["True", "False"]
    for cn, ir_label in _BRANCH_CN.items():
        assert _BRANCH_BACK[ir_label] == cn


# ---------------------------------------------------------------- 下拉文字


def test_node_options_shows_the_text_on_the_box_not_the_id() -> None:
    rows = [
        {"id": "start", "label": "开始"},
        {"id": "n3", "label": "得到一个方案"},
        {"id": "n4", "label": ""},
    ]
    assert node_options(rows) == {
        "start": "开始",
        "n3": "得到一个方案",
        "n4": "（没写字）",
    }


def test_node_options_disambiguates_duplicate_text() -> None:
    """两张框都写「结束」时，光看文字分不出是哪一个 —— 补个序号，而不是退回 id。"""
    rows = [{"id": "a", "label": "结束"}, {"id": "b", "label": "结束"}]
    assert node_options(rows) == {"a": "结束", "b": "结束（第 2 个）"}


def test_node_options_skips_rows_without_an_id() -> None:
    """表里点了"+"还没填 id 的空行不能进下拉，否则选中它一切就崩。"""
    assert node_options([{"id": "", "label": "x"}, {"label": "y"}]) == {}
