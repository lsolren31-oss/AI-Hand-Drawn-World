"""workflow DAG 调度器（A6）—— 按批并行、汇合等待、异常补偿。

## 与解释器的分工

| | flowchart（A4） | workflow（A6，本文件） |
|---|---|---|
| 控制流 | 有环（WHILE/FOR），按边逐跳 | **DAG**，按拓扑推进 |
| 推进方式 | 一次一步，沿 `next_node` 走 | **一批一步**：所有前驱就绪的节点同时执行 |
| 汇合 | 不需要 | `JOIN` = 等全部前驱"完成或跳过" |
| 并行 | 不支持（多出口直接报错） | `PARALLEL` 多出口 → 同一批次并发 |
| 异常 | `success=False` 中止 | `TRY` 的 error 边做补偿后继续 |

## 调度模型（一句话）

**反复求"哪些节点可以跑了"，把这一批一起跑掉，再重新求。**
不引入执行队列、不做线程池常驻、不做优先级——DAG 的语义足够用，
而且每批的结果都落成一条 `StepEvent`，C 的回放逻辑和流程图完全一致。

节点状态机：

```text
PENDING ──(所有前驱 DONE)──▶ READY ──▶ DONE
   │                          │
   │(有前驱 SKIPPED/FAILED)   └──▶ FAILED（TRY 补偿 或 整体中止）
   ▼
SKIPPED
```

- **条件边**：`CONDITION` 未选中的那条边会被"封锁"（blocked），
  下游因此永远等不到这个前驱，自然进入 SKIPPED——分支跳过不需要特判；
- **汇合**：`JOIN` 没有特殊逻辑，它的入边多，天然要等所有前驱；
- **异常补偿**：执行前为每个 `TRY` 预计算"保护范围"（正常出边可达的节点）。
  范围内节点失败 → 范围内剩余节点 SKIPPED、error 边目标置 READY，继续跑。

## 错误策略（与解释器一致）

- 结构性错误抛异常：domain 不是 workflow、节点没 handler、没有 START；
- 运行期错误：节点失败 → 有 TRY 就补偿，没有就中止并返回 `success=False`
  （事件流保留到失败点）；`HUMAN` 待审批同理，`error` 里带重跑提示；
- handler 内部的真 bug（非 `EngineError`）照常抛出，不吞。

## 并发与变量

同一批次内的节点在**线程池**里并行。共享的只有 `ctx.variables`：
- 并行分支写**不同**变量是安全的（推荐姿势）；
- 写**同一个**变量属于竞态，引擎不做加锁（为了不把 GIL 的复杂度带进业务），
  这种图应该在 JOIN 之后统一汇总。
"""

from __future__ import annotations

import time
from collections import deque
from collections.abc import Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from enum import Enum
from typing import Any, Literal

from engines.context import StateContext
from engines.errors import (
    EngineError,
    NodeExecutionError,
    PendingApproval,
    StepLimitExceeded,
)
from engines.types import ExecutionResult, StepEvent
from ir.flow_ir import Domain, Edge, EdgeType, FlowGraph, Node, NodeKind
from ir.registry import DEFAULT_REGISTRY, NodeRegistry


class NodeState(str, Enum):
    """调度状态（不是执行结果；执行结果看 `StepEvent.status`）。"""

    PENDING = "pending"
    READY = "ready"
    DONE = "done"
    FAILED = "failed"
    SKIPPED = "skipped"


@dataclass
class _Outcome:
    """一个节点的执行结果（batch 内由子线程产出）。"""

    node: Node
    produced: Any = None
    error: EngineError | None = None
    snapshot: dict[str, Any] | None = None


#: 重试退避的基础间隔（秒）。演示场景不需要更复杂的策略。
_BACKOFF_BASE = 0.05
_BACKOFF_CAP = 1.0

#: 跳过原因：分支没选中（可合并继续） vs 上游失败（下游一律跟着死）
_SKIP_BRANCH = "branch"
_SKIP_FAILURE = "failure"


