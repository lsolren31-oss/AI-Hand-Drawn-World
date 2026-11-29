"""最小复现子图（图版 delta debugging）的回归锁。

要钉住三件事：

1. **真的缩了**：节点数确实变少，而不是原样返回；
2. **缩出来的是同一种失败**：错误编码集合与执行错误文本必须与原图一致 ——
   否则"缩着缩着换了个错误"，用户最初问的问题已经被换掉了；
3. **缩出来的图仍然合法**：能 ``parse_graph``、`START`/`END` 还在。
   给用户看一张结构非法的图，比不给建议更糟。
"""

from __future__ import annotations

from pathlib import Path

import pytest

from engines.execution_engine import execute_graph
from engines.logic_validator import validate_graph
from engines.minimize import (
    MAX_CHECKS,
    Repro,
    minimize,
    minimize_diagnosis,
    minimize_failure,
)
from ir import parse_graph

FIXTURES = Path(__file__).resolve().parent / "fixtures" / "ir"


def _load(name: str):
    from ir import load_graph

    return load_graph(FIXTURES / f"{name}.flow.json")


def _codes(graph) -> frozenset[str]:
    return frozenset(i.code for i in validate_graph(graph) if i.severity == "error")


# ---------------------------------------------------------------- 造失败


def _with_dead_loop():
    """把循环的 False 出口指回循环体：环出不去 → E004。"""
    payload = _load("sum_to_n").to_dict()
    for edge in payload["edges"]:
        if edge.get("label") == "False" and edge["from"] == "loop":
            edge["to"] = "body"
    return parse_graph(payload)


def _with_broken_assign():
    """一条赋值写成语法错：E005。"""
    payload = _load("sum_to_n").to_dict()
    for node in payload["nodes"]:
        if node["id"] == "init_total":
            node["params"]["assign"] = "total = total +"
    return parse_graph(payload)


def _with_div_zero():
    """循环体里除零：运行期失败（诊断看不出来，只有真跑才知道）。"""
    payload = _load("sum_to_n").to_dict()
    for node in payload["nodes"]:
        if node["id"] == "body":
            node["params"]["assign"] = "total = total / 0"
    return parse_graph(payload)


# ---------------------------------------------------------------- 静态诊断


def test_dead_loop_shrinks_to_the_cycle_itself() -> None:
    """E004 缩到"那个环"：剩下的每个框都在环上，无关的上下游全被省掉。"""
    graph = _with_dead_loop()
    repro = minimize_diagnosis(graph)

    assert repro is not None
    assert repro.nodes < len(graph.nodes)
    assert set(repro.removed) & {"start", "end"} == set(), "入口与终点绝不能删"
    assert _codes(repro.graph) == _codes(graph), "必须还是同一种失败"
    # 剩下的每个非起止节点都得有出边 —— 结构不能塌
    for node in repro.graph.nodes:
        if node.kind.value != "END":
            assert repro.graph.out_edges(node.id), f"{node.id} 成了断路"


def test_broken_expression_shrinks_and_keeps_the_offending_node() -> None:
    """E005：出问题的那个框必须留下，否则缩出来的图"没毛病"，等于白缩。"""
    graph = _with_broken_assign()
    repro = minimize_diagnosis(graph)

    assert repro is not None
    assert "init_total" in {n.id for n in repro.graph.nodes}
    assert "E005" in repro.signal
    assert repro.nodes < len(graph.nodes)


def test_summary_says_how_much_was_saved() -> None:
    repro = minimize_diagnosis(_with_dead_loop())
    assert repro is not None
    assert f"原 {repro.original_nodes} 个" in repro.summary()
    assert f"省掉 {repro.saved} 个" in repro.summary()
    assert repro.saved == len(repro.removed)


def test_healthy_graph_has_nothing_to_minimize() -> None:
    assert minimize_diagnosis(_load("sum_to_n")) is None


