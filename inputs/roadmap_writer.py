"""一句话 / 一段流程 / 一张草稿 → 技术路线图 spec（论文插图）。

对外契约::

    compose(text)                    -> Composed   # 文字
    compose_from_image(raw, name)    -> Composed   # 草稿图片（走 VLM）

**为什么是"生成一张图的数据"，而不是"生成一张图"**：路线图渲染器
（``diagram/svg.py``）已经能把 spec 画成论文级 SVG，缺的只是"把人的话变成
spec"这一步。所以这里只产出 ``Roadmap``，外观、折行、字号、纸张全交给渲染器 ——
换个版式不用改这里，换个说法也不用改渲染器。

**两条路，都要能出图**：

1. 配了 key → LLM 结构化输出 + ``Roadmap.validate()`` 把关，不合格把错误回喂重试一次；
2. 没配 key / 调不通 → 本地"骨架"兜底：把文字拆成有序步骤，排成单列流程图。

第 2 条不是敷衍。真实场景里"没配 key"和"网络断了"都会发生，那时**给一张能用的
图 + 一句实话**，比一句"LLM 不可用"有用得多；而且它保证这条链路永远有回归测试。
"""

from __future__ import annotations

import json
import logging
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from config import get_settings
from diagram.spec import Roadmap, SpecError, dumps

logger = logging.getLogger("inputs.roadmap_writer")

_PROMPT = Path(__file__).resolve().parent.parent / "llm" / "prompts" / "roadmap.md"

__all__ = ["Composed", "RoadmapWriterError", "compose", "compose_from_image"]


class RoadmapWriterError(Exception):
    """这一段文字 / 这张图排不成路线图（空输入、模型连续两次输出不合法…）。"""


@dataclass
class Composed:
    """一次生成的结果 + 它是怎么来的（界面要如实告诉用户）。"""

    roadmap: Roadmap
    source: str = "llm"          # llm / skeleton
    warning: str = ""
    #: AI 总监的选型结果（用户选固定模板时为空）
    template_name: str = ""
    template_reason: str = ""
    template_new: bool = False


# ---------------------------------------------------------------- 提示词


def _system_prompt() -> str:
    return _PROMPT.read_text(encoding="utf-8")


def _schema() -> dict[str, Any]:
    """给 ``chat_json`` 的 schema 提示。

    这是**提示**不是校验：真正的校验是 ``Roadmap.of`` + ``validate``（错误信息带位置，
    能直接回喂给模型）。这里只写"有哪些字段、什么类型"，省 token。
    """
    return {
        "type": "object",
        "required": ["title", "columns"],
        "properties": {
            "title": {"type": "string"},
            "subtitle": {"type": "string"},
            "footnote": {"type": "string"},
            "print_cm": {"type": "number"},
            "columns": {
                "type": "array",
                "minItems": 1,
                "maxItems": 4,
                "items": {
                    "type": "object",
                    "required": ["title"],
                    "properties": {
                        "title": {"type": "string"},
                        "subtitle": {"type": "string"},
                        "accent": {"enum": ["blue", "green", "orange", "purple", "gray"]},
                    },
                },
            },
            "rows": {
                "type": "array",
                "maxItems": 9,
                "items": {
                    "type": "object",
                    "required": ["title"],
                    "properties": {
                        "number": {"type": "integer"},
                        "title": {"type": "string"},
                        "subtitle": {"type": "string"},
                        "cells": {"type": "array", "items": {"type": ["object", "string", "null"]}},
                        "note": {"type": "object"},
                    },
                },
            },
            "panels": {"type": "array", "maxItems": 5, "items": {"type": "object"}},
            "footer": {"type": "object"},
        },
    }


def _messages(text: str, template: Roadmap | None = None) -> list[dict[str, str]]:
    system = _system_prompt()
    if template is not None:
        from inputs.roadmap_templates import prompt_hint  # noqa: PLC0415 - 按需加载

        system += "\n\n" + prompt_hint(template)
    return [
        {"role": "system", "content": system},
        {"role": "user", "content": f"把这段内容排成一张技术路线图：\n\n{text.strip()}"},
    ]


def _checked(payload: dict[str, Any]) -> tuple[Roadmap | None, list[str]]:
    """试一次严格校验：成功给 (Roadmap, [])，失败给 (None, [原因…])。

    不用模块级变量记错误：Streamlit 每个会话一个线程，全局状态会串台 ——
    A 用户的重试理由跑到 B 用户的提示词里，比报错难查得多。
    """
    try:
        roadmap = Roadmap.of(payload)
        roadmap.validate()
    except SpecError as exc:
        return None, [str(exc)]
    return roadmap, []


