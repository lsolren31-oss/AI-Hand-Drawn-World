"""画板图 → 可执行代码的端到端测试（C）。

这条链以前是断的：``AppService.generate_code`` 一直抛 ``NotImplementedError``
（B5/B6 的 ``engines/code_generator.py`` 早就写好了，只是门面没接上），
于是报告页只能吐一份"骨架"，用户拿到的是一堆注释而不是能跑的程序。

这里不只断言"返回了字符串"，而是**把生成的代码 exec 一遍再调用**：
下载下来的 .py 双击能跑，才算真的生成成功。
"""

from __future__ import annotations

import pytest

from interface.board_graph import graph_from_board
from interface.mock_service import MockAppService
from ir.flow_ir import Domain


def shape(sid: str, kind: str, x: int, y: int, text: str) -> dict:
    return {"id": sid, "type": kind, "x": x, "y": y, "w": 158, "h": 58, "text": text}


def circle_graph():
    payload = {
        "title": "圆的面积",
        "shapes": [
            shape("s1", "start", 0, 200, "开始"),
            shape("s2", "input", 200, 200, "输入 r"),
            shape("s3", "process", 400, 200, "面积 = 3.14*r*r"),
            shape("s4", "output", 600, 200, "输出 面积"),
            shape("s5", "end", 800, 200, "结束"),
        ],
        "links": [
            {"from": "s1", "to": "s2"},
            {"from": "s2", "to": "s3"},
            {"from": "s3", "to": "s4"},
            {"from": "s4", "to": "s5"},
        ],
    }
    graph, _, errors = graph_from_board(payload)
    assert errors == []
    assert graph is not None
    return graph


# ---------------------------------------------------------------- 代码生成


def test_generate_code_is_real_not_skeleton() -> None:
    """不能再出现"后端尚未就绪"的骨架。"""
    code = MockAppService().generate_code(circle_graph())
    assert "def solve(" in code
    assert "尚未就绪" not in code
    assert "TODO" not in code
    assert "面积 = 3.14*r*r" in code


def test_generated_code_actually_runs() -> None:
    """exec 一遍再调用 —— 只断言字符串包含某段文字是自欺欺人。"""
    code = MockAppService().generate_code(circle_graph())
    namespace: dict = {}
    exec(compile(code, "<generated>", "exec"), namespace)  # noqa: S102 - 就是要跑生成物
    assert callable(namespace["solve"])
    assert namespace["solve"](2) == pytest.approx(12.56)
    assert namespace["solve"]() == pytest.approx(3.14 * 3 * 3)  # 默认值来自 variables


def test_generate_code_never_raises_for_odd_graphs() -> None:
    """框里写的是"a + b ="这种非赋值：代码生成器要么生成，要么降级，绝不能抛栈。"""
    payload = {
        "shapes": [
            shape("s1", "start", 0, 200, "开始"),
            shape("s2", "process", 200, 200, "a + b ="),
            shape("s3", "output", 400, 200, "输出 n"),
        ],
        "links": [{"from": "s1", "to": "s2"}, {"from": "s2", "to": "s3"}],
    }
    graph, _, errors = graph_from_board(payload)
    assert errors == [] and graph is not None
    code = MockAppService().generate_code(graph)
    namespace: dict = {}
    exec(compile(code, "<generated>", "exec"), namespace)  # noqa: S102
    assert namespace["solve"]() is not None


def test_workflow_domain_generates_orchestration_script() -> None:
    """工作流生成的是编排脚本（内嵌 IR + 调受控执行器），不是算法代码。"""
    from ir.flow_ir import load_graph

    graph = load_graph("tests/fixtures/ir/diamond_parallel.flow.json")
    code = MockAppService().generate_code(graph)
    assert graph.domain is Domain.WORKFLOW
    assert "run_graph" in code or "IR" in code


# ---------------------------------------------------------------- 测试报告


def test_generate_tests_runs_for_real() -> None:
    """B7 接上之后，报告是真跑出来的：用例数 > 0，且 expected/actual 都有值。"""
    report = MockAppService().generate_tests(circle_graph())
    assert report.total > 0
    assert report.total == report.passed + report.failed
    assert all("expected" in row and "actual" in row for row in report.details)
    assert report.passed >= 1
