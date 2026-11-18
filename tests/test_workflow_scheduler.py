"""workflow DAG 调度器（A6）与工具适配器（A7）测试。

D5/D6 的验收口径："并行 / 汇合 / 重试 / 补偿都能跑，且事件流和 flowchart 一致"。
因此这里既验证结果（outputs / success），也验证**调度行为本身**：

- 并行：两条 delay 分支的总耗时明显小于两倍单条耗时（真的并发，不是串行）；
- 汇合：JOIN 的事件步号一定在两条分支之后；
- 条件：没选中的分支出现 `status="skipped"` 事件，且汇合点仍能继续；
- 补偿：TRY 的 error 分支只在失败时执行一次，正常路径下不执行；
- 重试：`node.retry.times` 生效，用尽后失败并带节点 id；
- 审批：`HUMAN` 默认自动通过，显式拒绝时返回"待审批"并提示重跑参数。

外部动作一律用 `echo` / `delay` / 自定义假适配器，**测试不碰网络**。
"""

from __future__ import annotations

import time
from pathlib import Path

import pytest

from engines.dispatch import run_graph
from engines.errors import NodeExecutionError
from engines.tool_adapters import (
    AdapterError,
    UnknownAdapter,
    get_adapter,
    register_adapter,
    registered_adapters,
    unregister_adapter,
)
from engines.tool_adapters.builtin import http_adapter
from engines.workflow_scheduler import WorkflowScheduler, execute_workflow
from ir.flow_ir import Domain, FlowGraph, Node, NodeKind, load_graph, parse_graph
from services import AppService

FIXTURES = Path(__file__).resolve().parent / "fixtures" / "ir"


def wf(nodes: list[dict], edges: list[dict], *, variables: dict | None = None, name: str = "wf"):
    """构造 workflow 图的简写。"""
    return parse_graph(
        {
            "domain": "workflow",
            "name": name,
            "nodes": nodes,
            "edges": edges,
            "variables": variables or {},
            "provenance": {"source": "manual"},
        }
    )


def linear(*, tool: str = "echo", value: object = "ok") -> object:
    """START → TOOL_CALL → OUTPUT → END 的最小工作流。"""
    return wf(
        [
            {"id": "s", "kind": "START"},
            {"id": "call", "kind": "TOOL_CALL", "params": {"tool": tool, "value": value}},
            {"id": "o", "kind": "OUTPUT", "params": {"expr": "1 + 1"}},
            {"id": "e", "kind": "END"},
        ],
        [
            {"from": "s", "to": "call"},
            {"from": "call", "to": "o"},
            {"from": "o", "to": "e"},
        ],
    )


# ==================== 1. 线性执行 ====================


def test_linear_workflow_runs_end_to_end() -> None:
    result = run_graph(linear())
    assert result.success, result.error
    assert result.outputs == {"o": 2}
    assert [event.node_id for event in result.events] == ["s", "call", "o", "e"]
    assert [event.step for event in result.events] == [1, 2, 3, 4]


def test_events_use_same_contract_as_flowchart() -> None:
    """C 的回放逻辑必须能同时吃 flowchart 和 workflow，字段语义不能漂。"""
    result = run_graph(linear())
    for event in result.events:
        assert event.kind and event.action
        assert event.status in {"success", "failed", "skipped"}
        assert isinstance(event.variables, dict)
    assert result.events[0].action == "进入"
    assert result.events[-1].action == "结束"


# ==================== 2. 并行与汇合 ====================


def _diamond(seconds: float) -> object:
    """START → PARALLEL → 两条 WAIT 分支 → JOIN → END。"""
    return wf(
        [
            {"id": "s", "kind": "START"},
            {"id": "p", "kind": "PARALLEL"},
            {"id": "w1", "kind": "WAIT", "params": {"seconds": seconds}},
            {"id": "w2", "kind": "WAIT", "params": {"seconds": seconds}},
            {"id": "j", "kind": "JOIN"},
            {"id": "e", "kind": "END"},
        ],
        [
            {"from": "s", "to": "p"},
            {"from": "p", "to": "w1"},
            {"from": "p", "to": "w2"},
            {"from": "w1", "to": "j"},
            {"from": "w2", "to": "j"},
            {"from": "j", "to": "e"},
        ],
    )