def _extract_path(value: Any, path: str, node: Node, var: str) -> Any:
    """按 ``Node.outputs`` 声明的路径取值：空串 = 整个结果，``a.b.0`` 逐层下钻。

    路径取不到时立刻抛错并列出可用键——比让下游 ``CONDITION`` 拿到 None、
    悄悄走错分支要好得多（HTTP 示例里 ``status_code`` 与 ``status`` 的错位就是这么埋的）。
    """
    if not path:
        return value
    current = value
    for part in path.split("."):
        if isinstance(current, Mapping):
            if part not in current:
                available = "、".join(str(key) for key in list(current)[:8]) or "（空）"
                raise NodeExecutionError(
                    f"节点 {node.id} 的 outputs[{var!r}]={path!r} 取不到键 {part!r}："
                    f"当前结果可用的键有 {available}"
                )
            current = current[part]
        elif isinstance(current, Sequence) and not isinstance(current, (str, bytes)):
            if not part.lstrip("-").isdigit():
                raise NodeExecutionError(
                    f"节点 {node.id} 的 outputs[{var!r}]={path!r} 需要下标，"
                    f"但 {part!r} 不是整数"
                )
            index = int(part)
            if index < -len(current) or index >= len(current):
                raise NodeExecutionError(
                    f"节点 {node.id} 的 outputs[{var!r}]={path!r} 取不到下标 {part!r}："
                    f"列表长度为 {len(current)}"
                )
            current = current[index]
        else:
            raise NodeExecutionError(
                f"节点 {node.id} 的 outputs[{var!r}]={path!r} 无法继续下钻："
                f"类型 {type(current).__name__} 既不是对象也不是列表"
            )
    return current


