"""flowchart 解释器（A4）测试。

验收口径来自 BACKLOG 的 D4 里程碑："执行引擎能逐步跑出事件流 → C 的可视化页可真实联调"。
所以除了"结果对不对"，重点验证**事件流能不能被界面直接用**：

- `step` 从 1 连续递增，`next_node` 串成完整路径（界面靠它画走到哪了）；
- `variables` 是每一步的**独立深拷贝**（共享引用会让回放全部显示最终值，是最高频返工点）；
- 出错时事件流保留到出错节点，`message` 里带节点 id（界面要高亮它）。

同时覆盖四类边界：缺输入、表达式错、死循环、多出口。
"""

from __future__ import annotations

from pathlib import Path

import pytest

from engines.context import StateContext, build_initial_variables
from engines.errors import InputError, NodeExecutionError, StepLimitExceeded
from engines.execution_engine import ProgramInterpreter, execute_graph
from engines.handlers import load_default_handlers
from ir.flow_ir import FlowGraph, NodeKind, load_graph, parse_graph
from ir.registry import ExecutionContext, NodeRegistry
from services import AppService

FIXTURES = Path(__file__).resolve().parent / "fixtures" / "ir"


# ==================== 测试图 ====================


def odd_even() -> FlowGraph:
    return load_graph(FIXTURES / "odd_even.flow.json")


def sum_to_n() -> FlowGraph:
    return load_graph(FIXTURES / "sum_to_n.flow.json")


def for_sum_graph() -> FlowGraph:
    """FOR 版累加：START → INPUT → total=0 → FOR(i in 1..n) → 输出。"""
    return parse_graph(
        {
            "domain": "flowchart",
            "name": "for_sum",
            "nodes": [
                {"id": "s", "kind": "START"},
                {"id": "nin", "kind": "INPUT", "params": {"var": "n"}},
                {"id": "init", "kind": "PROCESS", "params": {"assign": "total = 0"}},
                {"id": "loop", "kind": "FOR", "params": {"var": "i", "iter": "range(1, n+1)"}},
                {"id": "body", "kind": "PROCESS", "params": {"assign": "total = total + i"}},
                {"id": "out", "kind": "OUTPUT", "params": {"expr": "total"}},
                {"id": "e", "kind": "END"},
            ],
            "edges": [
                {"from": "s", "to": "nin"},
                {"from": "nin", "to": "init"},
                {"from": "init", "to": "loop"},
                {"from": "loop", "to": "body", "label": "True", "type": "conditional"},
                {"from": "loop", "to": "out", "label": "False", "type": "conditional"},
                {"from": "body", "to": "loop"},
                {"from": "out", "to": "e"},
            ],
            "variables": {"n": {"type": "int", "default": 4}, "total": {"type": "int", "default": 0}},
            "provenance": {"source": "manual"},
        }
    )


def dead_loop_graph() -> FlowGraph:
    """while True + x = x + 1：用来验证 max_steps 兜底。"""
    return parse_graph(
        {
            "domain": "flowchart",
            "name": "dead_loop",
            "nodes": [
                {"id": "s", "kind": "START"},
                {"id": "w", "kind": "WHILE", "params": {"expr": "True"}},
                {"id": "p", "kind": "PROCESS", "params": {"assign": "x = x + 1"}},
                {"id": "e", "kind": "END"},
            ],
            "edges": [
                {"from": "s", "to": "w"},
                {"from": "w", "to": "p", "label": "True", "type": "conditional"},
                {"from": "w", "to": "e", "label": "False", "type": "conditional"},
                {"from": "p", "to": "w"},
            ],
            "variables": {"x": {"type": "int", "default": 0}},
            "provenance": {"source": "manual"},
        }
    )


# ==================== 1. 正常执行 ====================


@pytest.mark.parametrize(("n", "expected_output"), [(4, "偶数"), (7, "奇数")])
def test_branch_takes_true_false_edge(n: int, expected_output: str) -> None:
    result = execute_graph(odd_even(), {"n": n})
    assert result.success, result.error
    assert list(result.outputs.values()) == [expected_output]


@pytest.mark.parametrize(("n", "expected"), [(5, 15), (1, 1), (0, 0)])
def test_while_loop_accumulates(n: int, expected: int) -> None:
    result = execute_graph(sum_to_n(), {"n": n})
    assert result.success, result.error
    assert result.outputs == {"out_total": expected}
    assert result.final_variables["total"] == expected


