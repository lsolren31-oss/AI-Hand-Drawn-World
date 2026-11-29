"""AI 做模板 → 填内容 → 出图的端到端测试（离线，用假模型钉住每一步）。

单元测试各管一段，最容易断的是段与段之间的契约：
总监给的 ``Roadmap`` 能不能被 writer 当模板压住？压完的 spec 能不能被渲染器画出来？
存盘的模板能不能从 catalog 重新加载？这些只有把整条链跑一遍才知道。
"""

from __future__ import annotations

import json
from pathlib import Path

from config import Settings
from diagram import load, svg_document
from inputs import roadmap_director as director
from inputs import roadmap_templates, roadmap_writer

_KEYED = Settings(llm_api_key="k")
_VISION = Settings(vlm_api_key="k", vlm_model="demo", vlm_base_url="https://example.com/v1")

#: 总监设计的骨架：两列两行 + 表头卡 + 参数框。文字全是占位。
_TEMPLATE_SPEC = {
    "title": "两阶段骨架",
    "subtitle": "准备 · 验证",
    "style": "paper-matrix-pill-chip",
    "columns": [
        {"title": "准备", "accent": "blue"},
        {"title": "验证", "accent": "green"},
    ],
    "rows": [
        {"title": "阶段一", "cells": [{"paragraphs": ["占位"]}, {"paragraphs": ["占位"]}],
         "note": {"title": "参数", "items": ["占位"]}},
        {"title": "阶段二", "cells": [{"paragraphs": ["占位"]}, {"paragraphs": ["占位"]}]},
    ],
    "panels": [{"title": "输入", "kind": "case", "bullets": ["占位"]}],
    "footer": {"left_title": "前提", "center": "结论", "right_title": "产出"},
}

#: writer 真正填进去的内容。列数 / 行数故意给少，验证约束真的生效。
_CONTENT = {
    "title": "改性沸石除氟",
    "columns": [{"title": "制备"}, {"title": "表征"}],
    "rows": [
        {"title": "负载", "cells": ["浸渍焙烧", "比表面积测定"]},
        {"title": "评价", "cells": ["吸附等温线", "重复性验证"]},
    ],
}


def _isolate(monkeypatch, tmp_path: Path) -> None:
    """把生成模板、catalog 都放进临时目录，测试不写仓库。"""
    monkeypatch.setattr(director, "_CATALOG", tmp_path / "catalog.json")
    monkeypatch.setattr(director, "_GENERATED", tmp_path / "generated")
    monkeypatch.setattr(director, "_ROOT", tmp_path)
    monkeypatch.setattr(director, "_PROJECT", tmp_path)
    monkeypatch.setattr(roadmap_templates, "_ROOT", tmp_path)
    (tmp_path / "catalog.json").write_text("[]", encoding="utf-8")


def test_ai_template_then_content_then_svg(monkeypatch, tmp_path) -> None:
    """文字通道全链路：设计骨架 → 压回骨架填内容 → 渲染出可交付的 SVG。"""
    _isolate(monkeypatch, tmp_path)
    replies = [
        {"reason": "两段并行流程用双列矩阵", "spec": _TEMPLATE_SPEC},
        _CONTENT,
    ]

    class _FakeClient:
        def __init__(self, settings=None):  # noqa: ANN001
            pass

        def chat_json(self, messages, schema):  # noqa: ANN001, ANN201
            return replies.pop(0)

    monkeypatch.setattr("llm.client.LLMClient", _FakeClient)

    decision = director.generate(text="制备后表征改性沸石", settings=_KEYED)
    assert decision.created_new
    assert len(decision.template.columns) == 2

    made = roadmap_writer.compose(
        "第一步 负载：浸渍焙烧\n第二步 评价：吸附等温线",
        settings=_KEYED,
        template=decision.template,
    )
    assert made.source == "llm"
    assert len(made.roadmap.columns) == len(decision.template.columns)
    assert len(made.roadmap.rows) == len(decision.template.rows)
    assert made.roadmap.style == decision.template.style
    assert made.roadmap.rows[0].note is not None, "模板的参数框不能在填内容时丢掉"

    svg = svg_document(made.roadmap)
    assert "<svg" in svg[:120]
    assert "改性沸石除氟" in svg
    assert "浸渍焙烧" in svg

    # 同一份骨架从 catalog 找回来，还能独立渲染（不是只在内存里活着）
    saved_id = decision.template_id
    assert saved_id in {item.id for item in roadmap_templates.list_templates()}
    reloaded = roadmap_templates.load_template(saved_id)
    assert reloaded.title == decision.template.title
    assert "<svg" in svg_document(reloaded)[:120]


def test_ai_template_then_draft_then_svg(monkeypatch, tmp_path) -> None:
    """草稿通道全链路：视觉模型设计骨架 → 视觉模型填内容 → 同一张图。"""
    _isolate(monkeypatch, tmp_path)
    replies = [
        {"reason": "草稿是两列并排", "spec": _TEMPLATE_SPEC},
        _CONTENT,
    ]
    monkeypatch.setattr(
        "inputs.vlm_reader.ask_json",
        lambda system, user_text, image_url, conf: replies.pop(0),
    )
    raw = (
        Path(__file__).resolve().parent.parent / "data" / "examples" / "assets" / "gel.png"
    ).read_bytes()

    decision = director.generate(image_url="data:image/png;base64,AA==", settings=_VISION)
    made = roadmap_writer.compose_from_image(raw, "实验草稿", settings=_VISION, template=decision.template)

    assert decision.created_new
    assert len(made.roadmap.columns) == 2
    svg = svg_document(made.roadmap)
    assert "改性沸石除氟" in svg
    assert "比表面积测定" in svg


def test_generated_template_file_is_valid_roadmap_json(monkeypatch, tmp_path) -> None:
    """存盘稿是普通 .roadmap.json：能被 diagram.load 直接读，也能手改复用。"""
    _isolate(monkeypatch, tmp_path)

    class _FakeClient:
        def __init__(self, settings=None):  # noqa: ANN001
            pass

        def chat_json(self, messages, schema):  # noqa: ANN001, ANN201
            return {"reason": "可直接复用", "spec": _TEMPLATE_SPEC}

    monkeypatch.setattr("llm.client.LLMClient", _FakeClient)
    decision = director.generate(text="两段流程", settings=_KEYED)

    target = tmp_path / "generated" / f"{decision.template_id}.roadmap.json"
    payload = json.loads(target.read_text(encoding="utf-8"))
    assert payload["title"] == _TEMPLATE_SPEC["title"]
    assert payload["style"] == _TEMPLATE_SPEC["style"]
    assert len(payload["rows"][0]["cells"]) == 2
    assert load(target).validate() is None
