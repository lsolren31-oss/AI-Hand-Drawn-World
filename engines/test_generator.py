"""边界值测试用例生成 + 执行验证（B7）。

对外契约（冻结）::

    generate_cases(graph: FlowGraph) -> list[TestCase]
    run_and_verify(graph: FlowGraph, executor) -> TestReport

- 用例从 INPUT 节点与 CONDITION/WHILE/FOR 表达式推导边界值（0、负数、边界 ±1、典型值）。
- expected 由 B5 代码生成路径独立计算（与 A 的解释器互为参照实现）。
- ``executor`` 只按 ``executor.run(graph, inputs) -> ExecutionResult`` 调用，不依赖内部结构。
  真实引擎用 ``DispatchExecutor``（包装 A 的公共入口 dispatch.run_graph）；
  ``CodeExecutor`` 基于 B5 生成代码，作为期望值的参照实现路径。
"""

from __future__ import annotations

import contextlib
import io
import itertools
import re
from typing import Any

from engines.code_generator import generate
from engines.errors import GenerationError
from engines.types import ExecutionResult, TestCase, TestReport
from ir import Domain, FlowGraph, NodeKind

_INT_BASE = [0, 1, -1, 2, 5, 100]
_FLOAT_BASE = [0.0, 1.0, -1.0, 0.5, 100.0]
_STR_BASE = ["", "a", "abc", "中文测试"]
_LIST_BASE: list[list] = [[], [1], [5, 2, 9, 1], [3, 3]]
_MAX_VALUES_PER_VAR = 10


class TestGenError(GenerationError):
    """测试生成失败（域不支持、参照实现编译/执行失败）。

    继承 ``GenerationError`` 而不是裸 ``Exception``：界面层只需要 catch 一个基类
    就能把"生成阶段做不了"和"执行阶段跑挂了"分开处理。老代码里 ``except TestGenError``
    的行为不变（子类关系只增不减）。
    """


def _input_vars(graph: FlowGraph) -> list[str]:
    variables: list[str] = []
    for node in graph.nodes:
        if node.kind == NodeKind.INPUT:
            var = str(node.params.get("var") or node.params.get("name"))
            if var not in variables:
                variables.append(var)
    return variables


def _expr_constants(graph: FlowGraph) -> list[int]:
    """从分支/循环表达式里提取整数字面量，用于推导边界 ±1。"""
    constants: list[int] = []
    for node in graph.nodes:
        if node.kind in (NodeKind.CONDITION, NodeKind.WHILE, NodeKind.FOR):
            text = " ".join(str(v) for v in node.params.values())
            for token in re.findall(r"\d+", text):
                value = int(token)
                if value not in constants:
                    constants.append(value)
    return constants


def _values_for(graph: FlowGraph, var: str) -> list[Any]:
    decl = graph.variables.get(var) or {}
    vtype = str(decl.get("type", "int"))
    if vtype == "float":
        values: list[Any] = list(_FLOAT_BASE)
    elif vtype == "str":
        values = list(_STR_BASE)
    elif vtype == "bool":
        values = [True, False]
    elif vtype == "list":
        values = [list(v) for v in _LIST_BASE]
    elif vtype == "dict":
        values = [{}, {"key": 1}]
    else:
        values = list(_INT_BASE)
        for const in _expr_constants(graph):
            for candidate in (const - 1, const, const + 1):
                if candidate not in values:
                    values.append(candidate)
    return values[:_MAX_VALUES_PER_VAR]


def _reference_solve(graph: FlowGraph):
    """用 B5 生成的代码作为期望值的参照实现。"""
    namespace: dict[str, Any] = {}
    try:
        exec(compile(generate(graph), f"<testgen:{graph.name}>", "exec"), namespace)
    except Exception as exc:
        raise TestGenError(f"参照实现（生成代码）编译失败：{exc}") from exc
    return namespace["solve"]


def _purpose(var: str, value: Any) -> str:
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        if value == 0:
            tag = "零边界"
        elif value < 0:
            tag = "负数边界"
        elif value in (1, -1):
            tag = "最小正值/边界±1"
        else:
            tag = "典型值/表达式边界"
    elif isinstance(value, str):
        tag = "空串" if value == "" else "典型字符串"
    elif isinstance(value, list):
        tag = "空列表" if not value else "典型列表"
    else:
        tag = "典型值"
    return f"边界值测试 {var}={value!r}（{tag}）"


