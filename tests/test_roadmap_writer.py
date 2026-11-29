"""文字 / 草稿 → 技术路线图：只测"话变成 spec"这一层。

渲染器那边（``tests/test_diagram.py``）已经保证"spec 能画好"，所以这里只关心三件事：

1. **没有模型也要能出图**（骨架路径）——这条是离线可演示的底线；
2. **模型输出不合格时不能把坏 JSON 直接喂给渲染器**，要校验 + 回喂重试一次；
3. **降级要说话**：走骨架时 ``Composed.warning`` 必须有内容，界面靠它告诉用户
   "这不是模型排的"。静默降级比报错更糟——用户会以为 AI 理解了。
"""

from __future__ import annotations

import pytest

from config import Settings
from diagram import svg_document
from inputs.roadmap_writer import Composed, RoadmapWriterError, compose

OFFLINE = Settings(llm_api_key="")
ONLINE = Settings(llm_api_key="sk-test", llm_model="gpt-4o-mini", llm_max_retries=1)

OUTLINE = """蛋白表达纯化
第一步、过夜培养：菌液 1:100 转接，37℃ 摇培至 OD600 0.6
第二步、诱导表达：加 IPTG 至 0.5 mM（16℃）
第三步、收菌破碎：5000 rpm 离心 10 分钟
第四步、验证：SDS-PAGE 跑胶
"""

PROSE = (
    "先把草图拍照上传，系统按笔画把节点切出来，再按拓扑重排成一张有序的流程图，"
    "然后补全缺失的判断边，最后生成代码并跑一遍。"
)


def _good_payload() -> dict:
    return {
        "title": "模型排出来的图",
        "subtitle": "解析 · 归一 · 生成",
        "columns": [{"title": "通道", "accent": "blue"}],
        "rows": [
            {"number": 1, "title": "解析", "cells": [{"paragraphs": ["切出节点与边。"]}]},
            {"number": 2, "title": "生成", "cells": [{"paragraphs": ["出可执行程序。"]}]},
        ],
    }


class _FakeClient:
    """假的 LLM 客户端：按顺序把预置的返回值吐出来，并记下被调了几次。"""

    def __init__(self, *replies):
        self.replies = list(replies)
        self.calls = 0

    def chat_json(self, messages, schema=None, *, timeout=None):
        self.calls += 1
        reply = self.replies.pop(0)
        if isinstance(reply, Exception):
            raise reply
        return reply


# ---------------------------------------------------------------- 骨架（无 key）


def test_without_a_key_it_still_produces_a_figure() -> None:
    """没配 key 不是错误 —— 给一张按句序排的骨架图，并**如实标注**。"""
    made = compose(OUTLINE, settings=OFFLINE)

    assert isinstance(made, Composed)
    assert made.source == "skeleton"
    assert made.warning, "降级必须说明，否则用户以为模型理解了这段话"
    assert len(made.roadmap.rows) == 4
    assert made.roadmap.title == "蛋白表达纯化"


def test_skeleton_keeps_numbers_in_a_note() -> None:
    """括号里的数字是"这一步的条件"，要进右侧参数框，不能混在正文里。"""
    made = compose(OUTLINE, settings=OFFLINE)
    notes = [row.note.items for row in made.roadmap.rows if row.note]
    flat = " ".join(item for items in notes for item in items)

    assert "37℃" in flat and "OD600 0.6" in flat
    # 正文里不该再留一份（留了图上会重复一遍）
    body = " ".join(
        paragraph for row in made.roadmap.rows for cell in row.cells for paragraph in cell.paragraphs
    )
    assert "37℃" not in body


def test_skeleton_splits_a_prose_paragraph_into_steps() -> None:
    """一段话没有编号时按句号切 —— 总比"整段塞进第一步"有用。"""
    made = compose(PROSE, settings=OFFLINE)
    assert len(made.roadmap.rows) >= 2
    assert all(len(cell.paragraphs) <= 2 for row in made.roadmap.rows for cell in row.cells)


def test_skeleton_rows_stay_within_the_layout_limit() -> None:
    """超过 9 步要截断：渲染器一行一列最多 9 行（再多 A4 放不下）。"""
    text = "\n".join(f"{i}. 第{i}步要做的事情说明" for i in range(1, 15))
    made = compose(text, settings=OFFLINE)
    assert len(made.roadmap.rows) == 9


def test_skeleton_figure_actually_renders() -> None:
    """骨架稿必须能过渲染器 —— 这条是"离线也能演示"的最后一道保证。"""
    made = compose(OUTLINE, settings=OFFLINE)
    svg = svg_document(made.roadmap)
    assert svg.startswith("<svg") or svg.startswith("<?xml")
    assert "蛋白表达纯化" in svg


def test_empty_text_is_refused_with_a_reason() -> None:
    with pytest.raises(RoadmapWriterError, match="写点东西"):
        compose("   \n  ", settings=OFFLINE)


# ---------------------------------------------------------------- 有 key


def test_llm_payload_becomes_the_roadmap(monkeypatch) -> None:
    client = _FakeClient(_good_payload())
    monkeypatch.setattr("inputs.roadmap_writer._client", lambda: client)

    made = compose("随便说点什么", settings=ONLINE)

    assert made.source == "llm" and client.calls == 1
    assert made.roadmap.title == "模型排出来的图"
    assert [row.title for row in made.roadmap.rows] == ["解析", "生成"]


def test_invalid_payload_is_sent_back_once(monkeypatch) -> None:
    """第一次给的 JSON 少列 / 空行 → 带着错误回喂，第二次收下。

    不许"两份都不合格就把第一份硬塞进去"：那会把一张空图当成生成成功。
    """
    broken = {"title": "", "columns": []}  # title 空 + 没有列，validate 必挂
    client = _FakeClient(broken, _good_payload())
    monkeypatch.setattr("inputs.roadmap_writer._client", lambda: client)

    made = compose("随便说点什么", settings=ONLINE)

    assert client.calls == 2
    assert made.roadmap.title == "模型排出来的图"


def test_two_bad_payloads_raise_instead_of_drawing_junk(monkeypatch) -> None:
    client = _FakeClient({"title": ""}, {"title": ""})
    monkeypatch.setattr("inputs.roadmap_writer._client", lambda: client)

    with pytest.raises(RoadmapWriterError, match="不合法"):
        compose("随便说点什么", settings=ONLINE)


def test_network_failure_falls_back_and_says_so(monkeypatch) -> None:
    """调不通不能让人对着空白页：回落骨架 + 一句实话。"""
    client = _FakeClient(TimeoutError("read timeout"))
    monkeypatch.setattr("inputs.roadmap_writer._client", lambda: client)

    made = compose(OUTLINE, settings=ONLINE)

    assert made.source == "skeleton"
    assert "没调通" in made.warning
