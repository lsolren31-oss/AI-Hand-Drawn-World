"""受限表达式求值器（A4）测试。

A4 的安全边界全靠这一层：图里的表达式来自 LLM / 手绘识别，属于不可信输入。
因此这里既有"能算对"的正向用例，也有**大量"必须拒绝"的负向用例**——
负向用例失败的后果是任意代码执行，比算错严重得多。

覆盖五块：
1. 支持的语言子集算得对（算术 / 比较 / 布尔 / 三元 / 下标 / 容器 / 白名单函数）；
2. 白名单外的语法全部拒绝，且消息里能看出"不支持什么"；
3. 资源防护（超长表达式、超大幂、超大整数）；
4. 赋值语句（PROCESS 用）的合法与非法形态；
5. 静态校验入口（A8 复用）在未声明变量上的表现。
"""

from __future__ import annotations

import pytest

from engines.errors import AssignmentError, ExpressionError
from engines.expression import (
    MAX_EXPRESSION_LENGTH,
    SAFE_FUNCTIONS,
    evaluate,
    run_assignment,
    validate_expression,
)

ENV = {
    "n": 7,
    "i": 3,
    "total": 12,
    "name": "小明",
    "xs": [3, 1, 2],
    "d": {"k": 5},
    "flag": True,
}


# ==================== 1. 语言子集算得对 ====================

@pytest.mark.parametrize(
    ("expression", "expected"),
    [
        ("1 + 2 * 3", 7),                      # 优先级
        ("(1 + 2) * 3", 9),                    # 括号
        ("7 // 2", 3),                         # 整除
        ("7 % 2", 1),                          # 取模
        ("-i + 1", -2),                        # 一元负号
        ("+i", 3),
        ("2 ** 10", 1024),
        ("total + i", 15),                     # 变量
        ("i <= n", True),                      # 比较
        ("i != n", True),
        ("1 < i < n <= 10", True),             # 比较链（Python 语义）
        ("i > 5", False),
        ("not flag", False),                   # 布尔
        ("flag and i > 1", True),
        ("i > 100 or n == 7", True),
        ("name", "小明"),
        ("name + '来了'", "小明来了"),           # 字符串拼接
        ("len(name)", 2),
        ("xs[0]", 3),                          # 下标
        ("xs[-1]", 2),
        ("xs[0:2]", [3, 1]),                   # 切片
        ("d['k'] * 2", 10),
        ("len(xs) + d['k']", 8),
        ("'偶数' if n % 2 == 0 else '奇数'", "奇数"),  # 三元
        ("[i, i + 1]", [3, 4]),                # 列表字面量
        ("(1, 2)", (1, 2)),
        ("{'a': 1}['a']", 1),
        ("sum(range(1, 5))", 10),              # 白名单函数组合
        ("max(xs) - min(xs)", 2),
        ("sorted(xs)", [1, 2, 3]),
        ("abs(-3)", 3),
        ("round(3.567, 1)", 3.6),
        ("int('42') + float('0.5')", 42.5),
        ("str(i)", "3"),
        ("any([0, 1])", True),
        ("all([1, 2])", True),
        ("bool(0)", False),
        ("None", None),
    ],
)
def test_evaluate_supported_subset(expression: str, expected: object) -> None:
    assert evaluate(expression, ENV) == expected


def test_boolean_operators_short_circuit() -> None:
    """``and`` 短路：右边有未定义变量也不该被求值。"""
    assert evaluate("0 and undefined_var", ENV) == 0
    assert evaluate("1 or undefined_var", ENV) == 1


def test_ternary_is_lazy() -> None:
    """三元只求值被选中的分支，与 Python 一致。"""
    assert evaluate("1 if flag else undefined_var", ENV) == 1


def test_and_or_return_operand_like_python() -> None:
    """与 Python 语义对齐（B5 生成的代码要能对得上）。"""
    assert evaluate("0 or 'x'", ENV) == "x"
    assert evaluate("'a' and 0", ENV) == 0


# ==================== 2. 白名单外的语法必须拒绝 ====================

@pytest.mark.parametrize(
    "expression",
    [
        '__import__("os")',                    # 直接调危险函数
        "name.upper()",                        # 方法调用（属性访问）
        "name.__class__",                      # 属性链
        "lambda x: x",                         # lambda
        "[x for x in xs]",                     # 列表推导
        "{k: 1 for k in xs}",                  # 字典推导
        "(x for x in xs)",                     # 生成器
        'f"{n}"',                              # f-string
        "[*xs]",                               # 解包
        "i is n",                              # is 比较
        "xs.append(1)",                        # 方法调用
        "open('a.txt')",                       # 非白名单函数
        "print(1)",                            # 非白名单函数
        "_secret + 1",                         # 下划线开头的名字
        "[1, 2][0:1:1:1]",                     # 非法切片
    ],
)
def test_rejects_anything_outside_whitelist(expression: str) -> None:
    with pytest.raises(ExpressionError):
        evaluate(expression, ENV)


