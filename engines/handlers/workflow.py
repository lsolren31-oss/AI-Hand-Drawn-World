"""工作流专属节点的 handler（A6 实现）。

与流程图不同，这些节点多数是"外部动作"或"编排语义"，实现时守三条纪律：

1. **受控**：HTTP 只能走 `engines/tool_adapters/http`，受 `config.http_allowed_hosts` 白名单约束；
2. **可中断**：`WAIT` / `HUMAN` 不能死等（阻塞整个进程），等待要有上限；
3. **不越界**：`PARALLEL` / `JOIN` / `TRY` 的**并发与等待语义属于调度器**，
   handler 只声明"我有哪些分支 / 我在等谁 / 我的补偿入口在哪"，
   真正的批次调度、汇合判定、异常跳转在 `engines/workflow_scheduler.py`。

## 为什么 handler 需要 `ctx.graph`

`PARALLEL` 要报出分支目标、`JOIN` 要报出前驱、`TRY` 要报出 error 边目标，这些都来自图结构。
`ExecutionContext` 协议没有 `graph` 成员（handler 不该依赖整张图），
但引擎传入的 `StateContext` 一定有；这里用 `getattr` 取，缺失时降级为"不知道"而不是崩掉。
"""

from __future__ import annotations

from typing import Any

from engines.errors import NodeExecutionError, PendingApproval
from engines.subflow import run_subflow
from engines.tool_adapters import get_adapter, load_builtin_adapters
from engines.tool_adapters.builtin import delay_adapter
from ir.flow_ir import Edge, EdgeType, Node, NodeKind
from ir.registry import ExecutionContext, Handler


def _out_edges(ctx: ExecutionContext, node_id: str) -> list[Edge]:
    """取节点出边（上下文没有 graph 时返回空列表）。"""
    graph = getattr(ctx, "graph", None)
    return list(graph.out_edges(node_id)) if graph is not None else []


def _in_edges(ctx: ExecutionContext, node_id: str) -> list[Edge]:
    """取节点入边。"""
    graph = getattr(ctx, "graph", None)
    return list(graph.in_edges(node_id)) if graph is not None else []


# ==================== 子流程 ====================


def handle_subflow(node: Node, ctx: ExecutionContext) -> Any:
    """子流程：按 ``params["ref"]`` 从 ``ctx.subflows`` 取图并递归执行，返回其 outputs。

    实现在 `engines/subflow.py`（`TOOL_CALL{"tool": "subflow"}` 复用同一份）。
    """
    return run_subflow(node, ctx)


# ==================== 并行 / 汇合 ====================


def handle_parallel(node: Node, ctx: ExecutionContext) -> Any:
    """并行分支起点：**只报出分支目标，不在这里并发**。

    调度器看到同一节点有多条出边，会在同一批次里把后继一起跑起来；
    这里返回的分支清单进事件，界面能显示"分成了哪几路"。
    """
    branches = [edge.to for edge in _out_edges(ctx, node.id)]
    if len(branches) < 2:
        raise NodeExecutionError(
            f"节点 {node.id}(PARALLEL) 只有 {len(branches)} 条出边，并行至少需要 2 条；"
            "单路直接连过去即可"
        )
    return {"branches": branches}


def handle_join(node: Node, ctx: ExecutionContext) -> Any:
    """汇合：**等待由调度器判定**（所有前驱完成或跳过才轮到本节点）。

    handler 只把"我等的是谁"写进事件，方便界面显示汇合点来自哪几路。
    """
    predecessors = [edge.from_ for edge in _in_edges(ctx, node.id)]
    if not predecessors:
        raise NodeExecutionError(f"节点 {node.id}(JOIN) 没有入边，无法汇合")
    return {"joined": predecessors}


# ==================== 工具 / 等待 / 审批 ====================


def handle_tool_call(node: Node, ctx: ExecutionContext) -> Any:
    """工具调用：按 ``params["tool"]`` 查 `engines/tool_adapters` 并执行。

    ``tool`` 缺省但给了 ``url`` 时按 http 处理（手写 JSON 少写一个字段也能跑）。
    适配器失败抛 `AdapterError`（EngineError 子类），由调度器决定重试 / 补偿 / 中止。
    """
    tool = node.params.get("tool")
    if not isinstance(tool, str) or not tool.strip():
        if node.params.get("url") or node.params.get("endpoint"):
            tool = "http"
        else:
            raise NodeExecutionError(
                f"节点 {node.id}(TOOL_CALL) 缺少参数 tool|url；当前 params 为 "
                f"{sorted(node.params) or '<空>'}"
            )

    load_builtin_adapters()  # 幂等；保证单独调用 handler 时也能取到内置适配器
    adapter = get_adapter(tool)
    return adapter(node, ctx)


def handle_wait(node: Node, ctx: ExecutionContext) -> Any:
    """定时 / 延时：按 ``seconds``（或 ``ms``）等待，返回**实际**等待秒数。

    上限 `MAX_DELAY_SECONDS`（10s）：等太久界面会像卡死，宁可少等。
    """
    return delay_adapter(node, ctx)


def handle_human(node: Node, ctx: ExecutionContext) -> Any:
    """人工审批（A6 降级版）：**不做进程内挂起**，而是"要么已批，要么报未完成"。

    取值顺序：
    1. ``ctx.inputs["approve_<节点id>"]`` —— 界面审批后带进来的结果（推荐）；
    2. ``params["auto_approve"]`` —— 演示模式，默认 True 自动通过，事件里会标注 auto；
    3. 结果为否 → 抛 `PendingApproval`，调度器把本次执行判为未完成并提示重跑。

    真正的"挂起 → 唤醒"需要持久化执行状态 + 外部恢复接口，属于 A6 之后的事，
    这里刻意不假装支持。
    """
    prompt = str(node.params.get("prompt") or node.params.get("message") or "")
    approve_key = f"approve_{node.id}"

    if approve_key in ctx.inputs:
        approved = bool(ctx.inputs[approve_key])
        mode = "input"
    else:
        approved = bool(node.params.get("auto_approve", True))
        mode = "auto"

    if not approved:
        raise PendingApproval(node.id, prompt)
    return {"approved": True, "mode": mode, "prompt": prompt}


# ==================== 异常边界 ====================


def handle_try(node: Node, ctx: ExecutionContext) -> Any:
    """异常捕获：**边界由调度器维护**，这里只报出 error 边指向哪。

    调度器执行前会为每个 TRY 预计算"保护范围"（正常出边可达的节点集合）；
    范围内任一节点失败 → 范围内剩余节点置 SKIPPED，error 边目标开始执行。
    """
    error_targets = [edge.to for edge in _out_edges(ctx, node.id) if edge.type is EdgeType.ERROR]
    if not error_targets:
        raise NodeExecutionError(
            f"节点 {node.id}(TRY) 缺少 type='error' 的出边；"
            "请把补偿分支的边设为 error 类型（与正常出边并存）"
        )
    return {"error_handler": error_targets[0]}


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