class WorkflowScheduler:
    """工作流调度器：一次实例跑一次执行。"""

    def __init__(
        self,
        graph: FlowGraph,
        *,
        registry: NodeRegistry | None = None,
        max_steps: int | None = None,
        max_workers: int = 4,
        subflows: dict[str, FlowGraph] | None = None,
        depth: int = 0,
    ) -> None:
        self.graph = graph
        self.registry = registry if registry is not None else DEFAULT_REGISTRY
        self.max_steps = max_steps
        self.max_workers = max(1, int(max_workers))
        self.subflows = dict(subflows or {})
        self.depth = depth

        # 预计算的图结构索引（__init__ 里不碰图之外的东西，保持无副作用）
        self._order: dict[str, int] = {node.id: i for i, node in enumerate(graph.nodes)}
        self._in_edges: dict[str, list[tuple[int, Edge]]] = {n.id: [] for n in graph.nodes}
        self._out_edges: dict[str, list[tuple[int, Edge]]] = {n.id: [] for n in graph.nodes}
        for index, edge in enumerate(graph.edges):
            self._out_edges.setdefault(edge.from_, []).append((index, edge))
            self._in_edges.setdefault(edge.to, []).append((index, edge))

        # TRY 保护范围（run() 里 _build_try_guards 填充）
        self._guard_of: dict[str, str] = {}
        self._scope_of: dict[str, set[str]] = {}
        self._error_target_of: dict[str, str] = {}
        self._error_edge_of: dict[str, int] = {}
        # 被跳过节点的原因（branch / failure），决定下游能否合并继续
        self._skip_reason_of: dict[str, str] = {}

    # ==================== 主流程 ====================

    def run(self, inputs: dict[str, Any] | None = None) -> ExecutionResult:
        self._prepare()

        from config import get_settings

        max_steps = self.max_steps if self.max_steps is not None else get_settings().exec_max_steps
        max_steps = max(1, int(max_steps))

        ctx = StateContext(
            self.graph, inputs, subflows=self.subflows, depth=self.depth
        )
        states: dict[str, NodeState] = {node.id: NodeState.PENDING for node in self.graph.nodes}
        start = self.graph.start_node
        assert start is not None  # _prepare 已检查
        states[start.id] = NodeState.READY

        blocked: set[int] = {
            index for index, edge in enumerate(self.graph.edges) if edge.type is EdgeType.ERROR
        }  # error 边默认封锁：只有 TRY 真的失败才解锁，否则补偿分支不该执行
        events: list[StepEvent] = []
        executions = 0
        failure: str | None = None
        self._skip_reason_of = {}

        while True:
            ready = [node_id for node_id, state in states.items() if state is NodeState.READY]
            if not ready:
                # 没有可跑的节点了：把"等不到的"节点落定成 SKIPPED 再看有没有汇合点能走。
                # 顺序很重要——先落定再传播，下游汇合点才会看到"跳过"而不是"还在等"。
                if self._settle_pending(states, blocked):
                    continue
                break
            ready.sort(key=lambda node_id: self._order.get(node_id, 1 << 30))

            if executions + len(ready) > max_steps:
                raise StepLimitExceeded(
                    f"执行超过最大步数 {max_steps}（已执行 {executions} 个节点，"
                    f"本批还有 {len(ready)} 个）。请检查是否存在失控的重试或环"
                )
            executions += len(ready)

            outcomes = self._run_batch([self._node(node_id) for node_id in ready], ctx)

            post_error: str | None = None
            for outcome in outcomes:
                node = outcome.node
                states[node.id] = NodeState.FAILED if outcome.error else NodeState.DONE
                events.append(
                    self._event(node, ctx, steps=len(events) + 1, outcome=outcome)
                )
                if outcome.error is not None:
                    continue
                try:
                    self._collect_output(node, ctx, outcome.produced)
                    self._block_untaken_branch(node, outcome.produced, blocked)
                except EngineError as exc:   # 例如 END 的 expr 写错
                    post_error = f"节点 {node.id}({node.kind.value}) 产出收集失败：{exc}"
                    states[node.id] = NodeState.FAILED
                    events.append(
                        StepEvent(
                            step=len(events) + 1,
                            node_id=node.id,
                            kind=node.kind.value,
                            action="执行",
                            variables=ctx.snapshot(),
                            status="failed",
                            message=post_error,
                        )
                    )
                    break

            failed = [o for o in outcomes if o.error is not None]
            if failed or post_error is not None:
                aborted = post_error or self._handle_failure(failed, states, blocked)
                if aborted is not None:
                    failure = aborted
                    break

            self._propagate(states, blocked)

        # 收尾：把始终没被激活的节点标成 SKIPPED，并补一条"跳过"事件（界面灰掉分支）
        for node in self.graph.nodes:
            if states[node.id] is NodeState.PENDING:
                self._mark_skipped(node.id, _SKIP_BRANCH, states)
        for node in sorted(self.graph.nodes, key=lambda n: self._order[n.id]):
            if states[node.id] is NodeState.SKIPPED:
                events.append(
                    StepEvent(
                        step=len(events) + 1,
                        node_id=node.id,
                        kind=node.kind.value,
                        action="跳过",
                        variables=ctx.snapshot(),
                        result=None,
                        next_node=None,
                        status="skipped",
                        message=self._skip_message(node),
                    )
                )

        return ExecutionResult(
            success=failure is None,
            outputs=dict(ctx.outputs),
            final_variables=ctx.snapshot(),
            events=events,
            error=failure,
            steps=executions,
        )

    # ==================== 前置检查 ====================

    def _prepare(self) -> None:
        if self.graph.domain is not Domain.WORKFLOW:
            raise NodeExecutionError(
                f"本调度器只执行 workflow 图；当前 domain={self.graph.domain.value}。"
                "flowchart 请用 engines.execution_engine.ProgramInterpreter"
            )
        from engines.handlers import load_default_handlers

        load_default_handlers(self.registry)
        self.registry.assert_all_registered(self.graph)
        if self.graph.start_node is None:
            raise NodeExecutionError(f"图 {self.graph.name!r} 没有 START 节点")
        self._build_try_guards()

    def _node(self, node_id: str) -> Node:
        node = self.graph.node_map.get(node_id)
        if node is None:
            raise NodeExecutionError(f"调度器收到不存在的节点 {node_id!r}")
        return node

    # ==================== 批次执行 ====================

    def _run_batch(self, nodes: list[Node], ctx: StateContext) -> list[_Outcome]:
        """并行执行一批节点，返回与入参**同序**的结果列表。"""
        if len(nodes) == 1:
            return [self._run_node(nodes[0], ctx)]

        with ThreadPoolExecutor(max_workers=min(self.max_workers, len(nodes))) as pool:
            return list(pool.map(lambda node: self._run_node(node, ctx), nodes))

    def _run_node(self, node: Node, ctx: StateContext) -> _Outcome:
        """执行单个节点，按 ``node.retry`` 重试；异常包装成 `_Outcome`。"""
        handler = self.registry.get(node.kind)
        attempts = (node.retry.times + 1) if node.retry is not None else 1
        last: EngineError | None = None

        for attempt in range(attempts):
            try:
                produced = handler(node, ctx)
                return _Outcome(node=node, produced=produced, snapshot=ctx.snapshot())
            except PendingApproval as exc:      # 审批不是故障，不重试
                return _Outcome(node=node, error=exc, snapshot=ctx.snapshot())
            except EngineError as exc:
                last = exc
                if attempt + 1 < attempts:
                    time.sleep(self._backoff(node, attempt))
                    continue
                return _Outcome(node=node, error=exc, snapshot=ctx.snapshot())

        return _Outcome(node=node, error=last, snapshot=ctx.snapshot())  # pragma: no cover

    def _backoff(self, node: Node, attempt: int) -> float:
        """固定退避 50ms；指数退避 50/100/200ms，封顶 1s。"""
        exponential = node.retry is not None and node.retry.backoff == "exponential"
        delay = _BACKOFF_BASE * (2**attempt) if exponential else _BACKOFF_BASE
        return min(delay, _BACKOFF_CAP)

    # ==================== 状态推进 ====================

    def _block_untaken_branch(self, node: Node, produced: Any, blocked: set[int]) -> None:
        """条件节点：把没选中的那条 conditional 边封锁，下游自然 SKIPPED。"""
        if node.kind is not NodeKind.CONDITION:
            return
        chosen = "True" if bool(produced) else "False"
        for index, edge in self._out_edges.get(node.id, []):
            if edge.type is EdgeType.CONDITIONAL and edge.label != chosen:
                blocked.add(index)

    def _propagate(self, states: dict[str, NodeState], blocked: set[int]) -> None:
        """反复推进 PENDING 节点的状态，直到不再变化。

        判据只用"活跃入边"（未被封锁的边）：
        - 还有前驱在排队 / 执行 → 等；
        - 前驱全部 DONE → READY；
        - 前驱里有 FAILED，或有"因失败而跳过"的前驱 → SKIPPED（跟着死）；
        - 只有"分支没选中"导致的跳过：
          - 单入边 → SKIPPED（我也在这条灰掉的路线上）；
          - 多入边（汇合点 / END）→ 只要有一路 DONE 就 READY。
            否则条件分支灰掉一路，汇合点就永远走不到——join 与 merge 的区别就在这里。
        - 一条活跃入边都没有：若只剩 error 边，先挂着等 TRY 决定；否则 SKIPPED。
        """
        changed = True
        while changed:
            changed = False
            for node in self.graph.nodes:
                if states[node.id] is not NodeState.PENDING:
                    continue
                active = [
                    edge for index, edge in self._in_edges.get(node.id, []) if index not in blocked
                ]
                if not active:
                    # 只剩 error 边且还没触发补偿：先挂着，等 TRY 决定是补偿还是放弃
                    if any(
                        edge.type is EdgeType.ERROR
                        for _, edge in self._in_edges.get(node.id, [])
                    ):
                        continue
                    self._mark_skipped(node.id, _SKIP_BRANCH, states)
                    changed = True
                    continue

                pred_states = [states[edge.from_] for edge in active]
                if any(state in (NodeState.PENDING, NodeState.READY) for state in pred_states):
                    continue

                if all(state is NodeState.DONE for state in pred_states):
                    states[node.id] = NodeState.READY
                    changed = True
                    continue

                # 多条入边 + 至少一路真的跑完了 → 合并继续。
                # 这里必须在"失败跳过"判断之前：补偿分支跑完也要能汇回主干。
                if len(active) >= 2 and any(state is NodeState.DONE for state in pred_states):
                    states[node.id] = NodeState.READY
                    changed = True
                    continue

                # 单路：上游"失败"（含被 TRY 跳过的范围）→ 我也不能跑
                if any(state is NodeState.FAILED for state in pred_states) or any(
                    self._skip_reason_of.get(edge.from_) == _SKIP_FAILURE for edge in active
                ):
                    self._mark_skipped(node.id, _SKIP_FAILURE, states)
                    changed = True
                    continue

                self._mark_skipped(node.id, _SKIP_BRANCH, states)
                changed = True

    # ==================== 异常补偿 ====================

    def _build_try_guards(self) -> None:
        """为每个 TRY 预计算保护范围与补偿入口。

        BFS 从 TRY 的**非 error** 出边出发，不进入 error 目标子树。
        节点可能被多个 TRY 覆盖（嵌套），取"距离最近"的那个，等价于最内层。
        """
        best: dict[str, tuple[str, int]] = {}

        for try_node in (node for node in self.graph.nodes if node.kind is NodeKind.TRY):
            error_edges = [
                (index, edge)
                for index, edge in self._out_edges.get(try_node.id, [])
                if edge.type is EdgeType.ERROR
            ]
            if not error_edges:
                continue
            error_targets = {edge.to for _, edge in error_edges}
            self._error_edge_of[try_node.id] = error_edges[0][0]
            self._error_target_of[try_node.id] = error_edges[0][1].to

            distances: dict[str, int] = {}
            queue: deque[str] = deque()
            for _, edge in self._out_edges.get(try_node.id, []):
                if edge.type is EdgeType.ERROR:
                    continue
                if edge.to not in distances:
                    distances[edge.to] = 1
                    queue.append(edge.to)

            while queue:
                current = queue.popleft()
                for _, edge in self._out_edges.get(current, []):
                    if edge.to in error_targets or edge.to in distances:
                        continue
                    distances[edge.to] = distances[current] + 1
                    queue.append(edge.to)

            # 补偿分支自己会走到的节点不算"保护范围"：它们是汇合点 / 收尾节点，
            # 失败时不能一并跳过，否则补偿跑完也回不到主干（复合路径的经典坑）。
            reachable_from_error: set[str] = set()
            error_queue: deque[str] = deque(error_targets)
            while error_queue:
                current = error_queue.popleft()
                for _, edge in self._out_edges.get(current, []):
                    if edge.to not in reachable_from_error:
                        reachable_from_error.add(edge.to)
                        error_queue.append(edge.to)
            for shared in reachable_from_error:
                distances.pop(shared, None)

            for node_id, distance in distances.items():
                known = best.get(node_id)
                if known is None or distance < known[1]:
                    best[node_id] = (try_node.id, distance)

        self._guard_of = {node_id: try_id for node_id, (try_id, _) in best.items()}
        self._scope_of = {}
        for node_id, try_id in self._guard_of.items():
            self._scope_of.setdefault(try_id, set()).add(node_id)

    def _settle_pending(self, states: dict[str, NodeState], blocked: set[int]) -> bool:
        """把"已经没有活跃入边、但也永远等不到"的 PENDING 节点落定为 SKIPPED。

        典型场景：`TRY` 正常走完（没失败），error 分支的节点一直挂着。
        此时没有任何 READY 节点，也就不可能再有节点失败去触发补偿，可以安全落定。
        落定后必须重新传播，让共享的汇合点 / END 看到"跳过"并合并继续。

        返回是否发生了变化（变化了主循环就再跑一轮）。
        """
        changed = False
        for node in self.graph.nodes:
            if states[node.id] is not NodeState.PENDING:
                continue
            active = [
                edge for index, edge in self._in_edges.get(node.id, []) if index not in blocked
            ]
            if active:
                continue
            self._mark_skipped(node.id, _SKIP_BRANCH, states)
            changed = True

        if changed:
            self._propagate(states, blocked)
        return changed

    def _handle_failure(
        self,
        failed: list[_Outcome],
        states: dict[str, NodeState],
        blocked: set[int],
    ) -> str | None:
        """处理本批失败：能补偿就补偿并返回 None，不能补偿就返回中止原因。"""
        for outcome in failed:
            node = outcome.node
            error = outcome.error
            assert error is not None

            if isinstance(error, PendingApproval):
                self._mark_skipped(node.id, _SKIP_FAILURE, states)
                return str(error)

            try_id = self._guard_of.get(node.id)
            if try_id is None:
                states[node.id] = NodeState.FAILED
                return f"节点 {node.id}({node.kind.value}) 执行失败：{error}"

            # 补偿：范围内剩余节点全部跳过，error 边解锁、目标开始执行
            for scope_node in self._scope_of.get(try_id, set()):
                if states.get(scope_node) in (NodeState.PENDING, NodeState.READY):
                    self._mark_skipped(scope_node, _SKIP_FAILURE, states)
            states[node.id] = NodeState.FAILED
            target = self._error_target_of.get(try_id)
            if target is None:  # 预计算已保证有目标，双保险
                return f"节点 {node.id} 失败，且 TRY {try_id} 没有 error 边目标"
            blocked.discard(self._error_edge_of[try_id])
            states[target] = NodeState.READY
        return None

    # ==================== 状态标记 ====================

    def _mark_skipped(
        self,
        node_id: str,
        reason: str,
        states: dict[str, NodeState] | None = None,
    ) -> None:
        """标记为 SKIPPED 并记下原因（branch / failure）。"""
        if states is not None:
            states[node_id] = NodeState.SKIPPED
        self._skip_reason_of[node_id] = reason

    # ==================== 事件与产出 ====================

    def _event(
        self, node: Node, ctx: StateContext, *, steps: int, outcome: _Outcome
    ) -> StepEvent:
        snapshot = outcome.snapshot if outcome.snapshot is not None else ctx.snapshot()
        if outcome.error is not None:
            return StepEvent(
                step=steps,
                node_id=node.id,
                kind=node.kind.value,
                action="执行",
                variables=snapshot,
                result=None,
                next_node=None,
                status="failed",
                message=str(outcome.error),
            )
        return StepEvent(
            step=steps,
            node_id=node.id,
            kind=node.kind.value,
            action=_action_of(node),
            variables=snapshot,
            result=outcome.produced,
            next_node=self._next_hint(node),
            status="success",
            message=self._describe(node, outcome.produced),
        )

    def _next_hint(self, node: Node) -> str | None:
        """事件里的 ``next_node``：单出口给目标，多出口给 None（并行由批次表达）。"""
        outs = self._out_edges.get(node.id, [])
        if node.kind is NodeKind.END or not outs:
            return None
        if node.kind is NodeKind.CONDITION:
            return None  # 到底走哪条要看运行时结果，已体现在被跳过的分支上
        return outs[0][1].to if len(outs) == 1 else None

    def _collect_output(self, node: Node, ctx: StateContext, produced: Any) -> None:
        if node.kind is NodeKind.OUTPUT:
            ctx.outputs[node.params.get("var") or node.id] = produced
            return
        if node.kind is NodeKind.END:
            expression = node.params.get("expr", node.params.get("value"))
            if isinstance(expression, str):
                ctx.outputs[node.params.get("var") or node.id] = ctx.evaluate(expression)
            return
        if node.outputs:
            self._bind_declared_outputs(node, ctx, produced)

    def _bind_declared_outputs(self, node: Node, ctx: StateContext, produced: Any) -> None:
        """按 ``Node.outputs``（变量名 → 取值路径）把节点结果写进变量环境。

        IR v1.0 里这个字段就是干这个的：``{"status": "status"}`` 表示"从结果里取
        ``status`` 键，写进变量 ``status``"，之后 ``CONDITION`` 才能读到它。
        此前调度器完全没读这个字段，于是 ``status == 200`` 永远拿到声明默认值——
        这是 HTTP 工作流示例一直走 False 分支的真正原因。
        """
        for name, path in node.outputs.items():
            if name not in ctx.variables:
                raise NodeExecutionError(
                    f"节点 {node.id}({node.kind.value}) 的 outputs 目标 {name!r} 未在 variables "
                    f"中声明：请先在 FlowGraph.variables 里加上 {name!r}"
                )
            ctx.variables[name] = _extract_path(produced, path, node, name)

    def _describe(self, node: Node, produced: Any) -> str:
        """一句话说明（界面时间轴直接显示）。"""
        kind = node.kind
        if kind is NodeKind.START:
            return "流程开始"
        if kind is NodeKind.END:
            return "流程结束"
        if kind is NodeKind.PARALLEL:
            branches = (produced or {}).get("branches", [])
            return f"并行分发 {len(branches)} 路：{'、'.join(branches)}"
        if kind is NodeKind.JOIN:
            joined = (produced or {}).get("joined", [])
            return f"汇合完成（{len(joined)} 路：{'、'.join(joined)}）"
        if kind is NodeKind.TOOL_CALL:
            tool = node.params.get("tool") or "http"
            return f"调用 {tool} 成功"
        if kind is NodeKind.WAIT:
            return f"等待 {produced}s"
        if kind is NodeKind.HUMAN:
            info = produced or {}
            mode = "界面审批" if info.get("mode") == "input" else "演示模式自动通过"
            return f"人工审批通过（{mode}）"
        if kind is NodeKind.SUBFLOW:
            ref = node.params.get("ref") or node.params.get("flow_id")
            return f"子流程 {ref} 完成，返回 {len(produced or {})} 个输出"
        if kind is NodeKind.TRY:
            target = (produced or {}).get("error_handler")
            return f"异常边界就绪（补偿入口 {target}）"
        if kind is NodeKind.OUTPUT:
            return f"输出 {produced!r}"
        if kind is NodeKind.CONDITION:
            expression = node.params.get("expr") or node.params.get("cond") or "?"
            return f"判断 {expression} → {bool(produced)}"
        return f"{node.label or node.kind.value} 执行完成"

    def _skip_message(self, node: Node) -> str:
        """跳过原因（给界面显示，别只写"跳过"让人猜）。"""
        reason = self._skip_reason_of.get(node.id, _SKIP_BRANCH)
        if reason == _SKIP_FAILURE:
            return "已跳过（上游失败或处于异常补偿范围）"
        predecessors = [edge for _, edge in self._in_edges.get(node.id, [])]
        if not predecessors:
            return "已跳过（从 START 不可达）"
        if all(edge.type is EdgeType.ERROR for edge in predecessors):
            return "已跳过（未触发异常补偿）"
        return "已跳过（未选中该分支）"

    def __repr__(self) -> str:  # pragma: no cover - 仅调试用
        return f"WorkflowScheduler(graph={self.graph.name!r}, nodes={len(self.graph.nodes)})"


def _action_of(node: Node) -> Literal["进入", "执行", "判断", "结束"]:
    if node.kind is NodeKind.END:
        return "结束"
    if node.kind is NodeKind.START:
        return "进入"
    if node.kind is NodeKind.CONDITION:
        return "判断"
    return "执行"


def execute_workflow(
    graph: FlowGraph,
    inputs: dict[str, Any] | None = None,
    *,
    registry: NodeRegistry | None = None,
    max_steps: int | None = None,
    max_workers: int = 4,
    subflows: dict[str, FlowGraph] | None = None,
    depth: int = 0,
) -> ExecutionResult:
    """便捷函数：``WorkflowScheduler(graph).run(inputs)`` 的等价写法。"""
    return WorkflowScheduler(
        graph,
        registry=registry,
        max_steps=max_steps,
        max_workers=max_workers,
        subflows=subflows,
        depth=depth,
    ).run(inputs)


__all__ = ["NodeState", "WorkflowScheduler", "execute_workflow"]
