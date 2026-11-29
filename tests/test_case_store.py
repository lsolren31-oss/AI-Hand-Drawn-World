"""验收用例文件（`.cases.json`）的回归锁。

要钉住的四件事：

1. **往返一致**：`dump_cases` 写出去的东西，`parse_cases` 读回来必须还是同一批用例
   （含中文、含 label、含数字期望、含 origin）—— 导一次再导一次不能越导越少；
2. **三种写法都认**：带 `version` 的对象、只有 `cases` 的对象、裸数组；
3. **读不懂就报错，不猜**：坏 JSON、空文件、空数组、字段名打错、布尔期望，
   每条都要说清"第几条、哪个字段"。悄悄跳过一条 = 用户以为验全了；
4. **`save_cases` 不留坑**：空列表拒写（写出去下次导入会被自己拒掉）、
   目录不存在自动建、后缀不对自动补。
"""

from __future__ import annotations

from pathlib import Path

import pytest

from engines.blueprint import Case
from engines.coverage import ORIGIN_USER, ORIGIN_WITNESS
from storage.case_store import (
    MAX_CASES,
    CaseFileError,
    dump_cases,
    load_cases,
    parse_cases,
    save_cases,
)

_SAMPLE = [
    Case({"user": "alice", "pwd": "abcdefgh"}, "注册成功", "密码够长"),
    Case({"user": "alice", "pwd": "abc"}, "密码太短"),
]


# ---------------------------------------------------------------- 往返


def test_round_trip_keeps_every_field() -> None:
    """写出去再读回来，必须还是同一批用例（中文不转义、label 不丢）。"""
    text = dump_cases(_SAMPLE, graph_name="用户中心")
    assert "注册成功" in text, "中文要原样写，不要 \\uXXXX"
    assert parse_cases(text) == _SAMPLE


def test_dump_writes_a_graph_hint_but_parse_does_not_depend_on_it() -> None:
    """`graph` 只是抬头：删掉它，用例照样能读（同一组输入在两张图上跑是合理需求）。"""
    text = dump_cases(_SAMPLE, graph_name="用户中心")
    assert "用户中心" in text
    without = text.replace('"graph": "用户中心",', "")
    assert parse_cases(without) == _SAMPLE


def test_bare_array_is_accepted() -> None:
    """裸数组也认 —— 那份文件多半是脚本生成的，不该逼它套一层对象。"""
    cases = parse_cases('[{"inputs": {"n": 7}, "expect": "28"}]')
    assert cases == [Case({"n": 7}, "28")]


def test_numeric_expect_is_converted_to_text() -> None:
    """期望值写 `28`（数字）和写 `"28"` 是一回事：判定比的是显示出来的那个字符串。"""
    assert parse_cases('[{"expect": 28}]')[0].expect == "28"
    assert parse_cases('[{"expect": 3.5}]')[0].expect == "3.5"


def test_label_is_optional_and_blank_labels_are_dropped_from_the_file() -> None:
    """没有 label 的用例不写空字段 —— 文件要能一眼看出哪条是给人读的备注。"""
    text = dump_cases([Case({"n": 1}, "1")])
    assert '"label"' not in text
    assert parse_cases(text)[0].label == ""


def test_expect_can_be_left_empty() -> None:
    """不给期望是合法的：那条用例只验"跑得下去"（引擎侧状态是「跑通」，不是通过）。"""
    cases = parse_cases('[{"inputs": {"n": 3}}]')
    assert cases[0].has_expect is False


# ---------------------------------------------------------------- 拒绝


def test_empty_text_is_rejected() -> None:
    with pytest.raises(CaseFileError, match="空"):
        parse_cases("   ")


def test_broken_json_reports_line_and_column() -> None:
    """手改出来的文件最常见的坏法是一个逗号 —— 报行列比报"解析失败"有用得多。"""
    with pytest.raises(CaseFileError, match="第 1 行"):
        parse_cases('[{"inputs": {},}]' + "\n")


def test_zero_cases_is_an_error_not_an_empty_success() -> None:
    """0 条用例导进去等于什么都没验，这种"看起来成功的空动作"必须拒掉。"""
    with pytest.raises(CaseFileError, match="一条用例都没有"):
        parse_cases("[]")
    with pytest.raises(CaseFileError, match="一条用例都没有"):
        parse_cases('{"cases": []}')


def test_inputs_must_be_an_object() -> None:
    with pytest.raises(CaseFileError, match="第 1 条用例的 inputs"):
        parse_cases('[{"inputs": [1, 2]}]')


