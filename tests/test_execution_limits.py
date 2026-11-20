"""执行配额与事件流上限（D10）。

两个数管着同一件事的两面，别混：

| 参数 | 含义 | 超限后果 |
|---|---|---|
| ``max_steps`` | 最多走多少步 | **报错中止**（可能是死循环，也可能只是循环次数超配额） |
| ``max_events`` | 最多记多少条回放事件 | **执行照常跑完**，只停止记录 |

D10 之前只有 1000 步配额，于是「求和 1..1000」这种完全正确的程序被判成死循环
（3 节点 × 1000 轮 ≈ 3000 步）——用户看到"疑似死循环"，实际上程序没问题。
"""

from __future__ import annotations

import pytest

from engines.errors import StepLimitExceeded
from engines.execution_engine import ProgramInterpreter
from ir.flow_ir import FlowGraph, parse_graph


def sum_loop() -> FlowGraph:
    """``while i < n: t += i`` —— 最典型的"正常但步数多"的图。"""
    return parse_graph(
        {
            "domain": "flowchart",
            "name": "累加 1 到 n",
            "nodes": [
                {"id": "s", "kind": "START"},
                {"id": "in", "kind": "INPUT", "params": {"var": "n"}},
                {"id": "i0", "kind": "PROCESS", "params": {"assign": "i = 0"}},
                {"id": "t0", "kind": "PROCESS", "params": {"assign": "t = 0"}},
                {"id": "w", "kind": "WHILE", "params": {"expr": "i < n"}},
                {"id": "b", "kind": "PROCESS", "params": {"assign": "t = t + i"}},
                {"id": "i1", "kind": "PROCESS", "params": {"assign": "i = i + 1"}},
                {"id": "o", "kind": "OUTPUT", "params": {"expr": "t"}},
                {"id": "e", "kind": "END"},
            ],
            "edges": [
                {"from": "s", "to": "in"},
                {"from": "in", "to": "i0"},
                {"from": "i0", "to": "t0"},
                {"from": "t0", "to": "w"},
                {"from": "w", "to": "b", "type": "conditional", "label": "True"},
                {"from": "b", "to": "i1"},
                {"from": "i1", "to": "w"},
                {"from": "w", "to": "o", "type": "conditional", "label": "False"},
                {"from": "o", "to": "e"},
            ],
            "variables": {
                "n": {"type": "int", "default": 10},
                "i": {"type": "int", "default": 0},
                "t": {"type": "int", "default": 0},
            },
            "provenance": {"source": "manual"},
        }
    )


# ---------------------------------------------------------------- 步数配额


def test_long_but_finite_loop_is_not_a_dead_loop() -> None:
    """n=1000 的累加是 3007 步：旧默认（1000）会直接报"疑似死循环"。"""
    result = ProgramInterpreter(sum_loop()).run({"n": 1000})

    assert result.success is True, result.error
    assert result.steps == 3007
    assert result.outputs["o"] == sum(range(1000))


def test_default_budget_is_a_quota_not_a_loop_detector() -> None:
    """默认配额必须明显大于"演示里会出现的最大循环"，否则误报比死循环更常见。"""
    from config import get_settings

    settings = get_settings()
    # 3 节点/轮的循环跑 1 万轮 ≈ 3 万步，仍然要跑得动
    result = ProgramInterpreter(sum_loop()).run({"n": 10_000})
    assert result.success is True
    assert result.steps == 30_007
    assert settings.exec_max_steps >= 30_007 * 2, "配额至少要比常见循环高一个量级"


def test_step_limit_message_explains_how_to_raise_it() -> None:
    """超限消息不能只说"疑似死循环"——它也可能只是一张正常的、循环次数很多的图。

    用户唯一的自救办法是调大 ``EXEC_MAX_STEPS``，所以消息里必须写出来。
    """
    with pytest.raises(StepLimitExceeded) as exc:
        ProgramInterpreter(sum_loop(), max_steps=20).run({"n": 1000})

    message = str(exc.value)
    assert "20" in message
    assert "死循环" in message
    assert "循环次数超过配额" in message
    assert "EXEC_MAX_STEPS" in message


# ---------------------------------------------------------------- 事件流上限


def test_events_are_truncated_but_execution_completes() -> None:
    """事件只留前 N 条，结果该有的都有（输出、最终变量、真实步数）。"""
    result = ProgramInterpreter(sum_loop(), max_events=50).run({"n": 100})

    assert result.success is True, result.error
    assert result.steps == 307, "步数必须真实，截断只影响回放数据"
    assert len(result.events) == 50
    assert result.events_truncated is True
    assert result.outputs["o"] == sum(range(100))
    assert result.final_variables["i"] == 100


def test_events_not_truncated_under_cap() -> None:
    """没超上限就不该打标记，否则页面会白提示"只能看前 N 步"。"""
    result = ProgramInterpreter(sum_loop(), max_events=10_000).run({"n": 10})

    assert result.events_truncated is False
    assert len(result.events) == result.steps == 37


def test_truncation_flag_survives_failure_path() -> None:
    """失败路径也要带 truncated 标记，否则页面上的"步数/事件"对不上还没解释。"""
    graph = sum_loop()
    # 把输出节点删掉，制造一次运行期失败（OUTPUT 引用未定义的变量）
    broken = graph.model_copy(
        update={
            "nodes": [
                node.model_copy(update={"params": {"expr": "不存在的变量"}})
                if node.kind.value == "OUTPUT"
                else node
                for node in graph.nodes
            ]
        }
    )
    result = ProgramInterpreter(broken, max_events=5).run({"n": 100})

    assert result.success is False
    assert result.events_truncated is True
    assert len(result.events) == 5
    assert result.steps > 5
