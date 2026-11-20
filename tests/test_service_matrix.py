"""A9 联调矩阵 —— 门面的四条链路必须在**同一张图**上同时成立。

一张图要过四关：

| 关 | 实现方 | 期望 |
|---|---|---|
| 诊断 ``validate`` | A8 | 无 error 级问题 |
| 执行 ``execute`` | A4 / A6 | ``success=True`` |
| 代码生成 ``generate_code`` | B5 / B6 | 产出可编译、有 ``solve()`` 的 Python |
| 测试生成 ``generate_tests`` | B7 | flowchart 全绿；workflow 明确报能力边界 |

为什么这组测试就是"与 B 联调"的证据：``run_and_verify`` 的**期望值由 B 的代码生成路径算出、
实际值由 A 的解释器跑出**。两边不一致就红。也就是说，测试全绿意味着
"同一张图、同一组输入，B 生成的代码与 A 的引擎算出同一个结果"——
这比任何人工对照记录都硬，也不会随着谁改一行代码而悄悄失效。

刻意**不钉**用例条数与具体边界值：那是 B 的调优范围，钉死了每加一个边界值都要改测试。
"""

from __future__ import annotations

import dataclasses
import re
from pathlib import Path
from typing import Any

import pytest

from config import get_settings
from engines import (
    test_generator as test_gen,  # 模块导入：直接 import TestGenError 会被 pytest 当测试类收集
)
from engines.errors import EngineError, GenerationError
from ir.flow_ir import Domain, FlowGraph, load_graph
from services import AppService
from storage import project_store

_FIXTURE_DIR = Path(__file__).parent / "fixtures" / "ir"
_FIXTURES = sorted(_FIXTURE_DIR.glob("*.flow.json"))


def _ids(paths: list[Path]) -> list[str]:
    return [p.name.removesuffix(".flow.json") for p in paths]


def _flowcharts() -> list[Path]:
    return [p for p in _FIXTURES if load_graph(p).domain is Domain.FLOWCHART]


def _workflows() -> list[Path]:
    return [p for p in _FIXTURES if load_graph(p).domain is Domain.WORKFLOW]


def _only(paths: list[Path], what: str) -> Path:
    assert len(paths) == 1, f"期望恰好一张 {what} 样例图，实际 {len(paths)} 张"
    return paths[0]


def _run_generated(code: str, inputs: dict[str, Any]) -> Any:
    """把生成代码 exec 后调用 ``solve(**inputs)``。

    用**关键字**而不是位置传参：生成器的形参顺序必须和 IR 的 INPUT 顺序一致，
    位置调用会把"顺序错了"这个 bug 藏起来，关键字调用则直接 TypeError。
    """
    namespace: dict[str, Any] = {}
    exec(compile(code, "<generated>", "exec"), namespace)  # noqa: S102 - 代码由本项目生成器产出
    solve = namespace["solve"]
    return solve(**inputs)


@pytest.fixture
def sandbox_store(tmp_path, monkeypatch) -> Path:
    """把 ``storage.project_store`` 指到临时目录。

    门面的 ``save_project`` / ``load_project`` **不暴露 base 参数**（签名冻结），
    所以只能从 settings 入手 —— 否则跑一次测试就往仓库的 ``data/projects/`` 里
    塞一个真存档，几次之后历史列表里全是测试垃圾。
    """
    root = tmp_path / "projects"
    settings = dataclasses.replace(get_settings(), storage_dir=root)
    monkeypatch.setattr(project_store, "get_settings", lambda: settings)
    return root


# ==================== 四关全通（矩阵主测试） ====================


@pytest.mark.parametrize("path", _FIXTURES, ids=_ids(_FIXTURES))
def test_facade_four_stages_on_every_fixture(path: Path) -> None:
    """诊断 / 执行 / 代码生成 三关对两种 domain 都成立；测试生成分域断言。"""
    graph = load_graph(path)
    service = AppService()

    # 1) 诊断：只允许 warning（例如"没画输出框"这种提醒），error 必须为零
    errors = [issue for issue in service.validate(graph) if issue.severity == "error"]
    assert errors == [], f"诊断报了 error：{[(i.code, i.message) for i in errors]}"

    # 2) 执行：默认输入即可跑通（fixture 的变量都有 default）
    result = service.execute(graph)
    assert result.success is True, result.error
    assert result.events, "执行必须留下事件流，否则 C 的回放页没东西可放"

    # 3) 代码生成：可编译 + 有统一入口（flowchart 是 solve()，workflow 是 run()）
    code = service.generate_code(graph)
    compile(code, "<generated>", "exec")
    entry = "def solve(" if graph.domain is Domain.FLOWCHART else "def run("
    assert entry in code, f"{graph.domain} 的生成代码缺少入口 {entry}"

    # 4) 测试生成：flowchart 必须全绿；workflow 是明确的"不支持"
    if graph.domain is Domain.FLOWCHART:
        report = service.generate_tests(graph)
        assert report.total > 0
        assert report.failed == 0, f"有 {report.failed} 条用例两边算不一致：{report.details[:3]}"
        assert report.passed == report.total
    else:
        with pytest.raises(GenerationError):
            service.generate_tests(graph)


