"""执行上下文（A4）测试 —— 变量环境的初始化、类型转换与快照隔离。

这三件事出错的表现都很隐蔽，所以单独成文件：

- **初始化优先级**错了 → 界面上传的输入被声明的默认值悄悄盖掉；
- **类型转换**漏了 → 界面传来的 ``"3"`` 原样进环境，`i <= n` 立刻抛"int 与 str 不可比"；
- **快照不深拷贝** → C 的事件回放里每条记录都显示最终值（最难发现的一类）。

不可转换时的行为也钉住：抛 `InputError` 并带变量名与来源，**不静默补 None**。
"""

from __future__ import annotations

import pytest

from engines.context import (
    INTERNAL_PREFIX,
    StateContext,
    build_initial_variables,
)
from engines.errors import AssignmentError, ExpressionError, InputError
from ir.flow_ir import FlowGraph


def graph_with(variables: dict) -> FlowGraph:
    """START → END 的最小合法图，只关心 variables。"""
    return FlowGraph.model_validate(
        {
            "domain": "flowchart",
            "name": "ctx",
            "nodes": [{"id": "s", "kind": "START"}, {"id": "e", "kind": "END"}],
            "edges": [{"from": "s", "to": "e"}],
            "variables": variables,
            "provenance": {"source": "manual"},
        }
    )


# ==================== 初始化优先级 ====================


def test_defaults_are_used_when_no_input() -> None:
    variables = build_initial_variables(graph_with({"n": {"type": "int", "default": 5}}))
    assert variables == {"n": 5}


def test_input_overrides_default() -> None:
    variables = build_initial_variables(
        graph_with({"n": {"type": "int", "default": 5}}), {"n": 9}
    )
    assert variables == {"n": 9}


def test_literal_declaration_form_is_accepted() -> None:
    """手写 JSON 常常直接写 `{"n": 0}`，不带 type/default 结构。"""
    assert build_initial_variables(graph_with({"n": 0})) == {"n": 0}


def test_declared_without_default_and_input_stays_absent() -> None:
    """没有 default 也没有输入：先不放进环境，交给 INPUT 节点报"缺少输入"。"""
    assert build_initial_variables(graph_with({"n": {"type": "int"}})) == {}


def test_undeclared_inputs_are_still_accepted() -> None:
    """`--input n=7` 不该因为忘了声明就失败（演示时很常见）。"""
    variables = build_initial_variables(graph_with({}), {"n": 7, "name": "小明"})
    assert variables == {"n": 7, "name": "小明"}


# ==================== 类型转换 ====================


@pytest.mark.parametrize(
    ("decl", "given", "expected"),
    [
        ({"type": "int", "default": 0}, "42", 42),
        ({"type": "int", "default": 0}, " 7 ", 7),
        ({"type": "int", "default": 0}, 3.0, 3),
        ({"type": "int", "default": 0}, True, 1),
        ({"type": "float", "default": 0.0}, "3.5", 3.5),
        ({"type": "str", "default": ""}, 42, "42"),
        ({"type": "bool", "default": False}, "是", True),
        ({"type": "bool", "default": False}, "否", False),
        ({"type": "bool", "default": False}, "TRUE", True),
        ({"type": "bool", "default": False}, 0, False),
        ({"type": "list", "default": []}, [1, 2], [1, 2]),
        ({"type": "dict", "default": {}}, {"a": 1}, {"a": 1}),
        ({"type": "int32", "default": 0}, "文字", "文字"),  # 未知类型名原样保留
    ],
)
def test_coercion_by_declared_type(decl: dict, given: object, expected: object) -> None:
    """界面/CLI 传来的都是字符串或弱类型，必须按声明转成引擎能算的类型。"""
    variables = build_initial_variables(graph_with({"v": decl}), {"v": given})
    assert variables["v"] == expected