def test_declared_default_is_used_when_input_missing() -> None:
    """odd_even 里 n 声明了 default=0，不传输入也应该跑通并走 False 边。"""
    result = execute_graph(odd_even())
    assert result.success, result.error
    assert list(result.outputs.values()) == ["偶数"]


def test_input_is_coerced_to_declared_type() -> None:
    """界面传进来的常是字符串，声明为 int 时应自动转换。"""
    result = execute_graph(sum_to_n(), {"n": "3"})
    assert result.success, result.error
    assert result.outputs == {"out_total": 6}


def test_for_loop_semantics() -> None:
    result = execute_graph(for_sum_graph(), {"n": 4})
    assert result.success, result.error
    assert result.outputs == {"out": 10}
    assert result.final_variables["i"] == 4
    messages = [event.message for event in result.events]
    assert any("第 1 轮：i = 1" in message for message in messages)
    assert any("迭代结束" in message for message in messages)


# ==================== 2. 事件流契约 ====================

def test_steps_are_sequential_and_linked() -> None:
    result = execute_graph(odd_even(), {"n": 4})
    assert [event.step for event in result.events] == list(range(1, result.steps + 1))
    assert result.steps == len(result.events)

    # next_node 把事件串成一条完整路径，最后一步没有后继
    for current, following in zip(result.events, result.events[1:], strict=False):
        assert current.next_node == following.node_id
    assert result.events[-1].next_node is None


def test_event_actions_match_node_kind() -> None:
    events = {event.node_id: event for event in execute_graph(odd_even(), {"n": 4}).events}
    assert events["start"].action == "进入"
    assert events["cond"].action == "判断"
    assert events["end"].action == "结束"
    assert events["in_n"].action == "执行"


def test_variable_snapshots_are_isolated() -> None:
    """每条事件必须是独立快照，否则 C 回放时看到的全是最终值。"""
    result = execute_graph(sum_to_n(), {"n": 5})
    first = result.events[1].variables   # 第 2 步：刚读完 n、还没累加
    last = result.events[-1].variables

    assert first["total"] == 0
    assert last["total"] == 15
    assert first is not last
    assert first is not result.final_variables

    # 改快照不能影响执行结果（证明是深拷贝而非共享引用）
    first["n"] = 999
    assert result.final_variables["n"] == 5


def test_internal_state_never_leaks_into_snapshots() -> None:
    """FOR 的迭代状态是引擎内部键，不能出现在界面变量表里。"""
    result = execute_graph(for_sum_graph(), {"n": 3})
    for event in result.events:
        assert not [name for name in event.variables if name.startswith("__")]
    assert not [name for name in result.final_variables if name.startswith("__")]


# ==================== 3. 运行期错误 → success=False（保留事件流） ====================

def test_missing_input_returns_failed_result() -> None:
    graph = parse_graph(
        {
            "domain": "flowchart",
            "name": "no_input",
            "nodes": [
                {"id": "s", "kind": "START"},
                {"id": "nin", "kind": "INPUT", "params": {"var": "m"}},
                {"id": "e", "kind": "END"},
            ],
            "edges": [{"from": "s", "to": "nin"}, {"from": "nin", "to": "e"}],
            "provenance": {"source": "manual"},
        }
    )
    result = execute_graph(graph, {})

    assert not result.success
    assert result.error is not None and "m" in result.error and "缺少输入" in result.error
    assert result.events[-1].status == "failed"
    assert result.events[-1].node_id == "nin"


def test_expression_error_identifies_node() -> None:
    graph = parse_graph(
        {
            "domain": "flowchart",
            "name": "bad_expr",
            "nodes": [
                {"id": "s", "kind": "START"},
                {"id": "p", "kind": "PROCESS", "params": {"assign": "x = undefined + 1"}},
                {"id": "e", "kind": "END"},
            ],
            "edges": [{"from": "s", "to": "p"}, {"from": "p", "to": "e"}],
            "variables": {"x": {"type": "int", "default": 0}},
            "provenance": {"source": "manual"},
        }
    )
    result = execute_graph(graph)

    assert not result.success
    assert result.error is not None
    assert "p(PROCESS)" in result.error
    assert "undefined" in result.error
    assert result.events[-1].status == "failed"


