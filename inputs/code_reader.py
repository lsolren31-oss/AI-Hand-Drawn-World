
from __future__ import annotations

from typing import Any

from inputs import code_brace, code_dialects, code_python
from inputs.code_build import Builder, CodeReadError
from inputs.code_stmt import Param
from ir import Domain, FlowGraph

__all__ = ["CodeReadError", "to_graph"]

_PYTHON_ALIASES = frozenset({"python", "py", "python3", "py3"})


def to_graph(
    source: str,
    domain: Domain = Domain.FLOWCHART,
    language: str | None = None,
) -> FlowGraph:
    """源码 → ``FlowGraph``（结构已校验、位置已排版）。

    - ``language``：``None`` / ``"auto"`` 时自动判断；也可以写 ``python``、
      ``c``、``cpp``、``java``、``go``、``cangjie``（别名见
      ``inputs/code_dialects._ALIASES``）。
    - 只在 ``flowchart`` 域工作：工作流是任务编排（并行 / 人工审批 / 重试），
      普通代码里推不出这些语义，硬转会造出一张只有顺序边的假工作流。
    """
    if domain is not Domain.FLOWCHART:
        raise CodeReadError(
            "代码转流程图只支持「流程图」输出类型。"
            "工作流是任务编排（并行、人工审批、重试），普通代码里没有这些语义。"
        )
    if not (source or "").strip():
        raise CodeReadError("没有可转换的代码：先把源码粘进来。")

    stmts, params, name = _parse(source, language)
    return Builder(name).build(stmts, params)


def _parse(source: str, language: str | None) -> tuple[list[Any], list[Param], str]:
    """按语言分派到对应的读取器。"""
    chosen = (language or "auto").strip().lower()
    if chosen in {"auto", "自动", ""}:
        if code_dialects.looks_like_python(source):
            return code_python.parse(source)
        dialect = code_dialects.detect(source)
        if dialect is not None:
            return code_brace.parse(source, dialect)
        try:
            return code_python.parse(source)
        except CodeReadError:
            raise code_dialects.resolve(None, source) from None

    if chosen in _PYTHON_ALIASES:
        return code_python.parse(source)
    return code_brace.parse(source, code_dialects.resolve(chosen, source))
