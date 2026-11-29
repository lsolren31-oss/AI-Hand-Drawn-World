"""活体冒烟：真模型能不能按新提示词做出一份合法模板。

默认跳过。跑法::

    E2E_LLM=1 pytest tests/test_roadmap_live.py -q

它守的不是"版式好不好看"（那是评审的事），而是**契约有没有断**：
模型换了、提示词改坏了、结构化输出字段改名了，离线假模型用例照样绿，
只有这里能发现。生成的模板写进临时目录，不污染用户的模板库。
"""

from __future__ import annotations

import dataclasses
import os
from pathlib import Path

import pytest

from config import get_settings
from diagram import load
from inputs import roadmap_director as director

pytestmark = [
    pytest.mark.live_llm,
    pytest.mark.skipif(
        os.getenv("E2E_LLM") != "1",
        reason="活体模型用例：设 E2E_LLM=1 才跑（要联网、要 key、慢）",
    ),
]

_DRAFT = (
    "改性沸石除氟技术路线\n"
    "第一步 制备：负载改性，浸渍焙烧\n"
    "第二步 表征：XRD、比表面积测定\n"
    "第三步 评价：吸附等温线，重复性验证\n"
    "注：比较三种改性剂的去除率"
)


def _smoke_settings():
    """冒烟给足超时：kimi-k3 默认 60s 会 ReadTimeout，那是环境不是契约问题。"""
    conf = get_settings()
    return dataclasses.replace(
        conf,
        llm_timeout=max(conf.llm_timeout, 180),
        vlm_timeout=max(conf.vlm_timeout, 180),
    )


def _isolate(monkeypatch, tmp_path: Path) -> None:
    monkeypatch.setattr(director, "_CATALOG", tmp_path / "catalog.json")
    monkeypatch.setattr(director, "_GENERATED", tmp_path / "generated")
    monkeypatch.setattr(director, "_ROOT", tmp_path)
    monkeypatch.setattr(director, "_PROJECT", tmp_path)
    (tmp_path / "catalog.json").write_text("[]", encoding="utf-8")


def _assert_usable(decision: director.Choice) -> None:
    assert decision.created_new, f"真模型没产出新模板：{decision.reason}"
    assert 1 <= len(decision.template.columns) <= 4
    assert 1 <= len(decision.template.rows) <= 9
    for row in decision.template.rows:
        assert len(row.cells) == len(decision.template.columns)
    assert decision.template_id.startswith("ai_")


def test_live_llm_designs_a_valid_template(monkeypatch, tmp_path) -> None:
    raw_settings = get_settings()
    if not raw_settings.llm_ready:
        pytest.skip("没配 LLM key")
    settings = _smoke_settings()
    _isolate(monkeypatch, tmp_path)

    decision = director.generate(text=_DRAFT, settings=settings)
    _assert_usable(decision)

    saved = tmp_path / "generated" / f"{decision.template_id}.roadmap.json"
    assert saved.is_file()
    assert load(saved).title == decision.template.title


def test_live_vlm_designs_a_template_from_draft(monkeypatch, tmp_path) -> None:
    raw_settings = get_settings()
    if not raw_settings.vlm_ready:
        pytest.skip("没配 VLM key")
    settings = _smoke_settings()
    _isolate(monkeypatch, tmp_path)
    raw = (
        Path(__file__).resolve().parent.parent / "data" / "examples" / "assets" / "gel.png"
    ).read_bytes()
    from inputs.vlm_reader import encode_image_file  # noqa: PLC0415

    decision = director.generate(
        image_url=encode_image_file(raw, 900), settings=settings
    )
    _assert_usable(decision)
