"""flowchart 解释器（A4）—— 沿图逐步执行，产出可回放的事件流。

## 三层分工（别越界）

| 层 | 负责 | 文件 |
|---|---|---|
| handler | 单节点语义：赋值、求值、调工具 | `engines/handlers/*` |
| **解释器（本文件）** | 下一步去哪、分支选边、`max_steps`、事件流 | 这里 |
| 调度器（A6） | 并行批次、拓扑序、汇合、重试 | `engines/workflow_scheduler.py` |

## 事件流契约

每访问一个节点产生**一条** `StepEvent`（`step` 从 1 连续递增），字段含义见
`engines/types.py`。C 的可视化页只消费这个列表：按 `step` 回放、高亮 `node_id`、
用 `variables` 刷新变量表。因此：

- `variables` 必须是**每一次的深拷贝快照**（`StateContext.snapshot()` 已保证），
  否则回放时每条事件都显示最终值；
- `next_node` 指向下一步（END / 无出边时为 None），供界面画"走到哪了"；
- `status` 为 `failed` 时 `message` 里一定带节点 id 与原因。

## 错误策略

- **结构性错误直接抛**：没有 START、节点没注册 handler、workflow 域还没支持 ——
  这些是调用方用错了，静默返回 `success=False` 会掩盖 bug。
- **运行期错误进结果**：表达式写错、少传输入、分支选不到边 —— 属于用户数据问题，
  返回 `ExecutionResult(success=False, error=..., events=[...])`，
  事件流保留到出错那一步，界面才能高亮出错节点。

## 用法

```python
from ir.flow_ir import load_graph
from engines.execution_engine import execute_graph

result = execute_graph(load_graph("tests/fixtures/ir/sum_to_n.flow.json"), {"n": 5})
print(result.outputs, result.steps, len(result.events))
```
"""

from __future__ import annotations

import time
from collections import deque
from collections.abc import Callable
from typing import Any, Literal

from engines.context import INTERNAL_PREFIX, StateContext
from engines.errors import EngineError, NodeExecutionError, StepLimitExceeded
from engines.types import ExecutionResult, StepEvent
from ir.flow_ir import Domain, FlowGraph, Node, NodeKind
from ir.registry import DEFAULT_REGISTRY, NodeRegistry

#: 需要按 True/False 选边的节点类型（与 ir.validation 的规则一致）
_BRANCH_KINDS = frozenset({NodeKind.CONDITION, NodeKind.WHILE, NodeKind.FOR})

#: 触发 max_steps 时在报错里回显的最近节点数
_TRACE_LIMIT = 20

#: 进度回调的最小间隔（秒）。见 ``ProgramInterpreter.run`` 的说明：
#: 每步跨线程推一次，在长循环里比执行本身还贵；50ms 是人眼看不出差别的下限。
_PROGRESS_INTERVAL = 0.05

_FOR_KEY_PREFIX = f"{INTERNAL_PREFIX}for_"


