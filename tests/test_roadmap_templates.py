"""模板库：结构必须钉得住，且每套模板都能真的出图。"""

from __future__ import annotations

import json

import pytest

from config import Settings
from diagram import svg_document
from inputs import roadmap_templates, roadmap_writer
from inputs.roadmap_templates import (
    constrain,
    list_templates,
    load_template,
    prompt_hint,
)

_IDS = {item.id for item in list_templates()}


def test_catalog_lists_distinct_templates() -> None:
    assert {"linear_pipeline", "matrix_mechanism", "branch_decision",
            "compare_vs", "evidence_chain", "illustrated_cards"} <= _IDS
    names = [item.name for item in list_templates()]
    assert len(names) == len(set(names))


@pytest.mark.parametrize("template_id", sorted(_IDS))
def test_every_template_renders(template_id: str) -> None:
    roadmap = load_template(template_id)
    roadmap.validate()
    svg = svg_document(roadmap)
    assert "<svg" in svg[:120]
    assert roadmap.title in svg


def test_constrain_forces_shape_even_when_model_ignores_it() -> None:
    template = load_template("linear_pipeline")
    # 模型少给两列、多给一行、cell 写成字符串——都不该改变最终骨架
    payload = {
        "title": "随便排的",
        "columns": [{"title": "甲"}],
        "rows": [
            {"title": "一", "cells": ["做了什么"]},
            {"title": "二", "cells": ["多余的行"]},
        ],
        "style": "auto",
    }
    data = constrain(payload, template)
    assert len(data["columns"]) == len(template.columns) == 4
    assert len(data["rows"]) == len(template.rows)
    assert len(template.rows) == 2  # 主链路 + 支撑条件
    assert len(data["rows"][0]["cells"]) == len(template.rows[0].cells) == 4
    assert data["style"] == template.style
    assert data["rows"][0]["cells"][0]["paragraphs"] == ["做了什么"]


def test_broken_catalog_entries_are_skipped_not_fatal(monkeypatch, tmp_path) -> None:
    """手工改 catalog 漏字段 / 混入字符串时，好模板仍要能列出来。"""
    (tmp_path / "catalog.json").write_text(
        json.dumps([
            {"id": "ok", "name": "可用", "category": "流程", "description": "", "file": "x.json"},
            {"id": "incomplete", "name": "缺字段"},
            "不是对象",
        ]),
        encoding="utf-8",
    )
    (tmp_path / "x.json").write_text("{}", encoding="utf-8")
    monkeypatch.setattr(roadmap_templates, "_ROOT", tmp_path)

    assert [item.id for item in list_templates()] == ["ok"]

    (tmp_path / "catalog.json").write_text('{"不是": "数组"}', encoding="utf-8")
    assert list_templates() == []


def test_catalog_skips_templates_whose_file_is_gone(monkeypatch, tmp_path) -> None:
    """登记了但骨架文件不在，就不列出来。

    这正是"新克隆的仓库"会遇到的情形：catalog 随仓库走，而它指向的骨架可能是本机
    生成的（`generated/` 不入库），或者被人手动删过。列出来的后果是列表显示 7 套、
    点最后一套才报错——用户会以为是自己点错了，而不是"这条本来就不该在列表里"。
    """
    (tmp_path / "catalog.json").write_text(
        json.dumps([
            {"id": "there", "name": "在", "category": "流程", "description": "", "file": "there.json"},
            {"id": "gone", "name": "不在", "category": "流程", "description": "", "file": "gone.json"},
        ]),
        encoding="utf-8",
    )
    (tmp_path / "there.json").write_text("{}", encoding="utf-8")
    monkeypatch.setattr(roadmap_templates, "_ROOT", tmp_path)

    assert [item.id for item in list_templates()] == ["there"]


def test_prompt_hint_states_hard_constraints() -> None:
    template = load_template("branch_decision")
    hint = prompt_hint(template)
    assert "不要改列数" in hint
    assert f"columns={len(template.columns)}" in hint
    assert f"rows={len(template.rows)}" in hint
    assert template.style in hint


def test_compose_from_image_with_template_uses_its_shape(monkeypatch) -> None:
    """视觉模型那条路也要压回模板，不能因为换了输入通道就自由排版。"""
    from pathlib import Path

    template = load_template("evidence_chain")
    payload = {
        "title": "筛选流程",
        "columns": [{"title": "步骤"}],
        "rows": [{"title": "第一步", "cells": [{"paragraphs": ["取样"]}]}],
    }

    monkeypatch.setattr("inputs.vlm_reader.ask_json", lambda *a, **k: payload)
    raw = (Path(__file__).resolve().parent.parent / "data" / "examples" / "assets" / "gel.png").read_bytes()
    made = roadmap_writer.compose_from_image(
        raw,
        "草稿",
        settings=Settings(vlm_api_key="k", vlm_model="demo", vlm_base_url="https://example.com/v1"),
        template=template,
    )
    assert made.source == "llm"
    assert len(made.roadmap.rows) == len(template.rows) == 5
    assert made.roadmap.style == template.style


def test_compose_with_template_uses_its_shape(monkeypatch) -> None:
    """模板约束要走完整条生成链，而不只是提示词里写一句。"""
    template = load_template("compare_vs")
    payload = {
        "title": "两条路",
        "columns": [{"title": "A"}, {"title": "B"}, {"title": "多余"}],
        "rows": [{"title": "构建", "cells": ["甲", "乙"]}],
    }

    class _FakeClient:
        def chat_json(self, messages, schema):  # noqa: ANN001, ANN201
            return payload

    monkeypatch.setattr(roadmap_writer, "_client", lambda: _FakeClient())
    made = roadmap_writer.compose(
        "比较两条路线", settings=Settings(llm_api_key="k"), template=template
    )
    assert made.source == "llm"
    assert len(made.roadmap.columns) == 2
    assert len(made.roadmap.rows) == len(template.rows) == 3
    assert made.roadmap.style == template.style