def _parse(payload: dict[str, Any], text: str, template: Roadmap | None = None) -> Roadmap:
    """模型输出 → Roadmap。给了模板就先压回骨架，再校验；失败回喂重试一次。"""
    if template is not None:
        from inputs.roadmap_templates import constrain  # noqa: PLC0415 - 按需加载

        payload = constrain(payload, template)
    roadmap, errors = _checked(payload)
    if roadmap is not None:
        return roadmap

    logger.info("路线图输出未通过校验（%d 条），回喂重试 1 次：%s", len(errors), errors[:3])
    retry = [
        *_messages(text, template),
        {"role": "assistant", "content": json.dumps(payload, ensure_ascii=False)[:4000]},
        {
            "role": "user",
            "content": "这份 JSON 有问题，请改正后重新输出**完整**的 JSON：\n"
            + "\n".join(f"- {e}" for e in errors),
        },
    ]
    retry_payload = _client().chat_json(retry, _schema())
    if template is not None:
        from inputs.roadmap_templates import constrain  # noqa: PLC0415

        retry_payload = constrain(retry_payload, template)
    roadmap, errors = _checked(retry_payload)
    if roadmap is None:
        raise RoadmapWriterError("模型两次给出的结构都不合法：" + "；".join(errors[:3]))
    return roadmap


def _client() -> Any:
    from llm.client import LLMClient  # noqa: PLC0415 - 没配 key 时不该在 import 期报错

    return LLMClient()


# ---------------------------------------------------------------- 本地骨架


#: "第一步" / "1." / "①" / "（1）" / "一、" —— 用户写流程时最常用的五种编号
_NUMBERED = re.compile(
    r"^\s*(?:第\s*[0-9一二三四五六七八九十]+\s*步[、.:：]?"
    r"|[0-9]{1,2}\s*[.、)）]"
    r"|[（(]\s*[0-9]{1,2}\s*[）)]"
    r"|[一二三四五六七八九十]{1,3}\s*[、.．)）])\s*"
)
_BULLET = re.compile(r"^\s*(?:[-*·•—–]|\u2022)\s*")
_PAREN = re.compile(r"[（(]([^）)]{2,24})[）)]")
#: 带单位的数字片段（`37℃` / `5000 rpm` / `16 h` / `0.5 mM` / `OD600 0.6`）。
#: 写流程的人顺手就把条件写在句子里，不一定加括号 —— 只认括号会漏掉一大半。
_PARAM_UNITS = (
    "℃", "°C", "rpm", "r/min", "h", "hr", "min", "sec", "s", "mL", "ml", "μL", "μl", "L",
    "mM", "μM", "nM", "mg", "g", "kg", "ng", "μg", "OD", "v/v", "w/v", "%", "×g", "g/L",
)
_DIGIT = re.compile(r"\d")


def _is_param(segment: str) -> bool:
    """这一段是不是"条件"（**以数字开头** + 带单位），而不是一句描述。

    必须卡"开头是数字"：不加这条，"诱导表达：加 IPTG 至 0.5 mM"整句都会被
    当成条件搬进参数框，正文就空了（踩过）。
    西文单位按词边界匹配，否则 "s" 会命中 "SDS-PAGE"、"g" 会命中 "PAGE"。
    """
    segment = segment.strip()
    if not segment or len(segment) > 20 or not _DIGIT.match(segment):
        return False
    for unit in _PARAM_UNITS:
        if unit.isascii():
            if re.search(rf"(?<![A-Za-z]){re.escape(unit)}(?![A-Za-z])", segment):
                return True
        elif unit in segment:
            return True
    return False
_SENTENCE_END = re.compile(r"(?<=[。；;！!？?])")


def _clean(line: str) -> str:
    return line.strip().strip("　").strip()


def _short(text: str, limit: int) -> str:
    text = text.strip()
    if len(text) <= limit:
        return text
    cut = text[:limit]
    for sep in ("，", "、", "；", "。", " "):
        head = cut.rsplit(sep, 1)[0]
        if len(head) >= limit * 0.5:
            return head
    return cut + "…"


