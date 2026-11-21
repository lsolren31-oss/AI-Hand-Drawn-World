"""文字 → 语句的规则解析（纯函数，不联网）。

这一层的价值是"能认的别花钱"：手绘图上大半是 `S = S - 1`、`i++`、`S<0?` 这类
本来就是伪代码的字，交给模型既慢（实测 160 秒）又不稳。所以规则先吃，认不出才问。
"""

from __future__ import annotations

import pytest

from engines.statement_parser import (
    declare_names,
    infer_default,
    iter_names,
    looks_like_call,
    parse_assignment,
    parse_condition,
)

# ==================== 赋值 ====================


@pytest.mark.parametrize("raw, expected", [
    ("S = S - 1", "S = S - 1"),
    ("total += i", "total += i"),
    ("x = 0", "x = 0"),
    ("i++", "i += 1"),
    ("i--", "i -= 1"),
    ("面积 <- 3.14*r*r", "面积 = 3.14*r*r"),
    ("＝ 不算目标", None),          # 只有运算符没有左值
])
def test_parse_assignment(raw: str, expected: str | None) -> None:
    parsed = parse_assignment(raw)
    assert (parsed.text if parsed else None) == expected


@pytest.mark.parametrize("raw", ["S-1", "得到一个方案", "", "S == 0", "going_down(S-1)"])
def test_parse_assignment_refuses_to_guess(raw: str) -> None:
    """认不出就返回 None，**不猜**目标变量。

    把 `S-1` 猜成 `S = S-1` 会静默改掉某个变量的值——猜错比留空更糟。
    `S == 0` 是判断，在处理框里当赋值会变成语法错，一律交给模型。
    """
    assert parse_assignment(raw) is None


# ==================== 条件 ====================


@pytest.mark.parametrize("raw, expected", [
    ("S=0?", "S==0"),
    ("S<0？", "S<0"),
    ("n ≥ 10", "n >= 10"),
    ("a ≠ b", "a != b"),
    ("x >= 1 and y != 2", "x >= 1 and y != 2"),
])
def test_parse_condition_normalizes_handwriting(raw: str, expected: str) -> None:
    parsed = parse_condition(raw)
    assert parsed is not None and parsed.text == expected


@pytest.mark.parametrize("raw", ["flag", "", "是"])
def test_parse_condition_needs_an_operator(raw: str) -> None:
    """没有比较/算术运算符就不是条件——`flag` 会被执行内核判成"恒真假"里的运气项。"""
    assert parse_condition(raw) is None


# ==================== 变量与类型 ====================


def test_iter_names_ignores_string_contents() -> None:
    """`step2 = '得到一个方案'` 里的中文是字符串内容，不是变量名。

    漏了这条，代码生成会凭空多出一个名叫「得到一个方案」的函数参数
    （中文是合法标识符，正则拦不住）。
    """
    assert iter_names("step2 = '得到一个方案'") == ["step2"]
    # f-string 整段被当字面量剔掉：白名单不支持 f-string，里面的占位符不算变量
    assert iter_names('x = f"总计{v}"') == ["x"]


def test_declare_names_adds_missing_variables() -> None:
    variables: dict[str, dict] = {}
    added = declare_names("S = S - 1", variables)
    assert added == ["S"]
    assert variables["S"] == {"type": "int", "default": 0}


def test_declare_names_keeps_existing_declaration() -> None:
    variables = {"S": {"type": "float", "default": 1.5}}
    assert declare_names("S = S - 1", variables) == []
    assert variables["S"] == {"type": "float", "default": 1.5}


@pytest.mark.parametrize("value, kind", [
    ("1", "int"),
    ("1.5", "float"),
    ("'文本'", "str"),
    ('"文本"', "str"),
    ("True", "bool"),
    ("S - 1", "int"),  # 猜不到就按整数
])
def test_infer_default(value: str, kind: str) -> None:
    assert infer_default(value)["type"] == kind


def test_looks_like_call() -> None:
    """外部函数调用要被识别出来——它注定进不了生成代码，得给用户解释。"""
    assert looks_like_call("going_down(S-1)")
    assert not looks_like_call("得到一个方案")