def test_rejection_message_explains_why() -> None:
    with pytest.raises(ExpressionError) as exc:
        evaluate("name.upper()", ENV)
    message = str(exc.value)
    assert "方法调用" in message or "属性" in message


def test_unknown_function_suggests_close_name() -> None:
    with pytest.raises(ExpressionError) as exc:
        evaluate("lenn(xs)", ENV)
    assert "是否想用" in str(exc.value)


def test_undefined_variable_suggests_close_name() -> None:
    with pytest.raises(ExpressionError) as exc:
        evaluate("totl + 1", ENV)
    message = str(exc.value)
    assert "未定义" in message and "total" in message


def test_error_carries_column_number() -> None:
    """语法错要能定位到列（界面才能把光标指到出错位置）。"""
    with pytest.raises(ExpressionError) as exc:
        evaluate("1 + * 2", ENV)
    assert "列" in str(exc.value)


# ==================== 3. 资源防护 ====================

def test_rejects_too_long_expression() -> None:
    with pytest.raises(ExpressionError):
        evaluate("1" + " + 1" * (MAX_EXPRESSION_LENGTH // 2), ENV)


def test_rejects_huge_power() -> None:
    with pytest.raises(ExpressionError) as exc:
        evaluate("2 ** 100000", ENV)
    assert "幂指数" in str(exc.value)


def test_rejects_huge_integer_result() -> None:
    big = "9" * 900  # 900 位 × 900 位 ≈ 1800 位十进制，超过 4096 位二进制上限
    with pytest.raises(ExpressionError):
        evaluate(f"{big} * {big}", ENV)


def test_division_by_zero_reports_clearly() -> None:
    with pytest.raises(ExpressionError) as exc:
        evaluate("n / 0", ENV)
    assert "除数为零" in str(exc.value)


def test_type_mismatch_reports_clearly() -> None:
    with pytest.raises(ExpressionError) as exc:
        evaluate("name - 1", ENV)
    assert "类型不匹配" in str(exc.value)


def test_rejects_non_string_and_empty() -> None:
    with pytest.raises(ExpressionError):
        evaluate("", ENV)  # type: ignore[arg-type]
    with pytest.raises(ExpressionError):
        evaluate(123, ENV)  # type: ignore[arg-type]


def test_safe_functions_are_pure_builtins() -> None:
    """白名单里不能混进任何 IO / 反射类函数。"""
    assert not ({"eval", "exec", "open", "compile", "getattr", "setattr", "__import__"}
                & set(SAFE_FUNCTIONS))


# ==================== 4. 赋值语句 ====================

def test_assignment_updates_variables() -> None:
    env = {"total": 0, "i": 1}
    assert run_assignment("total = total + i", env) == {"total": 1}
    assert env == {"total": 1, "i": 1}


def test_augmented_assignment() -> None:
    env = {"i": 1}
    assert run_assignment("i += 2", env) == {"i": 3}
    assert env["i"] == 3


def test_multiple_assignments_in_one_statement() -> None:
    env: dict = {}
    updated = run_assignment("a = 1; b = a + 1", env)
    assert updated == {"a": 1, "b": 2}
    assert env == {"a": 1, "b": 2}


def test_multiline_assignment() -> None:
    env: dict = {}
    run_assignment("a = 1\nb = 2", env)
    assert env == {"a": 1, "b": 2}


def test_assignment_supports_expressions() -> None:
    env = {"xs": [1, 2, 3]}
    run_assignment("first = xs[0]", env)
    assert env["first"] == 1


@pytest.mark.parametrize(
    "statement",
    [
        "a, b = 1, 2",       # 元组解包
        "a = b = 1",         # 链式赋值
        "obj.x = 1",         # 属性赋值
        "xs[0] = 1",         # 下标赋值
        "total + 1",         # 不是赋值
        "del total",         # 删除
        "pass",
        "while True: pass",
        "import os",
        "_tmp = 1",          # 内部命名空间
    ],
)
def test_rejects_unsupported_assignment_forms(statement: str) -> None:
    with pytest.raises(AssignmentError):
        run_assignment(statement, {"total": 1, "xs": [1], "obj": object()})


def test_augmented_assignment_requires_existing_value() -> None:
    with pytest.raises(AssignmentError) as exc:
        run_assignment("counter += 1", {})
    assert "还没有值" in str(exc.value)


def test_assignment_rejects_expression_escape() -> None:
    """赋值语句里的右值同样受白名单约束。"""
    with pytest.raises(ExpressionError):
        run_assignment('x = __import__("os").system("echo hi")', {})


# ==================== 5. 静态校验（A8 复用） ====================

def test_validate_expression_passes_for_known_names() -> None:
    validate_expression("n % 2 == 0", known_names=["n"])
    validate_expression("i <= n and total > 0", known_names=["i", "n", "total"])


def test_validate_expression_flags_unknown_name() -> None:
    with pytest.raises(ExpressionError) as exc:
        validate_expression("m % 2 == 0", known_names=["n"])
    assert "未声明" in str(exc.value)


def test_validate_expression_flags_syntax_error() -> None:
    with pytest.raises(ExpressionError):
        validate_expression("n %")
