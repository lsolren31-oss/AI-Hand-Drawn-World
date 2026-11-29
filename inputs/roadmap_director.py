"""AI 模板设计师：分析内容后**现场做一套新模板**，再按它出图。

**职责边界**：这里只设计"骨架"（几列、几行、卡片、分叉、配色），不写最终图里的
文字。内容填充仍由 ``roadmap_writer`` 负责，图片由 ``diagram/svg.py`` 按模板
渲染——同一份内容换模型重跑，版式由那次生成的模板决定，不会自己乱跳。

默认路径 ``generate()``：模型根据内容输出一份完整 spec，落盘进 ``generated/``
并登记 catalog，以后还能手动复用。模板库里的现成模板只是**参考样式**和手动备选。

``choose(mode="select")`` 保留旧行为（从库里挑一套），供明确指定的场景使用。
模型不可用 / 输出不合法时按关键词兜底选一套，保证链路永远有结果。
"""

from __future__ import annotations

import json
import logging
import re
import shutil
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

from config import get_settings
from diagram.spec import Roadmap, dumps
from inputs.roadmap_templates import TemplateInfo, list_templates, load_template

__all__ = ["AUTO", "Choice", "choose", "generate"]

logger = logging.getLogger("inputs.roadmap_director")

#: 下拉里的"自动"哨兵值（不是模板 id）
AUTO = "__auto__"

_PROJECT = Path(__file__).resolve().parent.parent
_ROOT = _PROJECT / "data" / "templates"
_GENERATED = _ROOT / "generated"
_CATALOG = _ROOT / "catalog.json"


@dataclass
class Choice:
    """一次选型结果。"""

    template: Roadmap
    template_id: str
    name: str
    reason: str
    created_new: bool = False


def _catalog_summary() -> str:
    return "\n".join(
        f"- {item.id}：{item.name}（{item.category}）{item.description}"
        for item in list_templates()
    )


_SYSTEM = """你是论文插图的版式总监。用户会给你一段内容或一张手写草稿，你要决定用哪套模板排版。

可选的模板：
{catalog}

输出严格 JSON，不要解释、不要 markdown 围栏：
{{
  "template_id": "现有模板的id，或 new",
  "reason": "一句话说明为什么选它（给最终用户看）",
  "spec": null
}}

如果**现有模板里没有合适的**，才把 template_id 填 "new"，并在 spec 里给出一份完整的技术路线图 JSON：
必须包含 title、columns（1~4 列，每列 title/accent）、rows（1~9 行，每行 title/cells），
可以包含 panels、footer、footnote、style（可选值：{styles}）。
cells 数量必须等于 columns 数量；cell 可以是带 paragraphs / bullets / chips / steps / branch 的对象，或 null。
``spec`` 只是骨架样例，文字用通用占位即可——真正的内容由另一个模块填写。

选择原则：叙事结构优先，不要按题材猜。并列践行用横向流程链，多通路 × 多阶段用矩阵机制图，
判定与分流用分支决策图，两条路线取舍用方案对比图，逐步留证用证据链图，人物场景说明用插画卡片图。
宁可选一套稍不贴合的现有模板，也不要动不动新建。
"""

