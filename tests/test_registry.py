"""节点注册表（A3）契约测试。

覆盖三块：
1. 元数据完整性——15 种节点一个不缺，且与 `ir.validation` 的 domain / 参数规则不漂移；
2. 注册与取用——重复注册、覆盖、未注册报错（A3 验收："报错清晰"）；
3. 图级校验与展示——`assert_all_registered`、`describe`、CLI 表格。
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

from engines.handlers import BUILTIN_HANDLERS, load_default_handlers
from ir.flow_ir import Domain, NodeKind, load_graph
from ir.registry import (
    DEFAULT_REGISTRY,
    NODE_META,
    DuplicateHandler,
    NodeRegistry,
    RegistryError,
    UnregisteredNodeKind,
    describe_kinds,
    get_handler,
    has_handler,
    kinds_for,
)
from ir.validation import FLOWCHART_ONLY_KINDS, REQUIRED_PARAMS, WORKFLOW_ONLY_KINDS

ROOT = Path(__file__).resolve().parents[1]
FIXTURES = Path(__file__).resolve().parent / "fixtures" / "ir"


def workflow_graph():
    """最小合法工作流图：START → TOOL_CALL → END。"""
    from ir.flow_ir import parse_graph

    return parse_graph(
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


# ==================== 1. 元数据完整性 ====================

def test_meta_covers_all_kinds() -> None:
    """新增 NodeKind 时必须补元数据，否则这条直接失败。"""
    assert set(NODE_META) == set(NodeKind)


def test_meta_domains_align_with_validation() -> None:
    """元数据里的 domain 与校验规则必须一致，防止两处漂移。"""
    for kind, meta in NODE_META.items():
        if kind in WORKFLOW_ONLY_KINDS:
            assert meta.domains == frozenset({Domain.WORKFLOW}), kind
        elif kind in FLOWCHART_ONLY_KINDS:
            assert meta.domains == frozenset({Domain.FLOWCHART}), kind
        else:
            assert meta.domains == frozenset(
                {Domain.FLOWCHART, Domain.WORKFLOW}
            ), kind


def test_meta_params_come_from_single_source() -> None:
    """必填参数只有 ir.validation.REQUIRED_PARAMS 一个维护点。"""
    for kind, meta in NODE_META.items():
        assert meta.required_params == REQUIRED_PARAMS.get(kind, ()), kind


def test_meta_params_hint_readable() -> None:
    assert NODE_META[NodeKind.INPUT].params_hint == "var|name"
    assert NODE_META[NodeKind.FOR].params_hint == "var + iter|range"
    assert NODE_META[NodeKind.START].params_hint == "-"


def test_meta_has_chinese_name_and_category() -> None:
    for kind, meta in NODE_META.items():
        assert meta.name_zh.strip(), kind
        assert meta.category in {"端", "io", "计算", "分支", "工作流"}, kind
        assert meta.description.strip(), kind


# ==================== 2. 注册与取用 ====================

def test_load_default_handlers_registers_every_kind() -> None:
    """A3 验收：按 kind 能取到 handler，15 种全部可取。"""
    registry = load_default_handlers(NodeRegistry())
    assert registry.missing_kinds() == []
    for kind in NodeKind:
        assert callable(registry.get(kind)), kind


def test_load_is_idempotent() -> None:
    registry = load_default_handlers(NodeRegistry())
    size = len(registry)
    load_default_handlers(registry)          # 第二次不应抛 DuplicateHandler
    assert len(registry) == size


def test_duplicate_registration_raises_with_hint() -> None:
    registry = NodeRegistry()
    registry.register(NodeKind.PROCESS, lambda node, ctx: None)
    with pytest.raises(DuplicateHandler) as exc:
        registry.register(NodeKind.PROCESS, lambda node, ctx: None)
    assert "PROCESS" in str(exc.value)
    assert "override=True" in str(exc.value)


def test_override_replaces_handler() -> None:
    registry = NodeRegistry()
    first = registry.register(NodeKind.PROCESS, lambda node, ctx: "first")
    second = registry.register(NodeKind.PROCESS, lambda node, ctx: "second", override=True)

    assert first is not second
    assert registry.get(NodeKind.PROCESS) is second
    assert registry.get(NodeKind.PROCESS)(None, None) == "second"  # type: ignore[arg-type]


def test_unregistered_kind_error_is_actionable() -> None:
    """A3 验收：未注册 kind 的报错必须说清"缺什么、有什么、怎么修"。"""
    registry = NodeRegistry()
    registry.register(NodeKind.START, lambda node, ctx: None)

    with pytest.raises(UnregisteredNodeKind) as exc:
        registry.get(NodeKind.TOOL_CALL)

    message = str(exc.value)
    assert "TOOL_CALL" in message
    assert "已注册" in message and "START" in message
    assert "未注册" in message
    assert "load_default_handlers" in message
    # LookupError 语义：能被 except KeyError 兜住
    assert isinstance(exc.value, LookupError)


def test_unregister_and_clear() -> None:
    registry = load_default_handlers(NodeRegistry())
    registry.unregister(NodeKind.WAIT)
    assert not registry.has(NodeKind.WAIT)
    assert NodeKind.WAIT in registry.missing_kinds()

    registry.clear()
    assert len(registry) == 0
    assert len(registry.missing_kinds()) == len(list(NodeKind))


def test_contains_and_len_protocol() -> None:
    registry = load_default_handlers(NodeRegistry())
    assert NodeKind.PROCESS in registry
    assert "PROCESS" not in registry          # type: ignore[operator]
    assert len(registry) == len(BUILTIN_HANDLERS)


def test_decorator_usage() -> None:
    registry = NodeRegistry()

    @registry.register(NodeKind.OUTPUT)
    def handle(node, ctx):  # noqa: ANN001, ANN202
        return "ok"

    assert registry.get(NodeKind.OUTPUT) is handle


# ==================== 3. 图级校验与展示 ====================

def test_assert_all_registered_passes_on_fixture() -> None:
    registry = load_default_handlers(NodeRegistry())
    graph = load_graph(FIXTURES / "sum_to_n.flow.json")
    registry.assert_all_registered(graph)      # 不应抛异常


def test_assert_all_registered_reports_missing_with_node_ids() -> None:
    registry = load_default_handlers(NodeRegistry())
    registry.unregister(NodeKind.TOOL_CALL)

    with pytest.raises(RegistryError) as exc:
        registry.assert_all_registered(workflow_graph())

    message = str(exc.value)
    assert "TOOL_CALL" in message
    assert "call" in message, "报错应指出具体是哪个节点缺 handler"
    assert "load_default_handlers" in message


def test_describe_rows_shape() -> None:
    registry = load_default_handlers(NodeRegistry())
    rows = registry.describe()
    assert len(rows) == len(NodeKind)
    row = next(r for r in rows if r["kind"] == "CONDITION")
    assert row["registered"] is True
    assert row["params"] == "expr|cond"
    assert row["domains"] == "flowchart/workflow"


def test_describe_filters_by_domain() -> None:
    load_default_handlers()
    flowchart = {r["kind"] for r in describe_kinds(Domain.FLOWCHART)}
    workflow = {r["kind"] for r in describe_kinds(Domain.WORKFLOW)}

    assert "WHILE" in flowchart and "WHILE" not in workflow
    assert "TOOL_CALL" in workflow and "TOOL_CALL" not in flowchart
    assert "PROCESS" in flowchart and "PROCESS" in workflow


def test_kinds_for_domain() -> None:
    assert NodeKind.WHILE in kinds_for(Domain.FLOWCHART)
    assert NodeKind.WHILE not in kinds_for(Domain.WORKFLOW)
    assert NodeKind.TOOL_CALL in kinds_for(Domain.WORKFLOW)


# ==================== 4. handler 骨架行为 ====================

def test_start_and_end_are_noop() -> None:
    load_default_handlers()
    assert get_handler(NodeKind.START)(None, None) is None  # type: ignore[arg-type]
    assert get_handler(NodeKind.END)(None, None) is None    # type: ignore[arg-type]


def test_control_handlers_are_implemented() -> None:
    """A4 交付后，8 种控制流 handler 必须能真的干活（不再抛 NotImplementedError）。"""
    from engines.context import StateContext
    from ir.flow_ir import parse_graph

    graph = parse_graph(
        {
            "domain": "flowchart",
            "name": "registry_smoke",
            "nodes": [
                {"id": "s", "kind": "START"},
                {"id": "nin", "kind": "INPUT", "params": {"var": "n"}},
                {"id": "p", "kind": "PROCESS", "params": {"assign": "x = n + 1"}},
                {"id": "c", "kind": "CONDITION", "params": {"expr": "x > 1"}},
                {"id": "o", "kind": "OUTPUT", "params": {"expr": "x"}},
                {"id": "e", "kind": "END"},
            ],
            "edges": [
                {"from": "s", "to": "nin"},
                {"from": "nin", "to": "p"},
                {"from": "p", "to": "c"},
                {"from": "c", "to": "o", "label": "True", "type": "conditional"},
                {"from": "c", "to": "e", "label": "False", "type": "conditional"},
                {"from": "o", "to": "e"},
            ],
            "variables": {"n": {"type": "int", "default": 2}},
            "provenance": {"source": "manual"},
        }
    )
    load_default_handlers()
    ctx = StateContext(graph, {"n": 2})
    nodes = graph.node_map

    assert get_handler(NodeKind.INPUT)(nodes["nin"], ctx) == 2
    assert get_handler(NodeKind.PROCESS)(nodes["p"], ctx) == 3
    assert get_handler(NodeKind.CONDITION)(nodes["c"], ctx) is True
    assert get_handler(NodeKind.OUTPUT)(nodes["o"], ctx) == 3


def test_workflow_handlers_are_implemented() -> None:
    """A6 交付后，7 种工作流 handler 都必须能真的干活（不再抛 NotImplementedError）。"""
    from engines.context import StateContext
    from ir.flow_ir import load_graph, parse_graph

    sub = load_graph(FIXTURES / "sum_to_n.flow.json")
    graph = parse_graph(
        {
            "domain": "workflow",
            "name": "workflow_smoke",
            "nodes": [
                {"id": "s", "kind": "START"},
                {"id": "t", "kind": "TRY"},
                {"id": "sub", "kind": "SUBFLOW", "params": {"ref": "sum", "inputs": {"n": 2}}},
                {"id": "p", "kind": "PARALLEL"},
                {"id": "call", "kind": "TOOL_CALL", "params": {"tool": "echo", "value": "ok"}},
                {"id": "w", "kind": "WAIT", "params": {"ms": 1}},
                {"id": "j", "kind": "JOIN"},
                {"id": "h", "kind": "HUMAN", "params": {"prompt": "继续？"}},
                {"id": "comp", "kind": "TOOL_CALL", "params": {"tool": "echo", "value": "c"}},
                {"id": "e", "kind": "END"},
            ],
            "edges": [
                {"from": "s", "to": "t"},
                {"from": "t", "to": "sub"},
                {"from": "t", "to": "comp", "type": "error"},
                {"from": "sub", "to": "p"},
                {"from": "p", "to": "call"},
                {"from": "p", "to": "w"},
                {"from": "call", "to": "j"},
                {"from": "w", "to": "j"},
                {"from": "j", "to": "h"},
                {"from": "comp", "to": "h"},
                {"from": "h", "to": "e"},
            ],
            "provenance": {"source": "manual"},
        }
    )
    load_default_handlers()
    ctx = StateContext(graph, {}, subflows={"sum": sub})
    nodes = graph.node_map

    assert get_handler(NodeKind.SUBFLOW)(nodes["sub"], ctx) == {"out_total": 3}
    assert get_handler(NodeKind.PARALLEL)(nodes["p"], ctx) == {"branches": ["call", "w"]}
    assert get_handler(NodeKind.TOOL_CALL)(nodes["call"], ctx) == "ok"
    assert get_handler(NodeKind.WAIT)(nodes["w"], ctx) == pytest.approx(0.001)
    assert get_handler(NodeKind.JOIN)(nodes["j"], ctx) == {"joined": ["call", "w"]}
    assert get_handler(NodeKind.HUMAN)(nodes["h"], ctx)["approved"] is True
    assert get_handler(NodeKind.TRY)(nodes["t"], ctx) == {"error_handler": "comp"}


def test_default_registry_reachable() -> None:
    load_default_handlers()
    assert has_handler(NodeKind.PROCESS)
    assert get_handler(NodeKind.PROCESS) is DEFAULT_REGISTRY.get(NodeKind.PROCESS)


# ==================== 5. CLI ====================

def test_cli_kinds_runs() -> None:
    proc = subprocess.run(
        [sys.executable, "main.py", "kinds", "--domain", "flowchart"],
        cwd=ROOT,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert "CONDITION" in proc.stdout
    assert "TOOL_CALL" not in proc.stdout, "--domain flowchart 不应出现工作流节点"
    assert "未注册 handler： 无" in proc.stdout or "未注册 handler：无" in proc.stdout