def test_parallel_branches_run_concurrently() -> None:
    """两条各 0.15s 的分支如果串行要 0.3s；并发应在 0.15s 附近。"""
    started = time.perf_counter()
    result = run_graph(_diamond(0.15))
    elapsed = time.perf_counter() - started

    assert result.success, result.error
    assert elapsed < 0.27, f"两条 0.15s 分支耗时 {elapsed:.3f}s，看起来没有并发"


def test_join_runs_after_all_branches() -> None:
    result = run_graph(_diamond(0.01))
    steps = {event.node_id: event.step for event in result.events}
    assert steps["j"] > steps["w1"]
    assert steps["j"] > steps["w2"]
    join_event = next(event for event in result.events if event.node_id == "j")
    assert join_event.result == {"joined": ["w1", "w2"]}


# ==================== 3. 条件分支 ====================


def _conditional(expr: str) -> object:
    return wf(
        [
            {"id": "s", "kind": "START"},
            {"id": "c", "kind": "CONDITION", "params": {"expr": expr}},
            {"id": "yes", "kind": "TOOL_CALL", "params": {"tool": "echo", "value": "Y"}},
            {"id": "no", "kind": "TOOL_CALL", "params": {"tool": "echo", "value": "N"}},
            {"id": "j", "kind": "JOIN"},
            {"id": "e", "kind": "END"},
        ],
        [
            {"from": "s", "to": "c"},
            {"from": "c", "to": "yes", "label": "True", "type": "conditional"},
            {"from": "c", "to": "no", "label": "False", "type": "conditional"},
            {"from": "yes", "to": "j"},
            {"from": "no", "to": "j"},
            {"from": "j", "to": "e"},
        ],
    )


def test_untaken_branch_is_skipped_but_join_still_runs() -> None:
    result = run_graph(_conditional("1 > 0"))
    assert result.success, result.error

    status = {event.node_id: event.status for event in result.events}
    assert status["yes"] == "success"
    assert status["no"] == "skipped"
    assert status["j"] == "success", "条件灰掉一路后，汇合点仍必须能继续"
    assert status["e"] == "success"

    skip_event = next(event for event in result.events if event.node_id == "no")
    assert "未选中该分支" in skip_event.message


def test_false_branch_taken() -> None:
    result = run_graph(_conditional("0 > 1"))
    status = {event.node_id: event.status for event in result.events}
    assert status["no"] == "success"
    assert status["yes"] == "skipped"


# ==================== 4. TRY 异常补偿 ====================


def _try_graph(tool: str) -> object:
    """正常路径与补偿路径都汇到同一个 OUTPUT 节点（真实项目里最常见的写法）。"""
    return wf(
        [
            {"id": "s", "kind": "START"},
            {"id": "t", "kind": "TRY"},
            {"id": "call", "kind": "TOOL_CALL", "params": {"tool": tool}},
            {"id": "comp", "kind": "TOOL_CALL", "params": {"tool": "echo", "value": "fallback"}},
            {"id": "o", "kind": "OUTPUT", "params": {"expr": "'done'"}},
            {"id": "e", "kind": "END"},
        ],
        [
            {"from": "s", "to": "t"},
            {"from": "t", "to": "call"},
            {"from": "t", "to": "comp", "type": "error"},
            {"from": "call", "to": "o"},
            {"from": "comp", "to": "o"},
            {"from": "o", "to": "e"},
        ],
    )


def test_try_routes_to_error_branch_once() -> None:
    result = run_graph(_try_graph("nonexistent_tool"))
    assert result.success, result.error
    assert result.outputs == {"o": "done"}

    comp_events = [event for event in result.events if event.node_id == "comp"]
    assert len(comp_events) == 1, "补偿分支只能执行一次（error 边被重复解锁过）"
    failed = next(event for event in result.events if event.status == "failed")
    assert failed.node_id == "call"
    assert "未知的工具适配器" in failed.message


def test_try_normal_path_skips_compensation() -> None:
    result = run_graph(_try_graph("echo"))
    assert result.success, result.error
    status = {event.node_id: event.status for event in result.events}
    assert status["call"] == "success"
    assert status["comp"] == "skipped"
    skip = next(event for event in result.events if event.node_id == "comp")
    assert "未触发异常补偿" in skip.message


def test_failure_without_try_aborts_workflow() -> None:
    graph = wf(
        [
            {"id": "s", "kind": "START"},
            {"id": "call", "kind": "TOOL_CALL", "params": {"tool": "nope"}},
            {"id": "e", "kind": "END"},
        ],
        [{"from": "s", "to": "call"}, {"from": "call", "to": "e"}],
    )
    result = run_graph(graph)
    assert not result.success
    assert result.error is not None and "call" in result.error
    assert result.events[-1].status in {"failed", "skipped"}