#: 默认路径：不是"挑一套"，而是按这次内容**设计一套新模板**。
_CREATE_SYSTEM = """你是论文插图的版式设计师。用户给你一段内容或一张草稿，你要为它**现场设计一套新的技术路线图模板**。

下面这些是库里已有的模板，只作为版式参考，**不要直接照抄**：
{catalog}

输出严格 JSON，不要解释、不要 markdown 围栏：
{{
  "reason": "一句话说明你设计了什么骨架、为什么适合这份内容（给最终用户看）",
  "spec": {{
    "title": "模板标题（≤24字）",
    "subtitle": "四段短语用 · 分隔",
    "footnote": "一行收束链",
    "style": "从这些外观里选一个：{styles}",
    "columns": [{{"title": "≤8字", "subtitle": "英文", "accent": "blue|green|orange|purple|gray"}}],
    "rows": [{{"title": "阶段名", "subtitle": "英文", "cells": [{{"paragraphs": ["占位"]}}]}}],
    "panels": [{{"title": "表头卡", "kind": "case|list", "accent": "blue", "bullets": ["占位"]}}],
    "footer": {{"left_title": "前提", "left_bullets": ["占位"], "center": "核心",
                "right_title": "产出", "right_bullets": ["占位"], "accent": "purple"}}
  }}
}}

硬约束：
1. columns 1~4 列，rows 1~9 行；每行的 cells 数量必须等于 columns 数量。
2. cell 可以是 {{"header":..., "paragraphs":[...], "bullets":[...], "chips":[...],
   "steps":[{{"icon":"tube","label":"占位"}}], "branch":{{"question":"...","yes":"...","no":"..."}},
   "image":{{"path":"assets/patient.png","width":0.9}}}} 或 null；一个 cell 不必填满所有字段。
3. **文字用通用占位**（如"阶段一""关键指标"），不要照抄用户原文——另一个模块会填真正的内容。
4. 信息要充实：至少要有表头卡或脚注链，超过 3 行时给关键行加 `note`（参数框）。
5. 版式要贴合叙事结构：并列阶段用多列，逐步留证用单列+参数框，分叉用 branch，对比用两列。
6. 相邻列 accent 不要相同。可用图标名：tube, flask, beaker, centrifuge, shaker, incubator,
   filter, column, spectro, graph_bar, cycle, computer, balance, vortex, timer。
"""


def _styles() -> str:
    from diagram.theme import LOOKS

    return " / ".join(sorted({look.name for look in LOOKS}))


def _schema() -> dict[str, Any]:
    return {
        "type": "object",
        "required": ["template_id", "reason"],
        "properties": {
            "template_id": {"type": "string"},
            "reason": {"type": "string"},
            "spec": {"type": ["object", "null"]},
        },
    }


def _create_schema() -> dict[str, Any]:
    return {
        "type": "object",
        "required": ["reason", "spec"],
        "properties": {
            "reason": {"type": "string"},
            "spec": {"type": "object"},
        },
    }


def _fallback(
    text: str, image_reason: bool = False, hint: str = "没配置模型"
) -> Choice:
    """模型不可用 / 输出不合法时用关键词选一套；这是保底，不假装做了智能分析。

    ``hint`` 会说清究竟是没配 key、调用失败还是输出不合法——界面横幅会原样
    展示给用户，把这三种情况都说成"无模型可用"是在误导。
    """
    body = text or ""
    rules = (
        (r"对比| versus |vs\.|取舍|方案[AB]|优劣", "compare_vs"),
        (r"诊断|判断|是否|鉴别|决策|分流", "branch_decision"),
        (r"通路|机制|信号|微环境|多智能体|群落", "matrix_mechanism"),
        (r"证据|筛选|溯源|留证|菌落|可追溯", "evidence_chain"),
        (r"人物|患者|医生|场景|科普", "illustrated_cards"),
        (r"链路|流程|步骤|工艺|模块", "linear_pipeline"),
    )
    template_id = next(
        (tid for pattern, tid in rules if re.search(pattern, body, re.IGNORECASE)),
        "linear_pipeline",
    )
    try:
        template = load_template(template_id)
    except ValueError:
        first = next(iter(list_templates()), None)
        if first is None:
            raise RuntimeError("模板库是空的，连兜底模板都没有") from None
        template, template_id = load_template(first.id), first.id
    why = f"{hint}，按内容关键词选了" if image_reason or body else "无内容描述，使用默认"
    return Choice(template, template_id, template.title, f"{why}「{template.title}」。")