def _name_and_body(plain: str) -> tuple[str, str]:
    """把一步拆成"动作名"和"说明"。

    两种常见写法都要认：`过夜培养：菌液 1:100 转接`（冒号）和
    `过夜培养，菌液 1:100 转接`（逗号）。只认逗号时，冒号那种写法会把
    "过夜培养：菌液"整串当成动作名 —— 图上左侧行首就是这么被撑爆的。
    """
    for sep in ("：", ":"):
        if sep in plain:
            head, _, tail = plain.partition(sep)
            if 0 < len(head.strip()) <= 12:
                return head.strip(), tail.strip()
    head, _, tail = plain.partition("，")
    if tail.strip():
        return head.strip(), tail.strip()
    return plain.strip(), ""


def _split_steps(text: str) -> tuple[str, list[tuple[str, list[str]]], str]:
    """把一段文字拆成 (标题, [(步骤名, [要点])], 脚注)。

    先认**有序列表**（编号 + 缩进要点），这是人写流程的默认样子；
    认不出来才按句号切句——那是"一段话讲完一件事"的写法。
    """
    lines = [_clean(line) for line in text.splitlines()]
    lines = [line for line in lines if line]
    if not lines:
        raise RoadmapWriterError("内容是空的：写一句话再来")

    title = ""
    if not _NUMBERED.match(lines[0]) and not _BULLET.match(lines[0]) and len(lines[0]) <= 30:
        title, lines = lines[0], lines[1:]

    footnote = ""
    if lines and (_clean(lines[-1]).startswith(("注：", "注:", "说明：", "说明:"))):
        footnote = _clean(lines[-1]).lstrip("注说明：: ")
        lines = lines[:-1]

    steps: list[tuple[str, list[str]]] = []
    for line in lines:
        if _NUMBERED.match(line) or _BULLET.match(line):
            body = _NUMBERED.sub("", _BULLET.sub("", line)).strip()
            if not body:
                continue
            # 编号行起新步骤；要点行挂到当前步骤下面
            if _BULLET.match(line) and steps and not _NUMBERED.match(line):
                steps[-1][1].append(body)
            else:
                steps.append((body, []))
        elif steps and len(line) < 24:
            steps[-1][1].append(line)  # 短句当成上一步的要点
        elif steps:
            steps.append((line, []))
        else:
            steps.append((line, []))

    if len(steps) <= 1:
        # 一段话：先按句号/分号切；一整句都不带标点时按逗号切。
        # 用户经常写"先…，然后…，最后…"这种一句到底的流程，只认句号会得到
        # 一整段挤在第一步里（图上就是一格 80 字，挤成一条）。
        body = "".join(lines)
        parts = [p.strip() for p in _SENTENCE_END.split(body) if p.strip()]
        if len(parts) <= 1 and len(body) > 40:
            parts = [p.strip() for p in re.split(r"[，,]", body) if p.strip()]
        if len(parts) <= 1 and title:
            steps = [(title, [body])]
            title = ""
        else:
            steps = [(p.rstrip("。；;，,"), []) for p in parts]

    return title or "技术路线图", steps, footnote


def _skeleton(text: str) -> Roadmap:
    """没有模型时的兜底：按句子顺序排一张单列流程图。

    它**不理解语义**（不会替你分阶段、也不会提炼），但顺序、要点、数字条件
    都能落到图上。图上会写明这是骨架稿（界面负责标注），别让人以为模型想过了。
    """
    title, steps, footnote = _split_steps(text)

    rows: list[dict[str, Any]] = []
    for index, (body, detail) in enumerate(steps[:9], start=1):
        params = [m.strip() for m in _PAREN.findall(body) if len(m.strip()) >= 2]
        plain = _PAREN.sub("", body).strip()
        # 句子里顺带写的条件（"37℃ 摇培至 OD600 0.6"）也挑出来，别留成正文
        kept: list[str] = []
        for segment in re.split(r"[，,]", plain):
            piece = segment.strip()
            if _is_param(piece) and piece not in params:
                params.append(piece)
            elif piece:
                kept.append(piece)
        # 全句都是条件（"5000 rpm 离心 10 min"）时不要把正文搬空：
        # 参数框是补充，正文才是这一步在做什么
        if kept:
            plain = "，".join(kept)
        # "做什么：怎么做" 是写流程最常用的句式（"过夜培养：菌液 1:100 转接"）。
        # 先认冒号；没有冒号才退到"第一个逗号前是动作，后面是条件"。
        name, rest = _name_and_body(plain)
        name = _short(name, 8) or f"第 {index} 步"

        cell: dict[str, Any] = {}
        bullets = [b for b in detail if b]
        if bullets:
            cell["bullets"] = [_short(b, 22) for b in bullets[:5]]
            cell["chips"] = [_short(b, 6) for b in bullets[:3] if len(b) <= 8]
        if rest:
            cell["paragraphs"] = [_short(rest, 42)]
        if not cell:
            cell["paragraphs"] = [_short(plain, 42)]
        row: dict[str, Any] = {"number": index, "title": name, "cells": [cell]}
        if params:
            row["note"] = {"title": "参数", "items": [_short(p, 22) for p in params[:4]]}
        rows.append(row)

    data: dict[str, Any] = {
        "title": _short(title, 24),
        "subtitle": "按句序排的骨架稿 · 配好模型后能识别阶段与通道",
        "columns": [{"title": "流程", "subtitle": "Steps", "accent": "blue"}],
        "rows": rows,
        "footnote": _short(footnote, 60) if footnote else "",
        "print_cm": 17,
    }
    try:
        roadmap = Roadmap.of(data)
        roadmap.validate()
    except SpecError as exc:
        raise RoadmapWriterError(f"这段文字排不成图：{exc}") from None
    return roadmap