# ==================== 5. 重试 ====================


@pytest.fixture
def flaky_adapter():
    """注册一个"前 N 次失败"的适配器，用完自动摘掉。"""
    state = {"failures": 0, "calls": 0}

    def adapter(node, ctx):
        state["calls"] += 1
        if state["failures"] > 0:
            state["failures"] -= 1
            raise AdapterError("临时故障")
        return "ok"

    register_adapter("flaky_test", adapter, override=True)
    yield state
    unregister_adapter("flaky_test")


def _retry_graph(times: int) -> object:
    return wf(
        [
            {"id": "s", "kind": "START"},
            {
                "id": "call",
                "kind": "TOOL_CALL",
                "params": {"tool": "flaky_test"},
                "retry": {"times": times, "backoff": "fixed"},
            },
            {"id": "e", "kind": "END"},
        ],
        [{"from": "s", "to": "call"}, {"from": "call", "to": "e"}],
    )


def test_retry_recovers_transient_failure(flaky_adapter) -> None:
    flaky_adapter["failures"] = 1
    result = run_graph(_retry_graph(2))

    assert result.success, result.error
    assert flaky_adapter["calls"] == 2
    assert result.events[1].result == "ok"


def test_retry_exhausted_reports_failure(flaky_adapter) -> None:
    flaky_adapter["failures"] = 5
    result = run_graph(_retry_graph(1))

    assert not result.success
    assert flaky_adapter["calls"] == 2  # 1 次首发 + 1 次重试
    assert result.error is not None and "临时故障" in result.error


# ==================== 6. 等待与审批 ====================


def test_wait_reports_actual_seconds() -> None:
    graph = wf(
        [
            {"id": "s", "kind": "START"},
            {"id": "w", "kind": "WAIT", "params": {"ms": 30}},
            {"id": "e", "kind": "END"},
        ],
        [{"from": "s", "to": "w"}, {"from": "w", "to": "e"}],
    )
    result = run_graph(graph)
    assert result.success, result.error
    assert result.events[1].result == pytest.approx(0.03, abs=1e-6)


def test_wait_requires_duration() -> None:
    # 结构校验要求 WAIT 带 seconds|ms，这里绕过校验模拟"图上被改坏"
    broken = FlowGraph.model_validate(
        {
            "domain": "workflow",
            "name": "broken_wait",
            "nodes": [
                {"id": "s", "kind": "START"},
                {"id": "w", "kind": "WAIT", "params": {}},
                {"id": "e", "kind": "END"},
            ],
            "edges": [{"from": "s", "to": "w"}, {"from": "w", "to": "e"}],
            "provenance": {"source": "manual"},
        },
        context={"skip_structure": True},
    )
    result = run_graph(broken)
    assert not result.success
    assert result.error is not None and "seconds" in result.error


def _human_graph() -> object:
    return wf(
        [
            {"id": "s", "kind": "START"},
            {"id": "h", "kind": "HUMAN", "params": {"prompt": "确认上线？"}},
            {"id": "e", "kind": "END"},
        ],
        [{"from": "s", "to": "h"}, {"from": "h", "to": "e"}],
    )


def test_human_auto_approves_in_demo_mode() -> None:
    result = run_graph(_human_graph())
    assert result.success, result.error
    assert result.events[1].result["mode"] == "auto"
    assert "自动通过" in result.events[1].message


def test_human_rejection_returns_pending_hint() -> None:
    result = run_graph(_human_graph(), {"approve_h": False})
    assert not result.success
    assert result.error is not None
    assert "等待人工审批" in result.error and "approve_h=true" in result.error


def test_human_explicit_approval() -> None:
    result = run_graph(_human_graph(), {"approve_h": True})
    assert result.success, result.error
    assert result.events[1].result["mode"] == "input"


# ==================== 7. 子流程 ====================


