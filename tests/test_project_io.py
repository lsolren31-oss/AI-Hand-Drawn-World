"""打开存档的两条路：严格优先，草稿兜底。

这组用例锁的是一条**真实丢工作**的路径：校正页允许"结构还没补齐先存一版"
（判断节点只连了一条出口），``save_project`` 照收，但严格 ``load_project``
会因为 S009 直接抛 ``ValidationError``。没兜底时用户看到的是
"我明明存过，打开却是一屏英文校验栈"。
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from interface.project_io import OpenProjectError, open_project
from ir.flow_ir import load_graph
from services import AppService

_FIXTURE = Path(__file__).parent / "fixtures" / "ir" / "odd_even.flow.json"


def _unfinished_draft() -> dict:
    """判断节点只连了 True 一条出口 —— 校正页里最常见的"存一半"。"""
    return {
        "schema_version": "1.0",
        "domain": "flowchart",
        "name": "半成品",
        "nodes": [
            {"id": "s", "kind": "START", "label": "开始", "params": {},
             "position": {"x": 0, "y": 0}},
            {"id": "c", "kind": "CONDITION", "label": "判断",
             "params": {"expr": "a > 1"}, "position": {"x": 100, "y": 0}},
            {"id": "e", "kind": "END", "label": "结束", "params": {},
             "position": {"x": 200, "y": 0}},
        ],
        "edges": [
            {"from": "s", "to": "c"},
            {"from": "c", "to": "e", "label": "True", "type": "conditional"},
        ],
        "variables": {"a": {"type": "int", "default": 1}},
        "provenance": {"source": "manual", "confidence": 1.0, "needs_review": False},
    }


def test_finished_project_opens_strictly(sandbox_store: Path) -> None:
    """画完的图走严格通道：origin 是 project，没有需要提示的东西。"""
    project_id = AppService().save_project(load_graph(_FIXTURE), "完整图")

    graph, origin, note = open_project(AppService(), project_id)

    assert origin == "project"
    assert note == ""
    assert len(graph.nodes) == len(load_graph(_FIXTURE).nodes)


def test_unfinished_draft_opens_softly_with_a_note(sandbox_store: Path) -> None:
    """存了没画完的图，必须还能打开 —— 而且要明说"这是草稿、有几处结构问题"。"""
    from ir import parse_graph_soft

    draft, errors = parse_graph_soft(_unfinished_draft())
    assert draft is not None and errors, "这份 payload 本来就该是结构不合法的"
    project_id = AppService().save_project(draft, "半成品")

    with pytest.raises(Exception) as strict:  # noqa: B017 - 严格通道就该炸
        AppService().load_project(project_id)
    assert "S009" in str(strict.value), "严格通道炸的原因应该能说清是哪条结构规则"

    graph, origin, note = open_project(AppService(), project_id)

    assert origin == "draft"
    assert "草稿" in note
    assert str(len(errors)) in note
    assert len(graph.nodes) == 3, "节点要能进表格继续改"


def test_broken_archive_reports_instead_of_showing_a_stack(sandbox_store: Path) -> None:
    """连字段都不合法的存档（类型错 / 枚举非法）：报人话，不抛 ValidationError 上去。"""
    sandbox_store.mkdir(parents=True, exist_ok=True)
    (sandbox_store / "p_20260101_000000_bad0.flow.json").write_text(
        json.dumps({"nodes": [{"id": "x", "kind": "不存在的类型"}], "edges": []}),
        encoding="utf-8",
    )

    with pytest.raises(OpenProjectError, match="字段"):
        open_project(AppService(), "p_20260101_000000_bad0")


def test_missing_archive_reports_instead_of_showing_a_stack(sandbox_store: Path) -> None:
    """存档被删：提示"打不开"，而不是把 FileNotFoundError 甩到页面上。"""
    with pytest.raises(OpenProjectError, match="打不开"):
        open_project(AppService(), "p_20260101_000000_abcd")