class ProgramInterpreter:
    """流程图解释器：一次实例跑一次执行（无状态复用，方便并发与测试）。"""

    def __init__(
        self,
        graph: FlowGraph,
        *,
        registry: NodeRegistry | None = None,
        max_steps: int | None = None,
        max_events: int | None = None,
    ) -> None:
        self.graph = graph
        self.registry = registry if registry is not None else DEFAULT_REGISTRY
        #: None → 用 config.exec_max_steps（默认 10 万步，见 config 里的说明）
        self.max_steps = max_steps
        #: None → 用 config.exec_max_events（默认 2 万条）。超限只停止记录，执行继续。
        self.max_events = max_events

    # ---------- 主流程 ----------
    def run(
        self,
        inputs: dict[str, Any] | None = None,
        *,
        on_event: Callable[[StepEvent], None] | None = None,
    ) -> ExecutionResult:
        """执行整张图。结构性错误抛异常，运行期错误进 ``ExecutionResult``。

        ``on_event`` 是**逐步进度回调**，给"执行放到后台线程、界面从另一个线程
        读进度"这种用法准备（见 ``interface/runner.py``）。不传就是原来的行为。

        实现上两点必须守住：

        1. **按时间节流**（50ms），不是每步都推。长循环 15 万步时，每步跨线程
           一次比执行本身还贵；而人眼在 50ms 内看不出差别。
        2. **失败步不节流**：``status != "success"`` 的事件立刻推出去。用户最需要
           第一时间看到的就是"卡在哪一步"，让他多等一个节流窗口就是白等。

        回调里抛出的异常会原样冒泡 —— 取消执行就是靠这个（回调 raise，引擎收尾，
        调用方把状态记成"已取消"），不要在这里 try/except 吞掉。
        """
        self._prepare()

        from config import get_settings  # 延迟到执行期，避免 import 时读 .env

        max_steps = self.max_steps if self.max_steps is not None else get_settings().exec_max_steps
        max_steps = max(1, int(max_steps))
        max_events = (
            self.max_events if self.max_events is not None else get_settings().exec_max_events
        )
        max_events = max(1, int(max_events))

        ctx = StateContext(self.graph, inputs)
        events: list[StepEvent] = []
        trace: deque[str] = deque(maxlen=_TRACE_LIMIT)
        truncated = False
        #: 上一次推进度回调的时间戳（monotonic 秒），用于 ``emit`` 里的节流。
        last_push = 0.0

        def emit(event: StepEvent) -> None:
            """记录一步。超过 ``max_events`` 后只计数不记录 —— 执行照常跑完。

            为什么必须截断：每步都带一份变量快照，长循环跑到 15 万步时
            光事件就吃掉 69 MB，而且存活容器一多，GC 分代回收把总耗时从
            1.8s 拖到 12.7s（实测），页面会像卡死。
            """
            nonlocal truncated, last_push
            if len(events) < max_events:
                events.append(event)
            elif not truncated:
                truncated = True
            if on_event is None:
                return
            now = time.monotonic()
            if event.status != "success" or now - last_push >= _PROGRESS_INTERVAL:
                last_push = now
                on_event(event)

        current: Node | None = self.graph.start_node
        steps = 0

        while current is not None:
            if steps >= max_steps:
                raise StepLimitExceeded(
                    f"执行到 {max_steps} 步仍未结束：可能是死循环，也可能是循环次数超过配额。"
                    f"若这是正常程序，调大 EXEC_MAX_STEPS 后重试（当前 {max_steps}）。"
                    f"最近访问路径：{' → '.join(trace) or '<空>'}"
                )
            steps += 1
            trace.append(current.id)

            handler = self.registry.get(current.kind)
            try:
                produced = handler(current, ctx)

                # OUTPUT 产出收集（键优先取 params["var"]，否则用节点 id）
                if current.kind is NodeKind.OUTPUT:
                    ctx.outputs[current.params.get("var") or current.id] = produced
                elif current.kind is NodeKind.END:
                    produced = self._collect_end_output(current, ctx, produced)

                next_id = self._route(current, produced)
            except NotImplementedError as exc:
                # workflow 节点（A6/A7）尚未实现，说清楚该等谁
                message = (
                    f"节点 {current.id}({current.kind.value}) 的 handler 尚未实现：{exc}；"
                    "工作流节点由 A6 调度器支持"
                )
                emit(self._event(steps, current, ctx, produced=None, status="failed", message=message))
                return self._failure(message, ctx, events, steps, truncated=truncated)
            except EngineError as exc:
                # 表达式错 / 缺输入 / 分支选不到边：带完整事件流返回，不抛
                emit(
                    self._event(
                        steps, current, ctx, produced=None, status="failed", message=str(exc)
                    )
                )
                return self._failure(str(exc), ctx, events, steps, truncated=truncated)

            emit(self._event(steps, current, ctx, produced=produced, next_id=next_id))
            current = None if next_id is None else self._node(next_id)

        if on_event is not None and events:
            # 收尾必推一次：整张图跑得比 50ms 节流窗口还快时，上面只在第一步推了
            # 一次，界面会停在"第 1 步"然后直接跳成已完成 —— 看起来像进度条坏了。
            # 重复推同一步对观察者无害（步数按 event.step 记，不是自增计数）。
            on_event(events[-1])

        return ExecutionResult(
            success=True,
            outputs=dict(ctx.outputs),
            final_variables=ctx.snapshot(),
            events=events,
            error=None,
            steps=steps,
            events_truncated=truncated,
        )

    # ---------- 前置检查 ----------
    def _prepare(self) -> None:
        """执行前确认图能跑：domain 支持、handler 齐全。"""
        if self.graph.domain is Domain.WORKFLOW:
            raise NodeExecutionError(
                "workflow 图由 A6 调度器执行（并行 / 汇合 / 重试语义），"
                "本解释器只负责 flowchart；当前 domain=workflow"
            )

        from engines.handlers import load_default_handlers  # 延迟 import：避免拉起重依赖

        load_default_handlers(self.registry)
        self.registry.assert_all_registered(self.graph)  # 一次报出所有缺口
        if self.graph.start_node is None:  # 结构校验已保证，双保险
            raise NodeExecutionError(f"图 {self.graph.name!r} 没有 START 节点")

    # ---------- 路由 ----------
    def _route(self, node: Node, produced: Any) -> str | None:
        """按节点类型决定下一步。**这是解释器的核心职责，handler 不参与。**"""
        if node.kind is NodeKind.END:
            return None

        out_edges = self.graph.out_edges(node.id)

        if node.kind in _BRANCH_KINDS:
            want = "True" if bool(produced) else "False"
            for edge in out_edges:
                if edge.label == want:
                    return edge.to
            existing = "、".join(f"{e.to}({e.label})" for e in out_edges) or "<无出边>"
            raise NodeExecutionError(
                f"分支节点 {node.id}({node.kind.value}) 找不到 label={want} 的出边；"
                f"现有出边：{existing}"
            )

        if not out_edges:
            raise NodeExecutionError(
                f"节点 {node.id}({node.kind.value}) 没有出边，流程无法继续；"
                "若它是终点请改成 END 节点"
            )
        if len(out_edges) > 1:
            targets = "、".join(e.to for e in out_edges)
            raise NodeExecutionError(
                f"节点 {node.id}({node.kind.value}) 有 {len(out_edges)} 条出边（{targets}），"
                "A4 仅支持单出口；需要分支请用 CONDITION/WHILE/FOR"
            )
        return out_edges[0].to

    def _node(self, node_id: str) -> Node:
        node = self.graph.node_map.get(node_id)
        if node is None:  # 结构校验 S005 已拦住，属于内部一致性错误
            raise NodeExecutionError(f"边指向不存在的节点 {node_id!r}")
        return node

    # ---------- 事件 ----------
    def _event(
        self,
        step: int,
        node: Node,
        ctx: StateContext,
        *,
        produced: Any,
        next_id: str | None = None,
        status: Literal["running", "success", "failed", "skipped"] = "success",
        message: str = "",
    ) -> StepEvent:
        return StepEvent(
            step=step,
            node_id=node.id,
            kind=node.kind.value,
            action=_action_of(node),
            variables=ctx.snapshot(),  # 深拷贝 + 过滤内部键，见 StateContext.snapshot
            result=produced,
            next_node=next_id,
            status=status,
            message=message or self._describe(node, produced, ctx),
        )

    def _describe(self, node: Node, produced: Any, ctx: StateContext) -> str:
        """给用户看的一句话（界面直接显示在时间轴旁边）。"""
        kind = node.kind
        if kind is NodeKind.START:
            return "流程开始"
        if kind is NodeKind.END:
            return "流程结束"
        if kind is NodeKind.INPUT:
            var = node.params.get("var") or node.params.get("name") or "?"
            return f"读取 {var} = {produced!r}"
        if kind is NodeKind.PROCESS:
            statement = node.params.get("assign") or node.params.get("expr") or node.params.get("code")
            return f"执行 {statement}"
        if kind in (NodeKind.CONDITION, NodeKind.WHILE):
            expression = node.params.get("expr") or node.params.get("cond") or "?"
            return f"判断 {expression} → {bool(produced)}"
        if kind is NodeKind.FOR:
            return self._describe_for(node, produced, ctx)
        if kind is NodeKind.OUTPUT:
            return f"输出 {produced!r}"
        return f"{node.label or node.kind.value} 执行完成"

    def _describe_for(self, node: Node, produced: Any, ctx: StateContext) -> str:
        """FOR 的消息带轮次与当前值，界面上一眼能看出循环进行到哪。"""
        var = node.params.get("var", "?")
        state = ctx.variables.get(f"{_FOR_KEY_PREFIX}{node.id}")
        if not state or not produced:
            return f"{var} 迭代结束"
        return f"第 {state['index']} 轮：{var} = {state['items'][state['index'] - 1]!r}"

    def _collect_end_output(self, node: Node, ctx: StateContext, produced: Any) -> Any:
        """END 节点若带 ``expr``，一并计入 outputs（供"直接输出结果"的图）。"""
        expression = node.params.get("expr", node.params.get("value"))
        if not isinstance(expression, str):
            return produced
        try:
            value = ctx.evaluate(expression)
        except EngineError as exc:
            raise NodeExecutionError(f"节点 {node.id}(END) 求值失败：{exc}") from exc
        ctx.outputs[node.params.get("var") or node.id] = value
        return value

    # ---------- 失败结果 ----------
    def _failure(
        self,
        error: str,
        ctx: StateContext,
        events: list[StepEvent],
        steps: int,
        *,
        truncated: bool = False,
    ) -> ExecutionResult:
        return ExecutionResult(
            success=False,
            outputs=dict(ctx.outputs),
            final_variables=ctx.snapshot(),
            events=events,
            error=error,
            steps=steps,
            events_truncated=truncated,
        )

    def __repr__(self) -> str:  # pragma: no cover - 仅调试用
        return f"ProgramInterpreter(graph={self.graph.name!r}, nodes={len(self.graph.nodes)})"


def _action_of(node: Node) -> str:
    """事件动作：进入 / 执行 / 判断 / 结束（界面按它选图标）。"""
    if node.kind is NodeKind.END:
        return "结束"
    if node.kind in _BRANCH_KINDS:
        return "判断"
    if node.kind is NodeKind.START:
        return "进入"
    return "执行"


def execute_graph(
    graph: FlowGraph,
    inputs: dict[str, Any] | None = None,
    *,
    registry: NodeRegistry | None = None,
    max_steps: int | None = None,
    on_event: Callable[[StepEvent], None] | None = None,
) -> ExecutionResult:
    """便捷函数：``ProgramInterpreter(graph).run(inputs)`` 的等价写法。"""
    return ProgramInterpreter(graph, registry=registry, max_steps=max_steps).run(
        inputs, on_event=on_event
    )


__all__ = ["ProgramInterpreter", "execute_graph"]