def test_subflow_runs_and_exposes_outputs() -> None:
    sub = load_graph("tests/fixtures/ir/sum_to_n.flow.json")
    main = wf(
        [
            {"id": "s", "kind": "START"},
            {
                "id": "sub",
                "kind": "SUBFLOW",
                "params": {"ref": "sum", "inputs": {"n": "$n"}, "output_var": "r"},
            },
            {"id": "o", "kind": "OUTPUT", "params": {"expr": "r['out_total']"}},
            {"id": "e", "kind": "END"},
        ],
        [
            {"from": "s", "to": "sub"},
            {"from": "sub", "to": "o"},
            {"from": "o", "to": "e"},
        ],
        variables={"n": {"type": "int", "default": 4}, "r": {"type": "dict", "default": {}}},
    )
    result = run_graph(main, {"n": 5}, subflows={"sum": sub})
    assert result.success, result.error
    assert result.outputs == {"o": 15}
    assert result.final_variables["r"] == {"out_total": 15}


def test_subflow_missing_reference_fails_loudly() -> None:
    sub = load_graph("tests/fixtures/ir/sum_to_n.flow.json")
    main = wf(
        [
            {"id": "s", "kind": "START"},
            {"id": "sub", "kind": "SUBFLOW", "params": {"ref": "sum"}},
            {"id": "e", "kind": "END"},
        ],
        [{"from": "s", "to": "sub"}, {"from": "sub", "to": "e"}],
    )
    result = run_graph(main)
    assert not result.success
    assert result.error is not None and "找不到子流程" in result.error
    # 传了就能跑
    assert run_graph(main, subflows={"sum": sub}).success


def test_subflow_recursion_is_capped() -> None:
    """自引用的子流程必须被深度上限拦住，而不是把栈打爆。"""
    main = wf(
        [
            {"id": "s", "kind": "START"},
            {"id": "sub", "kind": "SUBFLOW", "params": {"ref": "self"}},
            {"id": "e", "kind": "END"},
        ],
        [{"from": "s", "to": "sub"}, {"from": "sub", "to": "e"}],
        name="selfref",
    )
    result = run_graph(main, subflows={"self": main})
    assert not result.success
    assert result.error is not None and "嵌套超过" in result.error


# ==================== 8. 适配器层 ====================


def test_builtin_adapters_are_registered() -> None:
    run_graph(linear())  # 走一次 TOOL_CALL 以装载内置适配器
    assert {"echo", "delay", "http", "subflow"} <= set(registered_adapters())


def test_unknown_adapter_lists_available() -> None:
    with pytest.raises(UnknownAdapter) as exc:
        get_adapter("nope")
    assert "已注册" in str(exc.value)


def test_http_adapter_rejects_non_http_scheme() -> None:
    node = Node(id="x", kind=NodeKind.TOOL_CALL, params={"url": "file:///etc/passwd"})
    with pytest.raises(AdapterError) as exc:
        http_adapter(node, None)  # type: ignore[arg-type]
    assert "http/https" in str(exc.value)


def test_http_adapter_enforces_host_whitelist(monkeypatch) -> None:
    class _Settings:
        http_allowed_hosts = ["example.com"]
        http_timeout = 5

    monkeypatch.setattr("engines.tool_adapters.builtin.get_settings", lambda: _Settings())
    node = Node(id="x", kind=NodeKind.TOOL_CALL, params={"url": "http://evil.test/api"})
    with pytest.raises(AdapterError) as exc:
        http_adapter(node, None)  # type: ignore[arg-type]
    assert "白名单" in str(exc.value)


# ==================== 9. domain 分派与门面 ====================


def test_scheduler_rejects_flowchart_domain() -> None:
    graph = load_graph("tests/fixtures/ir/odd_even.flow.json")
    with pytest.raises(NodeExecutionError) as exc:
        WorkflowScheduler(graph).run({})
    assert "flowchart" in str(exc.value)


def test_dispatch_routes_by_domain() -> None:
    flowchart = load_graph("tests/fixtures/ir/sum_to_n.flow.json")
    assert run_graph(flowchart, {"n": 3}).outputs == {"out_total": 6}
    assert run_graph(linear()).outputs == {"o": 2}


def test_app_service_executes_both_domains() -> None:
    service = AppService()
    assert service.execute(load_graph("tests/fixtures/ir/odd_even.flow.json"), {"n": 4}).success
    assert service.execute(linear()).success