def test_branch_without_false_edge_fails_gracefully() -> None:
    """结构校验保证分支有两条边；这里绕过构造校验模拟"图被改坏"的情况。"""
    from ir.flow_ir import FlowGraph

    payload = {
        "domain": "flowchart",
        "name": "broken_branch",
        "nodes": [
            {"id": "s", "kind": "START"},
            {"id": "c", "kind": "CONDITION", "params": {"expr": "1 > 0"}},
            {"id": "e", "kind": "END"},
        ],
        "edges": [
            {"from": "s", "to": "c"},
            {"from": "c", "to": "e", "label": "False", "type": "conditional"},
        ],
        "provenance": {"source": "manual"},
    }
    graph = FlowGraph.model_validate(payload, context={"skip_structure": True})

    result = execute_graph(graph)
    assert not result.success
    assert result.error is not None and "True" in result.error


def test_multiple_out_edges_are_rejected_with_hint() -> None:
    graph = parse_graph(
        {
            "domain": "flowchart",
            "name": "two_exits",
            "nodes": [
                {"id": "s", "kind": "START"},
                {"id": "p", "kind": "PROCESS", "params": {"assign": "x = 1"}},
                {"id": "e1", "kind": "END"},
                {"id": "e2", "kind": "END"},
            ],
            "edges": [
                {"from": "s", "to": "p"},
                {"from": "p", "to": "e1"},
                {"from": "p", "to": "e2"},
            ],
            "variables": {"x": {"type": "int", "default": 0}},
            "provenance": {"source": "manual"},
        }
    )
    result = execute_graph(graph)
    assert not result.success
    assert result.error is not None and "CONDITION" in result.error


def test_end_node_expr_goes_into_outputs() -> None:
    graph = parse_graph(
        {
            "domain": "flowchart",
            "name": "end_expr",
            "nodes": [
                {"id": "s", "kind": "START"},
                {"id": "e", "kind": "END", "params": {"expr": "6 * 7"}},
            ],
            "edges": [{"from": "s", "to": "e"}],
            "provenance": {"source": "manual"},
        }
    )
    result = execute_graph(graph)
    assert result.success, result.error
    assert result.outputs == {"e": 42}


# ==================== 4. 结构性错误 → 抛异常 ====================

def test_dead_loop_hits_max_steps_with_trace() -> None:
    with pytest.raises(StepLimitExceeded) as exc:
        execute_graph(dead_loop_graph(), max_steps=20)
    message = str(exc.value)
    assert "20" in message
    assert "→" in message, "报错要带最近访问路径，否则没法定位环形结构"
    assert "w" in message


def test_workflow_domain_is_rejected_until_a6() -> None:
    graph = parse_graph(
        {
            "domain": "workflow",
            "name": "tool_demo",
            "nodes": [
                {"id": "s", "kind": "START"},
                {"id": "call", "kind": "TOOL_CALL", "params": {"tool": "http"}},
                {"id": "e", "kind": "END"},
            ],
            "edges": [{"from": "s", "to": "call"}, {"from": "call", "to": "e"}],
            "provenance": {"source": "manual"},
        }
    )
    with pytest.raises(NodeExecutionError) as exc:
        execute_graph(graph)
    assert "A6" in str(exc.value)


def test_unexpected_handler_bug_is_not_swallowed() -> None:
    """只有 EngineError 会被转成 failed 结果；真 bug 必须炸出来，否则没法调试。"""
    graph = parse_graph(
        {
            "domain": "flowchart",
            "name": "boom",
            "nodes": [
                {"id": "s", "kind": "START"},
                {"id": "p", "kind": "PROCESS", "params": {"assign": "x = 1"}},
                {"id": "e", "kind": "END"},
            ],
            "edges": [{"from": "s", "to": "p"}, {"from": "p", "to": "e"}],
            "variables": {"x": {"type": "int", "default": 0}},
            "provenance": {"source": "manual"},
        }
    )
    registry = load_default_handlers(NodeRegistry())

    def boom(node, ctx):
        """模拟 handler 内部 bug（不是 EngineError，不应被吞掉）。"""
        raise RuntimeError("handler bug")

    registry.register(NodeKind.PROCESS, boom, override=True)
    with pytest.raises(RuntimeError, match="handler bug"):
        ProgramInterpreter(graph, registry=registry).run()