# ---------------------------------------------------------------- 对外


def compose(
    text: str, *, settings: Any | None = None, template: Roadmap | None = None
) -> Composed:
    """一段文字 → 路线图。配了 key 走模型，没有就排骨架。

    ``template`` 不为空时按模板骨架出图：模型只填内容，排版由模板钉死。
    """
    text = (text or "").strip()
    if not text:
        raise RoadmapWriterError("先在输入框里写点东西：一个想法、一段流程，或一条方法描述")

    conf = settings or get_settings()
    if not conf.llm_ready:
        skeleton = _skeleton(text)
        if template is not None:
            from inputs.roadmap_templates import constrain  # noqa: PLC0415

            skeleton = Roadmap.of(constrain(json.loads(dumps(skeleton)), template))
        return Composed(
            roadmap=skeleton,
            source="skeleton",
            warning="没配置模型 key，这张图是按句子顺序排的骨架 —— 结构对不对要自己看一眼。"
            "（设置页填上 key 后重生成，会识别阶段与通道）",
        )

    try:
        payload = _client().chat_json(_messages(text, template), _schema())
        return Composed(roadmap=_parse(payload, text, template), source="llm")
    except RoadmapWriterError:
        raise
    except Exception as exc:  # noqa: BLE001 - 网络 / 超时 / 额度，一律降级但要说实话
        logger.warning("路线图生成走 LLM 失败，回落到骨架：%s", exc)
        fallback = _skeleton(text)
        if template is not None:
            from inputs.roadmap_templates import constrain  # noqa: PLC0415

            fallback = Roadmap.of(constrain(json.loads(dumps(fallback)), template))
        return Composed(
            roadmap=fallback,
            source="skeleton",
            warning=f"模型这次没调通（{type(exc).__name__}），下面这张是按句子顺序排的骨架。",
        )


def compose_from_image(
    raw: bytes,
    name: str = "草稿",
    *,
    settings: Any | None = None,
    template: Roadmap | None = None,
) -> Composed:
    """一张草稿照片 → 路线图（走 VLM）。

    草稿常见的是"手写的框图 / 分栏标题 / 几个阶段"，所以提示词和读流程图那套不同：
    这里要的是**结构**（几列、几行、每格写什么），不是精确的节点与边。
    """
    conf = settings or get_settings()
    if not conf.vlm_ready:
        raise RoadmapWriterError(
            "没配置 VLM（视觉模型）key：草稿图片这条通道用不了。"
            "可以先把草稿上的文字敲进输入框，走文字通道。"
        )

    from inputs.vlm_reader import VLMError, ask_json, encode_image_file  # noqa: PLC0415

    system = _system_prompt()
    if template is not None:
        from inputs.roadmap_templates import prompt_hint  # noqa: PLC0415

        system += "\n\n" + prompt_hint(template)
    system += (
        "\n\n这次给你的是一张**手写/白板草稿**。先读懂它的分栏与阶段，再按上面的契约输出 JSON。"
        "看不清的字不要猜，宁可留空。"
    )

    try:
        payload = ask_json(
            system,
            f"这是草稿「{name}」，把它排成技术路线图。",
            encode_image_file(raw, 1800),
            conf,
        )
    except VLMError as exc:
        raise RoadmapWriterError(f"读草稿失败：{exc}") from None

    return Composed(
        roadmap=_parse(payload, f"（草稿图片：{name}）", template), source="llm"
    )