def test_boolean_expect_is_rejected_with_a_fix_hint() -> None:
    """`true` 永远不可能命中（界面显示的是「真」），留着它就是留个坑。"""
    with pytest.raises(CaseFileError) as caught:
        parse_cases('[{"expect": true}]')
    assert "真" in str(caught.value) and "true" in str(caught.value)


def test_misspelled_field_is_rejected() -> None:
    """字段名打错会跑成"什么都不验"，所以不能当未知键忽略。"""
    with pytest.raises(CaseFileError, match="innputs"):
        parse_cases('[{"innputs": {"n": 1}}]')


def test_future_version_is_rejected_instead_of_guessed() -> None:
    with pytest.raises(CaseFileError, match="版本"):
        parse_cases('{"version": 2, "cases": [{"inputs": {"n": 1}}]}')


def test_too_many_cases_is_rejected() -> None:
    rows = ",".join(f'{{"inputs": {{"n": {i}}}, "expect": "1"}}' for i in range(MAX_CASES + 1))
    with pytest.raises(CaseFileError, match=str(MAX_CASES)):
        parse_cases(f"[{rows}]")


def test_error_points_at_the_right_case() -> None:
    """错在第 3 条就要说第 3 条：说"文件有错"等于让用户自己数。"""
    text = (
        '[{"inputs": {"n": 1}}, {"inputs": {"n": 2}}, {"inputs": {"n": 3}, "expect": false}]'
    )
    with pytest.raises(CaseFileError, match="第 3 条用例"):
        parse_cases(text)


# ---------------------------------------------------------------- 落盘


def test_save_then_load_round_trip(tmp_path: Path) -> None:
    target = tmp_path / "sub" / "demo.cases.json"
    written = save_cases(target, _SAMPLE, graph_name="用户中心")

    assert Path(written) == target
    assert target.exists(), "父目录不存在时要自动建"
    assert load_cases(target) == _SAMPLE


def test_save_adds_json_suffix_when_missing(tmp_path: Path) -> None:
    """用户写 `out/我的用例` 也能存成 `我的用例.json`（不猜内容，只补后缀）。"""
    written = save_cases(tmp_path / "我的用例", _SAMPLE)
    assert written.endswith(".json")
    assert Path(written).exists()


def test_save_refuses_to_write_an_empty_file(tmp_path: Path) -> None:
    """空文件写出去，下次导入会被自己的解析器拒掉 —— 那个坑留给用户不如现在就说。"""
    with pytest.raises(CaseFileError, match="没有用例"):
        save_cases(tmp_path / "empty.cases.json", [])


def test_load_missing_file_raises_oserror(tmp_path: Path) -> None:
    """文件不存在是 ``OSError``，内容坏了是 ``CaseFileError`` —— 两种要能分开。"""
    with pytest.raises(OSError):
        load_cases(tmp_path / "nope.cases.json")


# ---------------------------------------------------------------- origin：这组输入是谁挑的


def test_origin_round_trips_only_when_it_is_not_yours() -> None:
    """补出来的用例要把 ``origin`` 存下来，自己的不存 —— 文件干净，人改也不会被呛到。"""
    cases = [
        Case(inputs={"pwd": "abc"}, expect="", label="补的", origin=ORIGIN_WITNESS),
        Case(inputs={"pwd": "abcdefgh"}, expect="注册成功", label="自己写的"),
    ]
    text = dump_cases(cases)
    assert '"origin": "witness"' in text
    assert text.count('"origin"') == 1
    assert [item.origin for item in parse_cases(text)] == [ORIGIN_WITNESS, ORIGIN_USER]


def test_missing_origin_means_yours() -> None:
    """老文件（没有 origin 字段）读出来必须是 ``user`` —— 不能凭空把人写成"补的"。"""
    text = '{"version": 1, "cases": [{"inputs": {"n": 1}, "expect": ""}]}'
    assert parse_cases(text)[0].origin == ORIGIN_USER


def test_unknown_origin_is_rejected_not_guessed() -> None:
    """写了个不认识的值：那是"以为标上了"，看板的账会假，所以直接报错。"""
    text = '{"cases": [{"inputs": {"n": 1}, "origin": "robot"}]}'
    with pytest.raises(CaseFileError, match="origin"):
        parse_cases(text)


def test_origin_field_is_counted_by_the_typo_guard() -> None:
    """``origins`` 这种拼写错误要落到"认不得的字段"上，不能悄悄当 user 过去。"""
    with pytest.raises(CaseFileError, match="认不得的字段"):
        parse_cases('{"cases": [{"inputs": {}, "origins": "witness"}]}')