# ==================== 5. 上下文与门面 ====================


def test_state_context_satisfies_protocol() -> None:
    """handler 只依赖协议，A4 的实现必须结构上满足它。"""
    ctx = StateContext(sum_to_n(), {"n": 5})
    assert isinstance(ctx, ExecutionContext)
    assert ctx.variables["n"] == 5
    assert ctx.evaluate("n + 1") == 6
    ctx.assign("n = n + 1")
    assert ctx.variables["n"] == 6
    assert ctx.snapshot()["n"] == 6


def test_build_initial_variables_keeps_undeclared_inputs() -> None:
    """演示时 `-i n=7` 不该因为忘了声明就失败。"""
    variables = build_initial_variables(sum_to_n(), {"n": 7, "extra": "hi"})
    assert variables["n"] == 7
    assert variables["extra"] == "hi"


def test_input_type_error_is_reported() -> None:
    with pytest.raises(InputError) as exc:
        build_initial_variables(sum_to_n(), {"n": "abc"})
    assert "n" in str(exc.value)


def test_app_service_execute_is_wired() -> None:
    """C 的唯一入口必须真的能跑（D4 里程碑）。"""
    result = AppService().execute(sum_to_n(), {"n": 5})
    assert result.success
    assert result.outputs == {"out_total": 15}
    assert len(result.events) == result.steps > 0


# ==================== 进度回调（后台执行 / 界面进度条） ====================


def test_on_event_pushes_every_failure_and_the_last_step() -> None:
    """短图（步数少、跑得比节流窗口还快）也必须把每一步推出来。

    节流是为了长循环省开销，不能顺手把"整个运行只有 6 步"也吃掉 ——
    那样进度条会一直停在"第 1 步"，用户以为卡住了。
    """
    seen: list[int] = []
    result = execute_graph(sum_to_n(), {"n": 5}, on_event=lambda event: seen.append(event.step))

    assert seen, "既然给了回调就必须被调用"
    assert seen[-1] == result.steps
    assert seen == sorted(seen)


def test_on_event_is_throttled_on_long_loops() -> None:
    """长循环里回调次数必须远小于步数：每步跨线程一次比执行本身还贵。"""
    seen = 0

    def count(_event) -> None:
        nonlocal seen
        seen += 1

    result = execute_graph(for_sum_graph(), {"n": 3000}, on_event=count)
    assert result.success
    assert result.steps > 5000, "这张图要真的跑出几千步，否则节流测不出来"
    assert seen < result.steps / 4, f"回调 {seen} 次 / {result.steps} 步，节流没生效"


def test_on_event_receives_the_failed_step_immediately() -> None:
    """出错那一步不受节流限制：用户最需要第一时间看到"卡在哪"。"""
    from ir.flow_ir import parse_graph as _parse

    broken = _parse(
        {
            "domain": "flowchart",
            "name": "除零",
            "nodes": [
                {"id": "s", "kind": "START"},
                {"id": "nin", "kind": "INPUT", "params": {"var": "n"}},
                {"id": "boom", "kind": "PROCESS", "params": {"assign": "x = 10 / n"}},
                {"id": "out", "kind": "OUTPUT", "params": {"expr": "x"}},
                {"id": "e", "kind": "END"},
            ],
            "edges": [
                {"from": "s", "to": "nin"},
                {"from": "nin", "to": "boom"},
                {"from": "boom", "to": "out"},
                {"from": "out", "to": "e"},
            ],
            "variables": {"n": {"type": "int", "default": 0}, "x": {"type": "int", "default": 0}},
            "provenance": {"source": "text", "confidence": 1.0},
        }
    )

    seen: list[str] = []
    result = execute_graph(broken, {"n": 0}, on_event=lambda event: seen.append(event.status))

    assert result.success is False
    assert seen[-1] == "failed", "失败事件必须推出去，不能等下一个节流窗口"
    assert "boom" in (result.error or "")


def test_on_event_is_optional_and_old_calls_still_work() -> None:
    """不传回调时行为与之前完全一致（CLI / 测试里大量这种调用）。"""
    result = AppService().execute(sum_to_n(), {"n": 5})
    assert result.success and result.steps == len(result.events)