@pytest.mark.parametrize(
    ("decl", "given", "reason"),
    [
        ({"type": "int", "default": 0}, 3.5, "有小数部分"),
        ({"type": "int", "default": 0}, "abc", "int"),
        ({"type": "int", "default": 0}, None, "不能转 int"),
        ({"type": "float", "default": 0.0}, "abc", "float"),
        ({"type": "bool", "default": False}, "也许", "无法识别"),
        ({"type": "bool", "default": False}, [], "不能转 bool"),
        ({"type": "list", "default": []}, "abc", "不会自动拆"),
        ({"type": "dict", "default": {}}, 5, "dict"),
    ],
)
def test_coercion_failure_raises_with_variable_name(
    decl: dict, given: object, reason: str
) -> None:
    """不静默补 None：消息里必须带变量名，否则界面上无从排查。"""
    with pytest.raises(InputError) as excinfo:
        build_initial_variables(graph_with({"v": decl}), {"v": given})

    assert "'v'" in str(excinfo.value)
    assert reason in str(excinfo.value)


def test_declaration_type_must_be_string() -> None:
    with pytest.raises(InputError, match="type 必须是字符串"):
        build_initial_variables(graph_with({"v": {"type": 1, "default": 0}}))


def test_error_message_mentions_source() -> None:
    """区分"外部输入错"还是"声明默认值写错"——两者的修法完全不同。"""
    with pytest.raises(InputError, match="声明默认值"):
        build_initial_variables(graph_with({"v": {"type": "int", "default": "abc"}}))
    with pytest.raises(InputError, match="外部输入"):
        build_initial_variables(graph_with({"v": {"type": "int"}}), {"v": "abc"})


# ==================== StateContext ====================


def test_inputs_share_coerced_values() -> None:
    """`ctx.inputs` 不能存原始值：存 '3' 会让后续比较立刻失败。"""
    ctx = StateContext(graph_with({"n": {"type": "int", "default": 0}}), {"n": "3"})
    assert ctx.variables["n"] == 3
    assert ctx.inputs["n"] == 3


def test_assign_and_evaluate_delegate() -> None:
    ctx = StateContext(graph_with({"n": {"type": "int", "default": 2}}))
    assert ctx.assign("total = n * 3") == {"total": 6}
    assert ctx.evaluate("total + 1") == 7


def test_assign_and_evaluate_raise_typed_errors() -> None:
    ctx = StateContext(graph_with({}))
    with pytest.raises(AssignmentError):
        ctx.assign("a = b = 1")
    with pytest.raises(ExpressionError):
        ctx.evaluate("ghost + 1")


def test_declared_names_skips_internal_keys() -> None:
    ctx = StateContext(graph_with({"n": {"type": "int", "default": 1}}))
    ctx.variables[f"{INTERNAL_PREFIX}for_loop"] = {"items": []}
    assert ctx.declared_names() == ["n"]


# ==================== 快照 ====================


def test_snapshot_is_a_deep_copy() -> None:
    """两次快照必须互不影响——否则事件回放会全部指向最终值。"""
    ctx = StateContext(graph_with({"items": {"type": "list", "default": [1]}}))
    first = ctx.snapshot()

    ctx.variables["items"].append(2)
    second = ctx.snapshot()

    assert first["items"] == [1]
    assert second["items"] == [1, 2]
    assert first is not second


def test_snapshot_filters_internal_keys() -> None:
    ctx = StateContext(graph_with({"n": {"type": "int", "default": 1}}))
    ctx.variables[f"{INTERNAL_PREFIX}for_x"] = {"items": [1, 2], "index": 0}
    assert ctx.snapshot() == {"n": 1}


def test_snapshot_degrades_uncopyable_values_to_repr() -> None:
    """深拷贝失败也要出事件流：显示不精确好过整个执行崩掉。"""

    class Weird:
        def __deepcopy__(self, memo: dict) -> None:
            raise RuntimeError("不可拷贝")

        def __repr__(self) -> str:
            return "<weird>"

    ctx = StateContext(graph_with({"n": {"type": "int", "default": 1}}))
    ctx.variables["w"] = Weird()
    assert ctx.snapshot()["w"] == "<weird>"


# ==================== 子流程与深度 ====================


def test_subflows_and_depth_are_carried() -> None:
    sub = graph_with({"n": {"type": "int", "default": 1}})
    ctx = StateContext(graph_with({}), subflows={"sub": sub}, depth=2)
    assert ctx.subflows["sub"] is sub
    assert ctx.depth == 2
    assert list(ctx.outputs) == []
