"""技术路线图的数据模型（spec）。

## 为什么是"数据 → 图"，不是"在代码里画"

论文插图会改：换一个病例、加一列智能体、把某个框挪到下一行。If 这些改动要改
Python 代码，那这张图就只能在开发者的机器上维护。所以内容全部进 JSON / dict，
渲染器只认结构。同一个 spec 出 SVG（投稿用）与 HTML（预览用）。

## 结构（与参考版式一一对应）

```
┌ title / subtitle ───────────────────────────────────────────┐
│ [面板1] [面板2] [面板3] [面板4] [面板5]        ← header 条  │
│ ┌──┬────────────┬────────────┬────────────┐                │
│ │① │  cell      │  cell      │  cell      │  ← row 1       │
│ │② │  cell      │  cell      │  cell      │                │
│ │③ │  cell      │  cell      │  cell      │                │
│ └──┴────────────┴────────────┴────────────┘                │
│ [左结论] → [最终结论] → [右方案]              ← footer 带   │
│ 一条通栏小字（多轮对话 → … → 最优决策）                      │
└─────────────────────────────────────────────────────────────┘
```

``rows[].cells`` 与 ``columns`` 按**下标对齐**：第 i 个 cell 落在第 i 列。
允许 ``None``（该行该列空着），这样"只有两列有内容"的行不用硬塞占位文本。

## 校验原则

读不懂就报错，并指出**是第几行第几列的哪个字段**。图上少一个字不会崩，
但"标题填到 subtitle 里"这类错位会安静地印进论文，改起来比报错贵得多。
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from diagram.palette import ACCENTS

__all__ = [
    "Branch",
    "Cell",
    "Column",
    "Figure",
    "Footer",
    "Note",
    "Panel",
    "Roadmap",
    "Row",
    "Step",
    "dumps",
    "load",
    "save",
]


class SpecError(ValueError):
    """spec 不合法。message 里带位置（第几行第几列）与期望，不用人猜。"""


@dataclass
class Panel:
    """表头条上的一张卡（"影像科智能体"这种）。

    ``kind`` 决定卡片画法：

    - ``agent``：彩色药丸表头 + 一段说明 + 底部 chips（参考图里的三个智能体）；
    - ``case``：标题条 + 要点列表（参考图最左的"复杂病例"）；
    - ``list``：标题条 + 多行条目（参考图最右的"知识库与指南"）。
    """

    title: str
    accent: str = "blue"
    subtitle: str = ""
    bullets: list[str] = field(default_factory=list)
    chips: list[str] = field(default_factory=list)
    kind: str = "agent"
    weight: float = 1.0
    icon: str = ""

    @classmethod
    def of(cls, data: dict[str, Any], index: int) -> Panel:
        _require(data, ("title",), f"panels[{index}]")
        kind = str(data.get("kind", "agent"))
        if kind not in ("agent", "case", "list"):
            raise SpecError(f"panels[{index}].kind={kind!r} 不认识；只能是 agent / case / list")
        weight = float(data.get("weight", 1.0))
        if weight <= 0:
            raise SpecError(f"panels[{index}].weight 必须为正数（现在 {weight}）")
        return cls(
            title=str(data["title"]),
            accent=str(data.get("accent", "blue")),
            subtitle=str(data.get("subtitle", "")),
            bullets=[str(x) for x in data.get("bullets", [])],
            chips=[str(x) for x in data.get("chips", [])],
            kind=kind,
            weight=weight,
            icon=str(data.get("icon", "")),
        )


@dataclass
class Column:
    """主体区的一列（一个"角色/通道"）。"""

    title: str
    accent: str = "blue"
    subtitle: str = ""

    @classmethod
    def of(cls, data: dict[str, Any], index: int) -> Column:
        _require(data, ("title",), f"columns[{index}]")
        return cls(
            title=str(data["title"]),
            accent=str(data.get("accent", "blue")),
            subtitle=str(data.get("subtitle", "")),
        )


@dataclass
class Step:
    """装置链里的一环：一个图标 + 一句说明。

    这是"实验方法流程图"的核心零件 —— 参考图里每一行都是 4~7 个这种小图连起来，
    中间用小箭头串。原来只有 ``paragraphs``，画出来是纯文字表格；加上它以后
    同一份 spec 才能既当"矩阵图"又当"protocol 图"。
    """

    icon: str = ""
    label: str = ""
    sub: str = ""

    @classmethod
    def of(cls, data: dict[str, Any] | str, where: str) -> Step:
        if isinstance(data, str):
            return cls(label=data)
        if not isinstance(data, dict):
            raise SpecError(f"{where} 必须是对象或字符串（现在 {type(data).__name__}）")
        step = cls(
            icon=str(data.get("icon", "")),
            label=str(data.get("label", "")),
            sub=str(data.get("sub", "")),
        )
        if not (step.icon or step.label):
            raise SpecError(f"{where} 至少要给 icon 或 label（两个都空就等于一个看不见的空位）")
        return step


@dataclass
class Branch:
    """行内分叉：一个判断 + 两条去向（是 / 否）。

    参考图第 5 步"可溶性?"就是这么画的：主链走到一半岔开，一边继续往下做，
    一边走包涵体复性。只用一根箭头表达不了这件事，所以单独给一个字段。
    """

    question: str
    yes: str = ""
    no: str = ""

    @classmethod
    def of(cls, data: dict[str, Any], where: str) -> Branch:
        if not isinstance(data, dict):
            raise SpecError(f"{where} 必须是对象（现在 {type(data).__name__}）")
        question = str(data.get("question", "")).strip()
        if not question:
            raise SpecError(f"{where}.question 不能为空（分叉不写问句，读者不知道在判断什么）")
        return cls(
            question=question,
            yes=str(data.get("yes", "")),
            no=str(data.get("no", "")),
        )

    @property
    def has_targets(self) -> bool:
        return bool(self.yes or self.no)


@dataclass
class Figure:
    """一张真实影像（电泳胶、印迹膜、色谱截图、显微照片）。

    为什么必须支持贴图：这类图**编不出来**。用形状拼一个"胶图"看着像，但审稿人
    一眼就知道不是真的实验结果；而"把实验照片贴进来"正是 protocol 图存在的意义。

    ``path`` 相对 spec 文件所在目录（``Roadmap.base_dir``）。图片会被 base64 内联进
    SVG —— 图必须自包含，否则发给导师 / 投稿系统时图里少一张。
    """

    path: str
    caption: str = ""
    width: float = 1.0  # 占可用宽度的比例（0.2 ~ 1.0）

    #: 认得的扩展名。只认这两种不是偷懒：内联时要靠文件头判断 MIME，
    #: 其他格式（webp/tiff）浏览器与 Word 的兼容性都得单独验，收益不值得。
    SUFFIXES = (".png", ".jpg", ".jpeg")

    @classmethod
    def of(cls, data: dict[str, Any], where: str) -> Figure:
        if not isinstance(data, dict):
            raise SpecError(f"{where} 必须是对象（现在 {type(data).__name__}）")
        path = str(data.get("path", "")).strip()
        if not path:
            raise SpecError(f"{where}.path 不能为空")
        if not path.lower().endswith(cls.SUFFIXES):
            raise SpecError(
                f"{where}.path={path!r} 不是 PNG / JPEG；"
                "内联要靠文件头判断格式，其他格式请先转成 PNG"
            )
        width = float(data.get("width", 1.0))
        if not 0.15 <= width <= 1.0:
            raise SpecError(f"{where}.width={width:g} 超出 0.15~1.0（占可用宽度的比例）")
        return cls(path=path, caption=str(data.get("caption", "")), width=width)


@dataclass
class Note:
    """行右侧的参数说明框（参考图里那些淡蓝"注"框）。

    为什么单独一块而不是塞进正文：这些是**条件**（浓度、转速、温度、时长），
    读者查的是"这一步用的什么缓冲液"，不是"这一步做了什么"。混在正文里，
    改一个浓度得在一段话里找，还容易改漏。
    """

    title: str = ""
    items: list[str] = field(default_factory=list)
    accent: str = "blue"

    @classmethod
    def of(cls, data: dict[str, Any], where: str) -> Note:
        if not isinstance(data, dict):
            raise SpecError(f"{where} 必须是对象（现在 {type(data).__name__}）")
        items = data.get("items", [])
        if not isinstance(items, list) or not items:
            raise SpecError(f"{where}.items 必须是非空数组（说明框里没有条目就删掉整个 note）")
        return cls(
            title=str(data.get("title", "")),
            items=[str(x) for x in items],
            accent=str(data.get("accent", "blue")),
        )


@dataclass
class Cell:
    """行列交叉处的内容块。    ``header`` 是冒号前的引导词（"影像科："），单独加粗；``paragraphs`` 是正文，
    每个元素一段（自动折行）；``bullets`` 是要点；``chips`` 是底部的短标签。
    """

    header: str = ""
    paragraphs: list[str] = field(default_factory=list)
    bullets: list[str] = field(default_factory=list)
    chips: list[str] = field(default_factory=list)
    steps: list[Step] = field(default_factory=list)
    branch: Branch | None = None
    image: Figure | None = None

    #: 一格里最多几个装置。上限只防"一格塞 20 个"这种明显不合理的输入；
    #: 真正决定放不放得下的是 ``_steps_layout`` 的最小环宽（放不下就换行，不丢环）。
    MAX_STEPS = 8

    @classmethod
    def of(cls, data: dict[str, Any] | str | None, where: str) -> Cell | None:
        if data is None:
            return None
        if isinstance(data, str):
            return cls(paragraphs=[data])
        if not isinstance(data, dict):
            raise SpecError(f"{where} 必须是对象 / 字符串 / null（现在 {type(data).__name__}）")
        raw_steps = data.get("steps")
        steps: list[Step] = []
        if raw_steps is not None:
            if not isinstance(raw_steps, list) or not raw_steps:
                raise SpecError(f"{where}.steps 必须是非空数组（不画装置链就删掉这个字段）")
            if len(raw_steps) > cls.MAX_STEPS:
                raise SpecError(
                    f"{where}.steps 有 {len(raw_steps)} 个；一格最多 {cls.MAX_STEPS} 个"
                    "（再多图标会小到认不出，拆到下一格或减几个）"
                )
            steps = [Step.of(item, f"{where}.steps[{i}]") for i, item in enumerate(raw_steps)]
        branch = data.get("branch")
        image = data.get("image")
        return cls(
            header=str(data.get("header", "")),
            paragraphs=[str(x) for x in data.get("paragraphs", [])],
            bullets=[str(x) for x in data.get("bullets", [])],
            chips=[str(x) for x in data.get("chips", [])],
            steps=steps,
            branch=Branch.of(branch, f"{where}.branch") if branch else None,
            image=Figure.of(image, f"{where}.image") if image else None,
        )

    @property
    def is_empty(self) -> bool:
        return not (
            self.header or self.paragraphs or self.bullets or self.chips
            or self.steps or self.branch or self.image
        )


@dataclass
class Row:
    """主体区的一行：左边一个编号 + 标题，右边是各列的内容。"""

    number: int
    title: str
    subtitle: str = ""
    cells: list[Cell | None] = field(default_factory=list)
    note: Note | None = None

    @classmethod
    def of(cls, data: dict[str, Any], index: int, column_count: int) -> Row:
        where = f"rows[{index}]"
        _require(data, ("title",), where)
        raw_cells = data.get("cells", [])
        if not isinstance(raw_cells, list):
            raise SpecError(f"{where}.cells 必须是数组")
        if len(raw_cells) > column_count:
            raise SpecError(
                f"{where}.cells 有 {len(raw_cells)} 个，但只定义了 {column_count} 列"
                "（多出来的会落到图外）"
            )
        cells = [
            Cell.of(item, f"{where}.cells[{i}]") for i, item in enumerate(raw_cells)
        ]
        cells += [None] * (column_count - len(cells))
        note = data.get("note")
        return cls(
            number=int(data.get("number", index + 1)),
            title=str(data["title"]),
            subtitle=str(data.get("subtitle", "")),
            cells=cells,
            note=Note.of(note, f"{where}.note") if note else None,
        )


@dataclass
class Footer:
    """底部结论带：左（综合推理）→ 中（最终结论）→ 右（方案/输出）。

    参考图的这一带是整张图的"收口"：上面多列并行，这里必须收成一个结论。
    所以三段是固定语义，不是任意三张卡。
    """

    left_title: str = ""
    left_bullets: list[str] = field(default_factory=list)
    center: str = ""
    right_title: str = ""
    right_bullets: list[str] = field(default_factory=list)
    accent: str = "purple"

    @classmethod
    def of(cls, data: dict[str, Any]) -> Footer:
        if not isinstance(data, dict):
            raise SpecError("footer 必须是对象")
        return cls(
            left_title=str(data.get("left_title", "")),
            left_bullets=[str(x) for x in data.get("left_bullets", [])],
            center=str(data.get("center", "")),
            right_title=str(data.get("right_title", "")),
            right_bullets=[str(x) for x in data.get("right_bullets", [])],
            accent=str(data.get("accent", "purple")),
        )

    @property
    def is_empty(self) -> bool:
        return not (self.left_title or self.center or self.right_title)


@dataclass
class Roadmap:
    """一张技术路线图的全部内容。"""

    title: str
    subtitle: str = ""
    footnote: str = ""
    width: int = 1680
    print_cm: float = 0.0
    style: Any = "auto"
    #: spec 文件所在目录；``image.path`` 相对它解析。``Roadmap.of()`` 直接构造时为
    #: 空串（= 当前工作目录），``load()`` 会填上。
    base_dir: str = ""
    panels: list[Panel] = field(default_factory=list)
    columns: list[Column] = field(default_factory=list)
    rows: list[Row] = field(default_factory=list)
    footer: Footer | None = None

    # ---------------------------------------------------------------- 构造

    @classmethod
    def of(cls, data: dict[str, Any]) -> Roadmap:
        """从 dict 构造并校验；错误信息带位置。"""
        if not isinstance(data, dict):
            raise SpecError("顶层必须是对象")
        _require(data, ("title", "columns"), "顶层")

        width = int(data.get("width", 1680))
        if not 800 <= width <= 4000:
            raise SpecError(f"width={width} 超出合理范围（800~4000）")

        print_cm = float(data.get("print_cm", 0) or 0)
        if print_cm and not 5 <= print_cm <= 60:
            raise SpecError(
                f"print_cm={print_cm:g} 超出合理范围（5~60；论文插图一般 8.4cm 单栏 / 17cm 双栏）"
            )

        columns = [
            Column.of(item, i) for i, item in enumerate(_list(data["columns"], "columns"))
        ]
        if not 1 <= len(columns) <= 4:
            raise SpecError(
                f"columns 有 {len(columns)} 列；本版式支持 1~4 列"
                "（5 列以上正文会挤到 6pt 以下，论文里看不清）"
            )

        rows = [
            Row.of(item, i, len(columns)) for i, item in enumerate(_opt_list(data.get("rows"), "rows"))
        ]
        if len(rows) > 9:
            raise SpecError(
                f"rows 有 {len(rows)} 行；超过 9 行请拆成两张图"
                "（一列一行的 protocol 图 9 步是上限，再多 A4 一页放不下）"
            )

        footer = data.get("footer")
        return cls(
            title=str(data["title"]),
            subtitle=str(data.get("subtitle", "")),
            footnote=str(data.get("footnote", "")),
            width=width,
            print_cm=print_cm,
            style=data.get("style", "auto"),
            panels=[Panel.of(item, i) for i, item in enumerate(_opt_list(data.get("panels"), "panels"))],
            columns=columns,
            rows=rows,
            footer=Footer.of(footer) if footer else None,
        )

    def validate(self) -> None:
        """语义校验：形状对但内容缺的，在这里一次性说清。"""
        for i, panel in enumerate(self.panels):
            if panel.accent not in ACCENTS:
                raise SpecError(f"panels[{i}].accent={panel.accent!r} 不认识")
        for i, column in enumerate(self.columns):
            if column.accent not in ACCENTS:
                raise SpecError(f"columns[{i}].accent={column.accent!r} 不认识")
        if self.footer and self.footer.accent not in ACCENTS:
            raise SpecError(f"footer.accent={self.footer.accent!r} 不认识")
        for i, row in enumerate(self.rows):
            if all(cell is None or cell.is_empty for cell in row.cells):
                raise SpecError(f"rows[{i}]「{row.title}」四列都空：这一行要么填内容，要么删掉")
            if row.note and row.note.accent not in ACCENTS:
                raise SpecError(f"rows[{i}].note.accent={row.note.accent!r} 不认识")
            for j, cell in enumerate(row.cells):
                if cell and cell.image:
                    self._check_figure(cell.image, f"rows[{i}].cells[{j}].image")

        from diagram.theme import resolve

        try:
            resolve(self.style, "0" * 64)
        except ValueError as exc:
            raise SpecError(f"style 不合法：{exc}（写 \"auto\" 表示交给内容指纹）") from None


    def _check_figure(self, figure: Figure, where: str) -> None:
        """贴图必须真的存在。

        为什么在 ``load`` 就查而不是渲染时才查：稿子可以今天写好、图明天才补，
        但**渲染出来一片空白**是最坏的结果 —— 转成 PDF 交给导师，图位是空的却没人发现。
        宁可在写 spec 的那一步就报错，并说清"相对哪个目录找的"。
        """
        from pathlib import Path as _P

        base = _P(self.base_dir or ".")
        target = base / figure.path
        if not target.exists():
            raise SpecError(
                f"{where}.path 找不到文件：{figure.path}（相对 {base.resolve()} 找的）"
            )


# ---------------------------------------------------------------- 读写


def _require(data: dict[str, Any], keys: tuple[str, ...], where: str) -> None:
    missing = [key for key in keys if not str(data.get(key, "")).strip()]
    if missing:
        raise SpecError(f"{where} 缺少必填字段：{'、'.join(missing)}")


def _list(value: Any, where: str) -> list[Any]:
    """必填数组：缺了要报错。"""
    if not isinstance(value, list) or not value:
        raise SpecError(f"{where} 必须是非空数组")
    return value


def _opt_list(value: Any, where: str) -> list[Any]:
    """可省略的数组（panels / rows）。

    没写就是空 —— 一张只有表头 + 结论带的图是合法的。但**写了空数组要报错**：
    那通常是"想删内容结果只删了元素"，图会安静地少一整块。
    """
    if value is None:
        return []
    if not isinstance(value, list):
        raise SpecError(f"{where} 必须是数组（现在 {type(value).__name__}）")
    if not value:
        raise SpecError(f"{where} 是空数组；要么给内容，要么整段删掉")
    return value


def load(path: str | Path) -> Roadmap:
    """读 ``.roadmap.json``。JSON 语法错误会带行号。"""
    target = Path(path)
    try:
        data = json.loads(target.read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise SpecError(f"找不到 {target}") from None
    except json.JSONDecodeError as exc:
        raise SpecError(f"{target.name} 第 {exc.lineno} 行第 {exc.colno} 列不是合法 JSON：{exc.msg}") from None
    roadmap = Roadmap.of(data)
    roadmap.base_dir = str(target.parent)
    roadmap.validate()
    return roadmap


def _cell_payload(cell: Cell) -> dict[str, Any]:
    """把一个 Cell 还原成 spec 里的样子（只写非空字段）。"""
    payload: dict[str, Any] = {
        "header": cell.header,
        "paragraphs": cell.paragraphs,
        "bullets": cell.bullets,
        "chips": cell.chips,
    }
    if cell.steps:
        payload["steps"] = [
            {"icon": s.icon, "label": s.label, "sub": s.sub} for s in cell.steps
        ]
    if cell.branch:
        payload["branch"] = {
            "question": cell.branch.question,
            "yes": cell.branch.yes,
            "no": cell.branch.no,
        }
    if cell.image:
        payload["image"] = {
            "path": cell.image.path,
            "caption": cell.image.caption,
            "width": cell.image.width,
        }
    return payload


def dumps(roadmap: Roadmap) -> str:
    """把 spec 序列化成 JSON 文本（``save`` 与界面预览共用同一份序列化）。"""
    payload = {
        "title": roadmap.title,
        "subtitle": roadmap.subtitle,
        "footnote": roadmap.footnote,
        "width": roadmap.width,
        "print_cm": roadmap.print_cm,
        "style": roadmap.style,
        "panels": [
            {
                "title": panel.title,
                "accent": panel.accent,
                "subtitle": panel.subtitle,
                "kind": panel.kind,
                "weight": panel.weight,
                "icon": panel.icon,
                "bullets": panel.bullets,
                "chips": panel.chips,
            }
            for panel in roadmap.panels
        ],
        "columns": [
            {"title": column.title, "accent": column.accent, "subtitle": column.subtitle}
            for column in roadmap.columns
        ],
        "rows": [
            {
                "number": row.number,
                "title": row.title,
                "subtitle": row.subtitle,
                "cells": [None if cell is None else _cell_payload(cell) for cell in row.cells],
                **(
                    {
                        "note": {
                            "title": row.note.title,
                            "items": row.note.items,
                            "accent": row.note.accent,
                        }
                    }
                    if row.note
                    else {}
                ),
            }
            for row in roadmap.rows
        ],
    }
    if roadmap.footer is not None:
        payload["footer"] = {
            "left_title": roadmap.footer.left_title,
            "left_bullets": roadmap.footer.left_bullets,
            "center": roadmap.footer.center,
            "right_title": roadmap.footer.right_title,
            "right_bullets": roadmap.footer.right_bullets,
            "accent": roadmap.footer.accent,
        }
    # 空的 panels / rows 要整段删掉：读回来时 `_opt_list` 会把空数组当成"删漏了"报错，
    # 导出的文件必须自己读得回去。
    for key in ("panels", "rows"):
        if not payload[key]:
            del payload[key]
    return json.dumps(payload, ensure_ascii=False, indent=2) + "\n"


def save(roadmap: Roadmap, path: str | Path) -> Path:
    """把 spec 写回 JSON（界面"导出模板"用）。不写渲染结果的路径。"""
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(dumps(roadmap), encoding="utf-8")
    return target