def generate_cases(graph: FlowGraph) -> list[TestCase]:
    """从 INPUT 与分支表达式推导边界值用例；expected 由参照实现计算。"""
    if graph.domain != Domain.FLOWCHART:
        raise TestGenError("测试生成目前仅支持 flowchart 域（workflow 由调度器集成测试覆盖）")
    solve = _reference_solve(graph)
    input_vars = _input_vars(graph)

    def expected_of(inputs: dict[str, Any]) -> Any:
        """用参照实现计算期望输出。"""
        buf = io.StringIO()
        try:
            with contextlib.redirect_stdout(buf):
                return solve(**inputs)
        except Exception as exc:
            raise TestGenError(f"参照实现执行失败 inputs={inputs}：{exc}") from exc

    if not input_vars:
        return [TestCase(inputs={}, expected=expected_of({}), purpose="无输入图：默认变量执行")]

    value_lists = [_values_for(graph, var) for var in input_vars]
    combos: list[dict[str, Any]]
    if len(input_vars) == 1:
        combos = [{input_vars[0]: v} for v in value_lists[0]]
    elif len(input_vars) == 2:
        trimmed = [values[:4] for values in value_lists]
        combos = [
            dict(zip(input_vars, pair, strict=True))
            for pair in itertools.product(*trimmed)
        ]
    else:
        defaults = {
            var: (graph.variables.get(var) or {}).get("default") for var in input_vars
        }
        combos = []
        for var, values in zip(input_vars, value_lists, strict=True):
            for value in values[:4]:
                combos.append({**defaults, var: value})

    cases: list[TestCase] = []
    seen: set[str] = set()
    for inputs in combos:
        key = repr(sorted(inputs.items()))
        if key in seen:
            continue
        seen.add(key)
        purpose = "；".join(_purpose(var, value) for var, value in inputs.items())
        cases.append(TestCase(inputs=inputs, expected=expected_of(inputs), purpose=purpose))
    return cases


def _actual_of(result: ExecutionResult) -> Any:
    """取执行结果中最后一个输出值（与生成代码返回最后一个 OUTPUT 的语义对齐）。"""
    if result.outputs:
        return list(result.outputs.values())[-1]
    return None


def run_and_verify(graph: FlowGraph, executor: Any) -> TestReport:
    """逐用例调用 executor.run 并与期望值比对，输出 TestReport。"""
    cases = generate_cases(graph)
    details: list[dict[str, Any]] = []
    passed = 0
    for case in cases:
        try:
            result = executor.run(graph, case.inputs)
            actual = _actual_of(result)
            ok = bool(result.success) and actual == case.expected
            error = result.error
        except Exception as exc:
            actual, ok, error = None, False, f"{type(exc).__name__}: {exc}"
        if ok:
            passed += 1
        details.append(
            {
                "case": case.inputs,
                "expected": case.expected,
                "actual": actual,
                "ok": ok,
                "purpose": case.purpose,
                "error": error,
            }
        )
    return TestReport(
        total=len(cases), passed=passed, failed=len(cases) - passed, details=details
    )


class CodeExecutor:
    """兜底执行器（A4 解释器就绪前使用）：执行 B5 生成的代码，接口与 Executor.run 对齐。"""

    def run(self, graph: FlowGraph, inputs: dict[str, Any], max_steps: int = 1000) -> ExecutionResult:
        """运行生成代码的 solve()，返回 ExecutionResult（无逐步事件流）。"""
        namespace: dict[str, Any] = {}
        try:
            exec(compile(generate(graph), f"<code-executor:{graph.name}>", "exec"), namespace)
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                value = namespace["solve"](**(inputs or {}))
            return ExecutionResult(
                success=True,
                outputs={"result": value},
                final_variables=dict(inputs or {}),
                steps=1,
            )
        except Exception as exc:
            return ExecutionResult(success=False, error=f"{type(exc).__name__}: {exc}")


class DispatchExecutor:
    """A4/A6 真实引擎适配器：包装公共入口 engines.dispatch.run_graph。

    与 CodeExecutor 互为参照实现：generate_cases 的期望值走 B5 生成代码，
    run_and_verify 用本执行器走 A 的解释器/调度器，两条独立路径交叉验证。
    """

    def run(self, graph: FlowGraph, inputs: dict[str, Any], max_steps: int = 1000) -> ExecutionResult:
        """按 domain 分派到 flowchart 解释器或 workflow 调度器执行。"""
        from engines.dispatch import run_graph  # 延迟导入：import 期无副作用

        return run_graph(graph, inputs, max_steps=max_steps)


__all__ = ["generate_cases", "run_and_verify", "CodeExecutor", "DispatchExecutor", "TestGenError"]