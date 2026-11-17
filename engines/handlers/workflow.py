"""工作流专属节点的 handler（骨架，A6 调度器阶段填充）。

与流程图不同，这些节点多数是"外部动作"，实现时要遵守两条纪律：

1. **受控**：HTTP 只能走 `engines/tool_adapters/http`，且受 `config.http_allowed_hosts` 白名单约束；
2. **可中断**：`WAIT` / `HUMAN` 要能被调度器挂起，不能在 handler 里死等（阻塞整个进程）。
"""

from __future__ import annotations

from typing import Any

from ir.flow_ir import Node, NodeKind
from ir.registry import ExecutionContext, Handler


def handle_subflow(node: Node, ctx: ExecutionContext) -> Any:
    """子流程：按 ``params["ref"]`` 加载并执行另一个 FlowGraph，返回其 outputs。"""
    raise NotImplementedError("A6 待实现：SUBFLOW handler（递归执行子图，注意深度与循环引用）")


def handle_parallel(node: Node, ctx: ExecutionContext) -> Any:
    """并行分支起点：handler 只标记"从这里开始并行"，真正并发由调度器按批次执行。"""
    raise NotImplementedError("A6 待实现：PARALLEL handler（仅返回分支清单，不在此并发）")


def handle_join(node: Node, ctx: ExecutionContext) -> Any:
    """汇合：等待同一 `join_key` 的全部前驱完成后继续，返回汇合后的上下文。"""
    raise NotImplementedError("A6 待实现：JOIN handler（由调度器判定前驱是否全部完成）")


def handle_tool_call(node: Node, ctx: ExecutionContext) -> Any:
    """工具调用：按 ``params["tool"]`` 查 ``engines/tool_adapters`` 并执行。

    必须校验白名单（`settings.http_allowed_hosts`），超时走 `settings.http_timeout`，
    失败按 `node.retry` 重试。
    """
    raise NotImplementedError("A6/A7 待实现：TOOL_CALL handler（查适配器 + 白名单 + 重试）")


def handle_human(node: Node, ctx: ExecutionContext) -> Any:
    """人工审批：把 ``params["prompt"]`` 抛给界面并挂起，等待外部恢复。"""
    raise NotImplementedError("A6 待实现：HUMAN handler（挂起语义需调度器配合，不能阻塞）")


def handle_wait(node: Node, ctx: ExecutionContext) -> Any:
    """定时 / 延时：按 ``params["seconds"]``（或 ``ms``）等待。

    注意：不要在 handler 里 `time.sleep` 大数值——MVP 阶段可用短睡眠，
    但要把等待时长登记到事件里，否则界面会像卡死。
    """
    raise NotImplementedError("A6 待实现：WAIT handler（等待并记录事件，勿长时间阻塞）")


def handle_try(node: Node, ctx: ExecutionContext) -> Any:
    """异常捕获：捕获后继节点的失败，走 `error` 类型的边做补偿。"""
    raise NotImplementedError("A6 待实现：TRY handler（异常边界由调度器维护）")


#: kind → handler
HANDLERS: dict[NodeKind, Handler] = {
    NodeKind.SUBFLOW: handle_subflow,
    NodeKind.PARALLEL: handle_parallel,
    NodeKind.JOIN: handle_join,
    NodeKind.TOOL_CALL: handle_tool_call,
    NodeKind.HUMAN: handle_human,
    NodeKind.WAIT: handle_wait,
    NodeKind.TRY: handle_try,
}
