
from __future__ import annotations

from collections.abc import Callable
from typing import Any

from engines.types import ExecutionResult, StepEvent
from ir.flow_ir import Domain, FlowGraph


def run_graph(
    graph: FlowGraph,
    inputs: dict[str, Any] | None = None,
    *,
    subflows: dict[str, FlowGraph] | None = None,
    depth: int = 0,
    max_steps: int | None = None,
    max_events: int | None = None,
    max_workers: int = 4,
    on_event: Callable[[StepEvent], None] | None = None,
) -> ExecutionResult:
    """执行任意 domain 的图。结构性错误抛 `EngineError`，运行期错误进结果。

    ``max_steps`` / ``max_events`` 不传就用 config 里的默认值
    （10 万步 / 2 万条事件）。两者含义不同，别混：
    前者是"最多走多少步"，超了直接报错；后者是"最多记多少条回放事件"，
    超了**执行继续、只停止记录**。

    ``on_event`` 只对流程图生效（逐步推送）。工作流是 DAG 按批推进、一批里可能
    并行好几个节点，"第几步"这个语义本身不成立，所以不接 —— 与其给一个会跳号的
    假进度，不如让界面只显示"运行中 + 已用时"。
    """
    if graph.domain is Domain.WORKFLOW:
        from engines.workflow_scheduler import execute_workflow

        return execute_workflow(
            graph,
            inputs,
            max_steps=max_steps,
            max_workers=max_workers,
            subflows=subflows,
            depth=depth,
        )

    from engines.execution_engine import ProgramInterpreter

    # 流程图不支持 SUBFLOW / TOOL_CALL（结构校验 S007 已禁止），因此不消费 subflows
    return ProgramInterpreter(graph, max_steps=max_steps, max_events=max_events).run(
        inputs, on_event=on_event
    )


__all__ = ["run_graph"]