def test_app_service_passes_subflows() -> None:
    sub = load_graph("tests/fixtures/ir/sum_to_n.flow.json")
    main = wf(
        [
            {"id": "s", "kind": "START"},
            {"id": "sub", "kind": "SUBFLOW", "params": {"ref": "sum", "inputs": {"n": "$n"}}},
            {"id": "e", "kind": "END"},
        ],
        [{"from": "s", "to": "sub"}, {"from": "sub", "to": "e"}],
        variables={"n": {"type": "int", "default": 2}},
    )
    result = AppService().execute(main, {"n": 4}, subflows={"sum": sub})
    assert result.success, result.error
    subflow_event = next(event for event in result.events if event.node_id == "sub")
    assert subflow_event.result == {"out_total": 10}


def test_execute_workflow_convenience_matches_scheduler() -> None:
    assert execute_workflow(linear()).outputs == run_graph(linear()).outputs
    assert execute_workflow(linear()).success


def test_domain_enum_untouched() -> None:
    """防止有人为了图省事把 workflow 塞进 flowchart 路径。"""
    assert run_graph(linear()).success
    assert linear().domain is Domain.WORKFLOW


def test_workflow_fixture_runs_via_cli_contract() -> None:
    """C 联调用的样例图：并行 + join 边（带 join_key）+ 审批 + 输出。"""
    graph = load_graph(FIXTURES / "diamond_parallel.flow.json")
    result = run_graph(graph)
    assert result.success, result.error
    assert result.outputs == {"conclusion": "并行分支已完成并汇合"}

    steps = {event.node_id: event.step for event in result.events}
    assert steps["join"] > steps["fetch"]
    assert steps["join"] > steps["warmup"]


# ==================== TOOL_CALL 结果绑定（Node.outputs） ====================


def _binder_graph(outputs: dict | None, expr: str, variables: dict | None = None) -> object:
    """START → TOOL_CALL(outputs) → CONDITION(expr) → 两个 OUTPUT → END。"""
    call: dict = {"id": "call", "kind": "TOOL_CALL", "params": {"tool": "echo", "n": 7}}
    if outputs is not None:
        call["outputs"] = outputs
    return wf(
        [
            {"id": "s", "kind": "START"},
            call,
            {"id": "cond", "kind": "CONDITION", "params": {"expr": expr}},
            {"id": "yes", "kind": "OUTPUT", "params": {"expr": "'ok'"}},
            {"id": "no", "kind": "OUTPUT", "params": {"expr": "'bad'"}},
            {"id": "e", "kind": "END"},
        ],
        [
            {"from": "s", "to": "call"},
            {"from": "call", "to": "cond"},
            {"from": "cond", "to": "yes", "label": "True", "type": "conditional"},
            {"from": "cond", "to": "no", "label": "False", "type": "conditional"},
            {"from": "yes", "to": "e"},
            {"from": "no", "to": "e"},
        ],
        variables={"n": {"type": "int", "default": 0}} if variables is None else variables,
    )


def test_tool_call_outputs_bind_variable() -> None:
    """``outputs`` 把调用结果落进变量，CONDITION 才读得到——HTTP 示例恒走 False 的根因。"""
    graph = _binder_graph({"n": "n"}, "n == 7")
    result = run_graph(graph)
    assert result.success, result.error
    assert result.final_variables["n"] == 7
    assert result.outputs == {"yes": "ok"}


def test_tool_call_outputs_target_must_be_declared() -> None:
    """绑定到未声明的变量：报清楚，而不是让表达式层抛"未定义变量"。"""
    graph = _binder_graph({"ghost": "n"}, "ghost == 7", variables={})
    result = run_graph(graph)
    assert not result.success
    assert "未在 variables 中声明" in (result.error or "")


def test_tool_call_outputs_missing_path_lists_available_keys() -> None:
    """路径写错时列出可用键：``status_code`` 与 ``status`` 的错位就该这么暴露。"""
    graph = _binder_graph({"n": "status_code"}, "n == 7")
    result = run_graph(graph)
    assert not result.success
    assert "status_code" in (result.error or "")
    assert "可用的键有" in (result.error or "")


def test_tool_call_without_outputs_keeps_variables_clean() -> None:
    """不声明 outputs 时行为不变：结果只进事件流，变量环境不多出键。"""
    graph = wf(
        [
            {"id": "s", "kind": "START"},
            {"id": "call", "kind": "TOOL_CALL", "params": {"tool": "echo", "n": 7}},
            {"id": "e", "kind": "END"},
        ],
        [{"from": "s", "to": "call"}, {"from": "call", "to": "e"}],
    )
    result = run_graph(graph)
    assert result.success, result.error
    assert result.final_variables == {}
    assert result.events[1].result == {"n": 7}