@pytest.mark.parametrize("path", _flowcharts(), ids=_ids(_flowcharts()))
def test_generated_code_agrees_with_interpreter(path: Path) -> None:
    """同一组输入，生成代码返回值 == 解释器 outputs 的最后一个值。

    这条比 ``generate_tests`` 更直白：不经过 TestReport 的聚合，
    直接拿两条实现路径的原始结果对撞，失败信息里能同时看到两个值。
    """
    graph = load_graph(path)
    service = AppService()

    case = test_gen.generate_cases(graph)[0]
    expected = _run_generated(service.generate_code(graph), case.inputs)
    result = service.execute(graph, dict(case.inputs))

    assert result.success is True, result.error
    assert result.outputs, "图必须至少有一个输出节点，否则没法比对"
    interpreter_latest = list(result.outputs.values())[-1]
    assert expected == interpreter_latest, (
        f"inputs={case.inputs} 生成代码={expected!r} 引擎={interpreter_latest!r}"
    )


# ==================== 能力边界：workflow 的测试生成 ====================


def test_workflow_test_generation_is_a_capability_boundary() -> None:
    """workflow 的测试生成报的是"这件事做不到"，不是"还没写"。

    这个区别对界面至关重要：前者必须原话展示，后者才可以降级成演示数据。
    所以这里同时钉消息内容和异常类型，防止有人为了"让页面不报错"改成静默返回空报告。
    """
    graph = load_graph(_only(_workflows(), "workflow"))
    with pytest.raises(GenerationError, match="仅支持 flowchart"):
        AppService().generate_tests(graph)


def test_generation_error_is_distinguishable_from_missing_implementation() -> None:
    """``GenerationError`` 属于引擎错误体系，且**不是** ``NotImplementedError``。"""
    assert issubclass(test_gen.TestGenError, GenerationError)
    assert issubclass(GenerationError, EngineError)
    assert not issubclass(GenerationError, NotImplementedError)


# ==================== 存档：门面层 roundtrip ====================


@pytest.mark.parametrize("path", _FIXTURES, ids=_ids(_FIXTURES))
def test_save_and_load_roundtrip_through_facade(path: Path, sandbox_store: Path) -> None:
    """存了再读必须一模一样（节点、边、变量、domain），且 id 是 ASCII 安全形状。"""
    graph = load_graph(path)
    service = AppService()

    project_id = service.save_project(graph, "联调存档")
    assert re.fullmatch(r"p_\d{8}_\d{6}_[0-9a-f]{4}", project_id), project_id
    assert project_id.isascii()

    loaded: FlowGraph = service.load_project(project_id)
    assert loaded.name == "联调存档", "存档内的 name 应同步成用户填的名字"
    assert loaded.domain is graph.domain
    assert loaded.nodes == graph.nodes
    assert loaded.edges == graph.edges
    assert loaded.variables == graph.variables


def test_save_project_appends_history(sandbox_store: Path) -> None:
    """连续存两份，历史里两条都在，且**刚存的排第一**（C 的列表页直接读这个顺序）。"""
    graph = load_graph(_FIXTURES[0])
    service = AppService()
    first = service.save_project(graph, "第一份")
    second = service.save_project(graph, "第二份")

    ids = [row["id"] for row in project_store.list_projects()]
    assert ids[:2] == [second, first]


def test_load_project_rejects_path_traversal(sandbox_store: Path) -> None:
    """id 直接参与拼路径，非法形状必须在门面层就炸（``ValueError``，不是读到别的文件）。"""
    with pytest.raises(ValueError, match="project_id"):
        AppService().load_project("../../etc/passwd")


def test_load_project_missing_archive_is_explicit(sandbox_store: Path) -> None:
    """存档不存在要给 ``FileNotFoundError``，界面才能提示"存档被删了"而不是"未知错误"。"""
    with pytest.raises(FileNotFoundError):
        AppService().load_project("p_20260101_000000_abcd")