def _localize_images(template: Roadmap, prefix: str = "") -> None:
    """把模型写的图片路径搬进生成模板自己的目录，避免重载后图断了。

    模型爱写 ``assets/xxx.png``（相对项目根），甚至直接写绝对路径；但模板从
    ``generated/`` 加载时 ``base_dir`` 是那个目录——不搬就会被判成"贴图找不到文件"。
    文件名加模板 id 前缀：两次生成都写 ``figure.png`` 时不能让后一次盖掉前一张图的贴图。
    找不到源文件的路径保持原样，交给后面的 ``validate()`` 报错回退。
    """
    for row in template.rows:
        for cell in row.cells:
            if not (cell and cell.image):
                continue
            path = Path(cell.image.path)
            candidates = (
                (path,)
                if path.is_absolute()
                else (_ROOT / path, _PROJECT / path, _GENERATED / path)
            )
            for candidate in candidates:
                if not candidate.is_file():
                    continue
                target_dir = _GENERATED / "assets"
                target_dir.mkdir(parents=True, exist_ok=True)
                target = target_dir / f"{prefix}_{path.name}" if prefix else target_dir / path.name
                if candidate.resolve() != target.resolve():
                    shutil.copy2(candidate, target)
                cell.image.path = target.relative_to(_GENERATED).as_posix()
                break


def _normalize_note(note: Any) -> dict[str, Any] | None:
    """把模型写的 note 归一成 ``{title, items:[...]}``；空 note 直接删掉。"""
    if note is None:
        return None
    if isinstance(note, str):
        text = note.strip()
        return {"title": "参数", "items": [text]} if text else None
    if not isinstance(note, dict):
        return None
    raw = note.get("items")
    if isinstance(raw, str):
        items = [raw.strip()] if raw.strip() else []
    elif isinstance(raw, list):
        items = [str(x).strip() for x in raw if str(x).strip()]
    else:
        items = []
    if not items:
        return None
    return {**note, "items": items[:6]}


def _normalize_spec(spec: dict[str, Any]) -> tuple[dict[str, Any], list[str]]:
    """把模型常见的"超尺寸"骨架收敛到渲染器能画的范围内。

    真模型实测会给 5 列（提示词写了 1~4 列，它照给 5 列）。模板里的文字本来
    就是占位，砍掉第 5 列不丢用户内容；直接拒绝则会退回一套通用模板，白白
    丢掉模型对叙事结构的设计。缺格补占位同理——宁可多一个"占位"框，也不要
    整行塌掉。语义错误（列标题为空、style 不认识等）仍交给 ``validate()`` 严格拒绝。
    """
    out = dict(spec)
    notes: list[str] = []
    columns = out.get("columns")
    if not isinstance(columns, list) or not columns:
        return out, notes
    if len(columns) > 4:
        out["columns"] = columns[:4]
        notes.append(f"列数从 {len(columns)} 收敛到 4")
    width = len(out["columns"])

    rows = out.get("rows")
    if isinstance(rows, list) and rows:
        if len(rows) > 9:
            out["rows"] = rows[:9]
            notes.append(f"行数从 {len(rows)} 收敛到 9")
        fixed: list[Any] = []
        for row in out["rows"]:
            if not isinstance(row, dict):
                fixed.append(row)
                continue
            raw_cells = row.get("cells")
            if not isinstance(raw_cells, list):
                fixed.append(row)
                continue
            # 模型爱把参数框写进 cell（"note": "80V浓缩胶\n120V分离胶"），
            # Cell.of 会安静地忽略这个未知字段——先提出来，再挂到行级 note。
            cell_notes: list[str] = []
            cells: list[Any] = []
            for cell in raw_cells[:width]:
                if isinstance(cell, dict) and "note" in cell:
                    inline = _normalize_note(cell["note"])
                    if inline:
                        cell_notes.extend(inline["items"])
                    cell = {k: v for k, v in cell.items() if k != "note"}
                cells.append(cell)
            cells.extend({"paragraphs": ["占位"]} for _ in range(width - len(cells)))

            note = _normalize_note(row.get("note"))
            if note is None and cell_notes:
                note = {"title": "参数", "items": cell_notes[:6]}
            item = {**row, "cells": cells}
            if note is None:
                item.pop("note", None)
            else:
                item["note"] = note
            fixed.append(item)
        out["rows"] = fixed
    return out, notes


