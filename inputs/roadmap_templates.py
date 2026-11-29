"""技术路线图模板库：把参考图变成可复用的版式骨架。

**为什么需要模板**：让视觉模型自由排版时，同一份草稿每次都会长出不同的列数、
行数和卡片位置——这正是"拼凑"的根源。模板把**结构**钉死（几列、几行、每格
放什么、什么外观），模型只负责往槽里填内容；渲染器保证版式永远一致。

模板就是一份普通的 ``.roadmap.json``（见 ``data/templates/``），用真实的占位
文字把骨架画出来，所以它同时是：生成约束、预览样例、以及用户手改的起点。
新增模板只要往目录里丢一个 JSON + 在 catalog.json 里登记，不用改代码。
"""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass, is_dataclass
from pathlib import Path
from typing import Any

from diagram.spec import Roadmap, load

__all__ = [
    "TemplateInfo",
    "constrain",
    "list_templates",
    "load_template",
    "prompt_hint",
]

_ROOT = Path(__file__).resolve().parent.parent / "data" / "templates"


@dataclass(frozen=True)
class TemplateInfo:
    """目录里登记的一条模板元信息。"""

    id: str
    name: str
    category: str
    description: str
    file: str
    suitable_for: str = ""


def list_templates() -> list[TemplateInfo]:
    """读 catalog.json。文件缺失 / 坏 JSON 时返回空列表，不让页面崩掉。

    **登记了但文件不在的条目会被跳过**：catalog 是随仓库走的，而它指向的骨架可能
    是本机生成的（`generated/` 不入库）、或被人手动删过。这种条目留着只会让用户
    在列表里选中它、点下去才报"文件不存在" —— 那是最难自查的一种失败：列表看起来
    有 7 套，实际只能用 6 套。宁可少列一条，也不要列一条点不动的。
    """
    try:
        raw = json.loads((_ROOT / "catalog.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    if not isinstance(raw, list):
        return []
    result: list[TemplateInfo] = []
    for item in raw:
        if not isinstance(item, dict):
            continue
        try:
            info = TemplateInfo(**item)
        except TypeError:
            # 手工编辑 catalog 时漏一个字段是常事：跳过坏条目，别让整页崩掉。
            continue
        if not (_ROOT / info.file).is_file():
            continue
        result.append(info)
    return result


def load_template(template_id: str) -> Roadmap:
    """按 id 读骨架。找不到时抛 ValueError，调用方要把原因显示给用户。"""
    for item in list_templates():
        if item.id == template_id:
            return load(_ROOT / item.file)
    raise ValueError(f"没有这个模板：{template_id}")


def prompt_hint(template: Roadmap) -> str:
    """给模型的硬约束说明（文字版）；只说结构，不替它写内容。"""
    lines = [
        "这次必须严格套用下面的模板骨架：**不要改列数、行数、每行的格数，也不要换外观**。",
        "你只替换文字内容；模板里的占位文字只是示例，不要照抄。",
        f"columns={len(template.columns)}："
        + " / ".join(c.title for c in template.columns),
        f"rows={len(template.rows)}："
        + " / ".join(r.title for r in template.rows),
        "每行的格数：" + "、".join(str(len(r.cells)) for r in template.rows),
        f"style={template.style}",
    ]
    if template.panels:
        lines.append(f"panels={len(template.panels)}：" + " / ".join(p.title for p in template.panels))
    if template.footer:
        lines.append("footer 要有左/中/右三段，别删。")
    return "\n".join(lines)


def _cell_dict(value: Any) -> dict[str, Any]:
    """Cell.of 允许字符串，但 overlay 要按字段合并，先统一成 dict。"""
    if isinstance(value, dict):
        return dict(value)
    if is_dataclass(value):
        # dataclass 的空格字段（steps=[] / branch=None）不能原样交给 Cell.of：
        # 它把"字段存在但为空"判成错误（"不画装置链就删掉这个字段"）。
        return {k: v for k, v in asdict(value).items() if v not in (None, [], "")}
    if value is None:
        return {}
    return {"paragraphs": [str(value)]}


def constrain(payload: dict[str, Any], template: Roadmap) -> dict[str, Any]:
    """把模型输出**压回模板骨架**：结构取模板，文字取模型。

    模型偶尔会自作主张多开一列、少给一行，或把 cells 写成字符串。这里按位置
    逐格 overlay：有内容就用模型的，缺的就留模板占位——宁可图里出现一个示例
    词，也不要少一格让读者以为内容丢了。
    """
    out: dict[str, Any] = dict(payload)
    out["style"] = template.style
    out["print_cm"] = template.print_cm or 17.0
    out["width"] = template.width
    out["footnote"] = str(payload.get("footnote") or template.footnote or "")

    # 列：数量 / 顺序 / 配色钉死，标题让模型改得更贴内容
    src_columns = payload.get("columns") if isinstance(payload.get("columns"), list) else []
    columns: list[dict[str, Any]] = []
    for i, col in enumerate(template.columns):
        given = _cell_dict(src_columns[i]) if i < len(src_columns) else {}
        columns.append({
            "title": str(given.get("title") or col.title),
            "subtitle": str(given.get("subtitle") or col.subtitle),
            "accent": col.accent,
        })
    out["columns"] = columns

    # 行：数量钉死；每格按模板列数补齐
    src_rows = payload.get("rows") if isinstance(payload.get("rows"), list) else []
    rows: list[dict[str, Any]] = []
    for i, row in enumerate(template.rows):
        given = _cell_dict(src_rows[i]) if i < len(src_rows) else {}
        src_cells = given.get("cells") if isinstance(given.get("cells"), list) else []
        cells: list[dict[str, Any]] = []
        for j, cell in enumerate(row.cells):
            fallback = _cell_dict(cell)
            overlay = _cell_dict(src_cells[j]) if j < len(src_cells) else {}
            merged = dict(fallback)
            for key in ("header", "paragraphs", "bullets", "chips", "steps", "branch", "image"):
                if key in overlay and overlay[key] not in (None, [], ""):
                    merged[key] = overlay[key]
            cells.append(merged)
        item: dict[str, Any] = {
            "number": i + 1,
            "title": str(given.get("title") or row.title),
            "subtitle": str(given.get("subtitle") or row.subtitle),
            "cells": cells,
        }
        note = given.get("note") or (_cell_dict(row.note) if row.note else None)
        if note:
            item["note"] = note
        rows.append(item)
    out["rows"] = rows

    # 表头卡：模板有就钉数量，没有就不强行加
    if template.panels:
        src_panels = payload.get("panels") if isinstance(payload.get("panels"), list) else []
        panels: list[dict[str, Any]] = []
        for i, panel in enumerate(template.panels):
            given = _cell_dict(src_panels[i]) if i < len(src_panels) else {}
            fallback = {
                "title": panel.title, "subtitle": panel.subtitle, "kind": panel.kind,
                "accent": panel.accent, "bullets": list(panel.bullets),
            }
            fallback.update({k: v for k, v in given.items() if v not in (None, [], "")})
            fallback["accent"] = panel.accent
            panels.append(fallback)
        out["panels"] = panels

    # 结论带：结构取模板，文案取模型
    if template.footer:
        given = _cell_dict(payload.get("footer"))
        fallback = {
            "left_title": template.footer.left_title,
            "left_bullets": list(template.footer.left_bullets),
            "center": template.footer.center,
            "right_title": template.footer.right_title,
            "right_bullets": list(template.footer.right_bullets),
            "accent": template.footer.accent,
        }
        fallback.update({k: v for k, v in given.items() if v not in (None, [], "")})
        fallback["accent"] = template.footer.accent
        out["footer"] = fallback
    return out
