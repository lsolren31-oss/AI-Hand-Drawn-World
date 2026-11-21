"""生成的脚本必须**甩开页面就能跑**：命令行传参、有输出、`-h` 有用法。

这条以前是断的：`__main__` 里写死 `solve()`，参数全靠声明默认值 —— 下载下来的
`.py` 跑起来永远走同一条分支。用户的原话是"能做出基于这个流程图的一个程序"，
一个"跑起来什么都不问、也不打印"的脚本不算程序。
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

from engines.code_generator import generate
from ir.flow_ir import parse_graph


def _graph(payload_nodes: list[dict], edges: list, variables: dict) -> object:
    """``edges`` 允许写 (a, b) 简写，或直接给 {"from","to","label","type"} 的完整边。"""
    return parse_graph({
        "schema_version": "1.0",
        "domain": "flowchart",
        "name": "面积",
        "nodes": payload_nodes,
        "edges": [e if isinstance(e, dict) else {"from": e[0], "to": e[1]} for e in edges],
        "variables": variables,
        "provenance": {"source": "sketch", "confidence": 0.5, "needs_review": False},
    })


def _area_graph(**overrides: object) -> object:
    """start → 算面积（r 只读）→ 输出 → end。"""
    return _graph(
        [
            {"id": "n0", "kind": "START", "label": "开始", "params": {}, "position": {"x": 0, "y": 0}},
            {"id": "n1", "kind": "PROCESS", "label": "算面积",
             "params": {"assign": "面积 = 3.14 * r * r"}, "position": {"x": 100, "y": 0}},
            {"id": "n2", "kind": "OUTPUT", "label": "输出", "params": {"expr": "面积"},
             "position": {"x": 200, "y": 0}},
            {"id": "n3", "kind": "END", "label": "结束", "params": {}, "position": {"x": 300, "y": 0}},
        ],
        [("n0", "n1"), ("n1", "n2"), ("n2", "n3")],
        overrides.get("variables") or {"r": {"type": "int", "default": 1}},
    )


def test_read_only_variable_becomes_a_parameter() -> None:
    """`r` 在图上没有 INPUT 框，只被读取——它必须变成参数，否则永远是默认值。"""
    code = generate(_area_graph())
    assert "def solve(r: int = 1) -> object:" in code
    assert '_INPUT_SPECS: list[tuple[str, type]] = [("r", int)]' in code


def test_generated_program_runs_from_the_command_line(tmp_path: Path) -> None:
    script = tmp_path / "area.py"
    script.write_text(generate(_area_graph()), encoding="utf-8")

    out = subprocess.run(
        [sys.executable, str(script), "2"], capture_output=True, text=True, timeout=60
    )
    assert out.returncode == 0, out.stderr
    assert "12.56" in out.stdout


def test_program_without_arguments_uses_declared_defaults(tmp_path: Path) -> None:
    script = tmp_path / "area.py"
    script.write_text(generate(_area_graph()), encoding="utf-8")
    out = subprocess.run([sys.executable, str(script)], capture_output=True, text=True, timeout=60)
    assert out.returncode == 0, out.stderr
    assert "3.14" in out.stdout


def test_help_prints_usage(tmp_path: Path) -> None:
    script = tmp_path / "area.py"
    script.write_text(generate(_area_graph()), encoding="utf-8")
    out = subprocess.run([sys.executable, str(script), "-h"], capture_output=True, text=True, timeout=60)
    assert out.returncode == 0, out.stderr
    assert "用法" in out.stdout and "r" in out.stdout


def test_bad_argument_exits_with_a_readable_message(tmp_path: Path) -> None:
    script = tmp_path / "area.py"
    script.write_text(generate(_area_graph()), encoding="utf-8")
    out = subprocess.run([sys.executable, str(script), "不是数字"], capture_output=True, text=True, timeout=60)
    assert out.returncode != 0
    assert "需要 int" in (out.stderr + out.stdout)


def test_bool_argument_is_parsed_by_meaning(tmp_path: Path) -> None:
    """`bool("False")` 是 True —— 直接拿 bool 转换会让 `false` 变成真，必须按字面意思判。"""
    graph = _graph(
        [
            {"id": "n0", "kind": "START", "label": "开始", "params": {}, "position": {"x": 0, "y": 0}},
            {"id": "n1", "kind": "CONDITION", "label": "判断", "params": {"expr": "flag"},
             "position": {"x": 100, "y": 0}},
            {"id": "n2", "kind": "OUTPUT", "label": "真", "params": {"expr": "'真'"},
             "position": {"x": 200, "y": 0}},
            {"id": "n3", "kind": "OUTPUT", "label": "假", "params": {"expr": "'假'"},
             "position": {"x": 200, "y": 100}},
            {"id": "n4", "kind": "END", "label": "结束", "params": {}, "position": {"x": 300, "y": 0}},
        ],
        [
            ("n0", "n1"),
            {"from": "n1", "to": "n2", "label": "True", "type": "conditional"},
            {"from": "n1", "to": "n3", "label": "False", "type": "conditional"},
            ("n2", "n4"),
            ("n3", "n4"),
        ],
        {"flag": {"type": "bool", "default": True}},
    )

    script = tmp_path / "flag.py"
    script.write_text(generate(graph), encoding="utf-8")
    out = subprocess.run([sys.executable, str(script), "false"], capture_output=True, text=True, timeout=60)
    assert out.returncode == 0, out.stderr
    assert "假" in out.stdout and "真" not in out.stdout


def test_graph_without_output_prints_final_state(tmp_path: Path) -> None:
    """手绘流程图常常只画到「结束」，没有输出框——那就把变量终值打出来，别一声不响。"""
    graph = _graph(
        [
            {"id": "n0", "kind": "START", "label": "开始", "params": {}, "position": {"x": 0, "y": 0}},
            {"id": "n1", "kind": "PROCESS", "label": "累加",
             "params": {"assign": "总数 = 总数 + n"}, "position": {"x": 100, "y": 0}},
            {"id": "n2", "kind": "END", "label": "结束", "params": {}, "position": {"x": 200, "y": 0}},
        ],
        [("n0", "n1"), ("n1", "n2")],
        {"n": {"type": "int", "default": 5}, "总数": {"type": "int", "default": 0}},
    )
    script = tmp_path / "acc.py"
    script.write_text(generate(graph), encoding="utf-8")
    out = subprocess.run([sys.executable, str(script), "7"], capture_output=True, text=True, timeout=60)
    assert out.returncode == 0, out.stderr
    assert "总数 = 7" in out.stdout


def test_generated_code_still_compiles() -> None:
    """生成器出门前 compile() 兜底，这条守住"下载到的 .py 一定能编译"。"""
    code = generate(_area_graph())
    compile(code, "<gen>", "exec")
    assert "import sys" in code


@pytest.mark.parametrize("typ, expect", [("float", "float"), ("str", "str"), ("bool", "bool")])
def test_caster_follows_declared_type(typ: str, expect: str) -> None:
    code = generate(_area_graph(variables={"r": {"type": typ, "default": 1}}))
    assert f'("r", {expect})' in code