def _atomic_write(path: Path, text: str) -> None:
    """同目录临时文件 + 替换：写一半断电也不会留下半份 catalog / 模板。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{uuid4().hex[:6]}.tmp")
    try:
        tmp.write_text(text, encoding="utf-8")
        tmp.replace(path)
    finally:
        tmp.unlink(missing_ok=True)


def _unique_name(title: str, catalog: list[dict[str, Any]]) -> str:
    """新模板的名字不能和库里已有的撞：下拉里两项一模一样，用户没法选。

    同名内容生成两次是常态（改一句话重跑一次），所以按序加 ``~2 / ~3`` 后缀，
    前缀留 8 字给 ``~99`` 也放得下，不会被 12 字上限截掉区分位。
    """
    base = (title or "AI 模板")[:10]
    taken = {item.get("name") for item in catalog if isinstance(item, dict)}
    if base not in taken:
        return base
    n = 2
    while f"{base[:8]}~{n}" in taken:
        n += 1
    return f"{base[:8]}~{n}"


def _save_generated(spec: dict[str, Any], reason: str) -> Choice:
    """模型新建的骨架落盘 + 登记 catalog。任何一步失败都抛，由调用方兜底。"""
    template = Roadmap.of(spec)
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    template_id = f"ai_{stamp}_{uuid4().hex[:4]}"
    # 先搬图再校验：图片路径按"相对项目根"写是模型最常见的写法，直接按
    # generated/ 校验会把合法 spec 误判成断图（踩过）。搬完再按最终位置校验。
    _localize_images(template, prefix=template_id)
    template.base_dir = str(_GENERATED)
    template.validate()

    # catalog 损坏时不能假装它是空库然后覆盖——那会静默丢掉用户所有模板。
    try:
        catalog = json.loads(_CATALOG.read_text(encoding="utf-8"))
        if not isinstance(catalog, list):
            raise ValueError("catalog.json 顶层不是数组")
    except FileNotFoundError:
        catalog = []
    except (OSError, ValueError) as exc:
        raise RuntimeError(f"模板登记表损坏，拒绝覆盖：{exc}") from exc

    target = _GENERATED / f"{template_id}.roadmap.json"

    catalog = [item for item in catalog if isinstance(item, dict) and item.get("id") != template_id]
    name = _unique_name(template.title, catalog)
    catalog.append({
        "id": template_id,
        "name": name,
        "category": "AI 生成",
        "description": (reason or "AI 新建的模板")[:80],
        "file": f"generated/{template_id}.roadmap.json",
        "suitable_for": "本次内容专用",
    })
    try:
        _atomic_write(target, dumps(template))
        _atomic_write(_CATALOG, json.dumps(catalog, ensure_ascii=False, indent=2) + "\n")
    except OSError:
        # 登记失败就撤销骨架文件：宁可没有新模板，也不要留一份目录里查不到的孤儿。
        target.unlink(missing_ok=True)
        raise
    return Choice(template, template_id, name, reason or "AI 新建了一套模板。", True)


def generate(
    *,
    text: str = "",
    image_url: str | None = None,
    settings: Any | None = None,
) -> Choice:
    """默认路径：分析内容后**做一套新模板**并登记，返回它。"""
    conf = settings or get_settings()
    system = _CREATE_SYSTEM.format(catalog=_catalog_summary(), styles=_styles())
    user_text = (
        "请为下面这段内容设计一套新的技术路线图模板：\n\n" + text.strip()
        if text.strip()
        else "请根据这张草稿设计一套新的技术路线图模板。"
    )

    try:
        if image_url:
            from inputs.vlm_reader import ask_json  # noqa: PLC0415

            data = ask_json(system, user_text, image_url, conf)
        elif conf.llm_ready:
            from llm.client import LLMClient  # noqa: PLC0415

            data = LLMClient(settings=conf).chat_json(
                [{"role": "system", "content": system}, {"role": "user", "content": user_text}],
                _create_schema(),
            )
        else:
            return _fallback(text, image_reason=bool(image_url))
    except Exception as exc:  # noqa: BLE001 - 模型不可用不能挡住出图
        logger.warning("AI 做模板调用失败，改用现成模板：%s", exc, exc_info=True)
        return _fallback(text, image_reason=bool(image_url), hint="模型这次没调通")

    if not isinstance(data, dict):
        # 模型偶尔返回 null / 数组 / 一段解释文字；不能让它炸在 .get() 上。
        logger.warning("AI 做模板返回了 %s，不是对象", type(data).__name__)
        return _fallback(text, image_reason=bool(image_url), hint="模型返回的内容不合法")
    spec = data.get("spec") if isinstance(data.get("spec"), dict) else None
    if spec is None and "columns" in data:
        spec = data  # 模型偷懒直接给了整份 spec，也接受
    if spec is None:
        logger.warning("AI 做模板没给 spec：%s", list(data)[:8])
        return _fallback(text, image_reason=bool(image_url), hint="模型没给出骨架")

    spec, fixes = _normalize_spec(spec)
    reason = str(data.get("reason") or "").strip()[:160]
    if fixes:
        reason += "（" + "；".join(fixes) + "）"
    try:
        return _save_generated(spec, reason)
    except Exception as exc:  # noqa: BLE001 - spec 不合法就退回现有模板
        logger.warning("AI 做模板给出的骨架不合法，改用现成模板：%s", exc)
        return _fallback(
            text, image_reason=bool(image_url), hint="模型给的骨架不合法"
        )


def choose(
    *,
    text: str = "",
    image_url: str | None = None,
    settings: Any | None = None,
    mode: str = "generate",
) -> Choice:
    """分析内容后出骨架。默认 ``generate``（做新模板）；``select`` 为从库里挑。"""
    if mode == "generate":
        return generate(text=text, image_url=image_url, settings=settings)
    conf = settings or get_settings()
    system = _SYSTEM.format(catalog=_catalog_summary(), styles=_styles())
    user_text = (
        "请根据下面这段内容选模板或新建模板：\n\n" + text.strip()
        if text.strip()
        else "请根据这张草稿的叙事结构选模板或新建模板。"
    )

    try:
        if image_url:
            from inputs.vlm_reader import ask_json  # noqa: PLC0415

            data = ask_json(system, user_text, image_url, conf)
        elif conf.llm_ready:
            from llm.client import LLMClient  # noqa: PLC0415

            data = LLMClient(settings=conf).chat_json(
                [
                    {"role": "system", "content": system},
                    {"role": "user", "content": user_text},
                ],
                _schema(),
            )
        else:
            return _fallback(text, image_reason=bool(image_url))
    except Exception as exc:  # noqa: BLE001 - 模型不可用不能挡住出图
        logger.warning("选型调用失败，改用关键词兜底：%s", exc, exc_info=True)
        return _fallback(text, image_reason=bool(image_url), hint="模型这次没调通")

    if not isinstance(data, dict):
        return _fallback(text, image_reason=bool(image_url), hint="模型返回的内容不合法")
    template_id = str(data.get("template_id") or "").strip()
    reason = str(data.get("reason") or "").strip()
    spec = data.get("spec")

    if template_id == "new" and isinstance(spec, dict):
        spec, fixes = _normalize_spec(spec)
        if fixes:
            reason += ("；" if reason else "") + "（" + "；".join(fixes) + "）"
        try:
            return _save_generated(spec, reason)
        except Exception as exc:  # noqa: BLE001 - 新 spec 不合法就退回现有模板
            logger.warning("选型给出的新骨架不合法，改用现成模板：%s", exc)
            return _fallback(text, image_reason=bool(image_url), hint="模型给的骨架不合法")

    known: dict[str, TemplateInfo] = {item.id: item for item in list_templates()}
    if template_id in known:
        template = load_template(template_id)
        return Choice(template, template_id, known[template_id].name, reason or f"选用「{template.title}」。")
    return _fallback(text, image_reason=bool(image_url), hint="模型没选中任何模板")