def test_minimal_graph_reports_itself_as_minimal() -> None:
    """已经最小的图不该被"优化"成别的东西，也不该说省掉了 0 个。"""
    payload = _load("sum_to_n").to_dict()
    keep = {"start", "end"}  # 只剩入口与终点本身：START 没有出边 → E001
    payload["nodes"] = [n for n in payload["nodes"] if n["id"] in keep]
    payload["edges"] = []
    graph = parse_graph(payload)
    assert "E001" in _codes(graph), graph

    repro = minimize_diagnosis(graph)
    assert repro is not None
    assert repro.removed == ()
    assert repro.summary().startswith("已经是最小")


# ---------------------------------------------------------------- 运行期失败


def test_runtime_failure_shrinks_to_the_failing_step() -> None:
    """除零：缩完仍要在同一步除零，而不是"缩到不报错了"。"""
    graph = _with_div_zero()
    repro = minimize_failure(graph, {"n": 5})

    assert repro is not None
    assert "除数为零" in repro.signal
    assert repro.nodes < len(graph.nodes)
    trial = execute_graph(repro.graph, {"n": 5})
    assert not trial.success
    assert "除数为零" in (trial.error or "")


def test_successful_run_is_not_a_failure() -> None:
    assert minimize_failure(_load("sum_to_n"), {"n": 5}) is None


def test_bad_input_is_not_minimized() -> None:
    """输入类型错不是图的问题：缩出来会让人以为改图能解决。"""
    assert minimize_failure(_load("sum_to_n"), {"n": "abc"}) is None


# ---------------------------------------------------------------- 入口与不变量


def test_minimize_prefers_diagnosis_over_execution() -> None:
    """诊断不用执行、毫秒级，且它判出的问题执行时必然也会失败 —— 优先用它。"""
    graph = _with_dead_loop()
    repro = minimize(graph, {"n": 5})
    assert repro is not None
    assert repro.signal.startswith("E004")


def test_minimize_without_inputs_still_handles_diagnosis() -> None:
    assert minimize(_with_broken_assign()) is not None
    assert minimize(_load("sum_to_n")) is None


def test_repro_is_frozen_and_cheap_to_inspect() -> None:
    repro = minimize_diagnosis(_with_dead_loop())
    assert isinstance(repro, Repro)
    assert repro.checks <= MAX_CHECKS
    assert repro.checks > 0
    with pytest.raises(Exception):  # noqa: B017 - frozen dataclass 不允许改写
        repro.removed = ()  # type: ignore[misc]


# ---------------------------------------------------------------- 命令行入口


def test_cli_prints_the_minimal_repro_and_writes_it_out(
    tmp_path, capsys: pytest.CaptureFixture[str]
) -> None:
    """``python main.py minimize <file> --out``：一句话结论 + 剩下的框 + 可再跑的图。"""
    import json

    import main as cli

    src = tmp_path / "dead_loop.flow.json"
    payload = _load("sum_to_n").to_dict()
    for edge in payload["edges"]:
        if edge.get("label") == "False" and edge["from"] == "loop":
            edge["to"] = "body"
    src.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")

    out = tmp_path / "min.flow.json"
    assert cli.main(["minimize", str(src), "--out", str(out)]) == 0

    printed = capsys.readouterr().out
    assert "最小复现只剩" in printed and "E004" in printed
    assert "剩下的框：" in printed
    assert out.exists(), "写出的图要能再跑一遍，否则结论没法复核"
    assert len(json.loads(out.read_text(encoding="utf-8"))["nodes"]) < len(payload["nodes"])


def test_cli_returns_1_when_there_is_nothing_to_reproduce(
    capsys: pytest.CaptureFixture[str],
) -> None:
    """干净图必须非零退出：否则 CI 里"没东西可缩"会被当成缩成功了。"""
    import main as cli

    assert cli.main(["minimize", str(FIXTURES / "sum_to_n.flow.json")]) == 1
    assert "没有可复现的失败" in capsys.readouterr().out
