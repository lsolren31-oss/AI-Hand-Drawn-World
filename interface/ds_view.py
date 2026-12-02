
from __future__ import annotations

import html
import math
from dataclasses import dataclass, replace
from typing import Any, Literal

from interface import theme

__all__ = ["Cell", "View", "detect", "compare", "to_svg"]

Kind = Literal["stack", "queue", "heap", "linkedlist"]

#: 单次渲染的节点 / 元素上限。超过就截断显示——回放页不能被一张图拖死。
_MAX_CELLS = 24

_MAX_LINKS = 64

_NAME_HINTS: tuple[tuple[Kind, tuple[str, ...]], ...] = (
    ("stack", ("stack", "栈")),
    ("queue", ("queue", "队列")),
    ("heap", ("heap", "堆")),
)


@dataclass(frozen=True)
class Cell:
    """一个可视化单元：栈里的一层、堆里一个节点、链表上一个节点。"""

    label: str
    index: int | None = None
    state: str = ""

    def mark(self, state: str) -> Cell:
        return replace(self, state=state)


@dataclass(frozen=True)
class View:
    kind: Kind
    name: str
    cells: tuple[Cell, ...]
    note: str = ""

    @property
    def is_empty(self) -> bool:
        return not self.cells




def detect(name: str, value: Any, spec: Any = None) -> View | None:
    """认出一个变量是不是可画的结构；不是就返回 ``None``。

    ``spec`` 即 ``graph.variables[name]``，只有里面带 ``structure`` 才当显式声明。
    """
    if name.startswith("__"):  # 引擎内部状态（for 迭代游标等），不是用户的变量
        return None
    declared = spec.get("structure") if isinstance(spec, dict) else None

    if declared == "linkedlist" and _looks_like_nodes(value):
        return _linked_view(name, value)
    if declared in ("stack", "queue") and isinstance(value, list):
        return _seq_view(declared, name, value)
    if declared == "heap" and isinstance(value, list):
        return _heap_view(name, value)

    if _looks_like_nodes(value):
        return _linked_view(name, value)

    lowered = name.lower()
    for kind, words in _NAME_HINTS:
        if not any(word in lowered for word in words):
            continue
        if kind == "heap" and isinstance(value, list):
            return _heap_view(name, value)
        if isinstance(value, list):
            return _seq_view(kind, name, value)
    return None


def _looks_like_nodes(value: Any) -> bool:
    """``{id: {"val": .., "next": ..}}`` 形态：非空 dict，值是 dict，且出现过 next。"""
    if not isinstance(value, dict) or not value:
        return False
    seen_next = False
    for item in value.values():
        if not isinstance(item, dict):
            return False
        if "next" in item:
            seen_next = True
    return seen_next


def _fmt(value: Any, limit: int = 12) -> str:
    if isinstance(value, str):
        text = value
    elif isinstance(value, bool):
        return "True" if value else "False"
    elif value is None:
        return "None"
    else:
        text = str(value)
    return text if len(text) <= limit else text[: limit - 1] + "…"


def _seq_view(kind: Kind, name: str, value: list) -> View:
    cells = tuple(
        Cell(_fmt(item), index=i) for i, item in enumerate(value[:_MAX_CELLS])
    )
    note = ""
    if len(value) > _MAX_CELLS:
        note = f"共 {len(value)} 个元素，只画前 {_MAX_CELLS} 个"
    return View(kind=kind, name=name, cells=cells, note=note)


def _heap_view(name: str, value: list) -> View:
    cells = tuple(Cell(_fmt(item), index=i) for i, item in enumerate(value[:_MAX_CELLS]))
    note = ""
    if len(value) > _MAX_CELLS:
        note = f"共 {len(value)} 个节点，只画前 {_MAX_CELLS} 个"
    return View(kind="heap", name=name, cells=cells, note=note)


def _linked_view(name: str, value: dict) -> View:
    """从表头顺链走一遍。表头取"没有任何节点指向它"的那个。

    找不到表头（成环）就从第一个 key 开始走——环本身会被标出来，
    不能因为找不到头就不画。
    """
    nodes = {key: item for key, item in value.items() if isinstance(item, dict)}
    pointed = {
        item.get("next") for item in nodes.values() if isinstance(item.get("next"), (int, str))
    }
    heads = [key for key in nodes if key not in pointed and key not in (0, None)]
    cursor: Any = heads[0] if heads else next(iter(nodes), None)

    cells: list[Cell] = []
    seen: set[Any] = set()
    looped = False
    while cursor is not None and cursor in nodes and len(cells) < _MAX_LINKS:
        if cursor in seen:
            looped = True
            break
        seen.add(cursor)
        item = nodes[cursor]
        label = _fmt(item.get("val", item.get("value", "?")))
        cells.append(Cell(label, index=None))
        cursor = item.get("next")

    if not cells:  # 空表 / 形状不符
        return View(kind="linkedlist", name=name, cells=())

    tail = "→ 环" if looped else "→ NULL"
    return View(
        kind="linkedlist",
        name=name,
        cells=tuple(cells),
        note=f"{len(cells)} 个节点 · 结尾 {tail}",
    )




def compare(previous: View | None, current: View) -> View:
    """用"上一步的快照"给当前视图标变化。没有上一步就原样返回。

    只做两件有证据的事：新出现的下标标 ``new``、值变了的标 ``changed``。
    栈顶额外由渲染层标 TOP，不在这里造假。
    """
    if previous is None or previous.kind != current.kind:
        return current
    before = {cell.index: cell.label for cell in previous.cells if cell.index is not None}
    cells = []
    for cell in current.cells:
        if cell.index is not None and cell.index not in before:
            cells.append(cell.mark("new"))
        elif cell.index is not None and before[cell.index] != cell.label:
            cells.append(cell.mark("changed"))
        else:
            cells.append(cell)
    gone = sorted(set(before) - {c.index for c in current.cells if c.index is not None})
    note = current.note
    if gone and current.kind in ("stack", "queue"):
        note = (note + " · " if note else "") + f"刚移除第 {gone} 号位"
    return replace(current, cells=tuple(cells), note=note)




def to_svg(view: View, *, mode: str | None = None) -> str:
    """把视图渲染成 SVG 字符串（深/浅色跟随当前界面主题）。"""
    p = theme.palette(mode or theme.current_mode())
    painter = {
        "stack": _draw_seq,
        "queue": _draw_seq,
        "heap": _draw_heap,
        "linkedlist": _draw_list,
    }[view.kind]
    return painter(view, p)


def _tone(cell: Cell, p: dict[str, str]) -> tuple[str, str]:
    """返回（填充色, 描边色）。变化用绿/黄，静态用面板色。"""
    if cell.state == "new":
        return p["ok_bg"], p["ok"]
    if cell.state == "changed":
        return p["warn_bg"], p["warn"]
    return p["panel_solid"], p["border_strong"]


def _text(x: float, y: float, content: str, *, size: int, fill: str, anchor: str = "middle",
          weight: str = "500") -> str:
    safe = html.escape(str(content), quote=True)
    return (
        f'<text x="{x:.1f}" y="{y:.1f}" font-size="{size}" fill="{fill}" '
        f'text-anchor="{anchor}" font-weight="{weight}" '
        f'font-family="ui-monospace, SFMono-Regular, Menlo, monospace">{safe}</text>'
    )


def _draw_seq(view: View, p: dict[str, str]) -> str:
    """栈竖着画（顶在上），队列横着画（左进右出）。"""
    n = max(len(view.cells), 1)
    if view.kind == "stack":
        w, box_x, box_w, cell_h, gap = 250, 16, 132, 34, 6
        h = n * (cell_h + gap) + 40
        parts: list[str] = []
        for i, cell in enumerate(reversed(view.cells)):
            y = 14 + i * (cell_h + gap)
            fill, stroke = _tone(cell, p)
            parts.append(
                f'<rect x="{box_x}" y="{y}" width="{box_w}" height="{cell_h}" rx="8" '
                f'fill="{fill}" stroke="{stroke}" stroke-width="1.4"/>'
                + _text(box_x + box_w / 2, y + cell_h / 2 + 5, cell.label, size=13, fill=p["text"])
            )
            if i == 0:  # 栈顶单独标出来：演示时要一眼看出"从哪头进出"
                parts.append(
                    _text(box_x + box_w + 10, y + cell_h / 2 + 4, "← 栈顶 TOP", size=11,
                          fill=p["text_dim"], anchor="start")
                )
            if i == len(view.cells) - 1 and len(view.cells) > 1:
                parts.append(
                    _text(box_x + box_w + 10, y + cell_h / 2 + 4, "栈底", size=11,
                          fill=p["text_faint"], anchor="start")
                )
        parts.append(
            _text(box_x, h - 6, f"共 {len(view.cells)} 个元素", size=10,
                  fill=p["text_faint"], anchor="start")
        )
        return _wrap(parts, w, h)

    cell_w, gap = 84, 22
    w = max(n * (cell_w + gap) + 40, 260)
    h = 132
    parts = [
        _text(20, 22, "队首 ← 出队", size=11, fill=p["text_faint"], anchor="start"),
        _text(w - 20, 22, "入队 → 队尾", size=11, fill=p["text_faint"], anchor="end"),
    ]
    for i, cell in enumerate(view.cells):
        x = 20 + i * (cell_w + gap)
        fill, stroke = _tone(cell, p)
        parts.append(
            f'<rect x="{x}" y="52" width="{cell_w}" height="40" rx="8" '
            f'fill="{fill}" stroke="{stroke}" stroke-width="1.4"/>'
            + _text(x + cell_w / 2, 77, cell.label, size=13, fill=p["text"])
            + _text(x + cell_w / 2, 112, str(cell.index), size=10, fill=p["text_faint"])
        )
    return _wrap(parts, w, h)


def _draw_heap(view: View, p: dict[str, str]) -> str:
    """层序下标直接决定坐标：第 L 层有 2^L 个槽位。"""
    n = len(view.cells)
    if n == 0:
        return _wrap([_text(20, 30, "空堆", size=12, fill=p["text_faint"], anchor="start")], 240, 60)
    depth = int(math.log2(n)) + 1
    leaf = 2 ** (depth - 1)
    slot, r, gap_y = 54, 20, 74
    w = max(leaf * slot + 40, 260)
    h = depth * gap_y + 50
    parts: list[str] = []
    centers: dict[int, tuple[float, float]] = {}
    for i in range(n):
        level = int(math.log2(i + 1))
        pos = i - (2**level - 1)
        total = 2**level
        cx = 20 + (pos + 0.5) * (w - 40) / total
        cy = 32 + level * gap_y
        centers[i] = (cx, cy)
    for i in range(1, n):
        parent = (i - 1) // 2
        x1, y1 = centers[parent]
        x2, y2 = centers[i]
        parts.append(
            f'<line x1="{x1:.1f}" y1="{y1 + r:.1f}" x2="{x2:.1f}" y2="{y2 - r:.1f}" '
            f'stroke="{p["border_strong"]}" stroke-width="1.2"/>'
        )
    for i, cell in enumerate(view.cells):
        cx, cy = centers[i]
        fill, stroke = _tone(cell, p)
        parts.append(
            f'<circle cx="{cx:.1f}" cy="{cy:.1f}" r="{r}" fill="{fill}" '
            f'stroke="{stroke}" stroke-width="1.5"/>'
            + _text(cx, cy + 5, cell.label, size=12, fill=p["text"])
        )
    return _wrap(parts, w, h)


def _draw_list(view: View, p: dict[str, str]) -> str:
    """节点框 + 箭头。结尾画 NULL；成环时画回环箭头。"""
    n = max(len(view.cells), 1)
    node_w, node_h, gap = 84, 46, 30
    w = max(n * (node_w + gap) + 60, 280)
    h = 118
    parts: list[str] = [_text(20, 22, "head", size=11, fill=p["text_faint"], anchor="start")]
    for i, cell in enumerate(view.cells):
        x = 20 + i * (node_w + gap)
        fill, stroke = _tone(cell, p)
        parts.append(
            f'<rect x="{x}" y="40" width="{node_w}" height="{node_h}" rx="9" '
            f'fill="{fill}" stroke="{stroke}" stroke-width="1.4"/>'
            + _text(x + node_w / 2, 68, cell.label, size=13, fill=p["text"])
        )
        if i < len(view.cells) - 1:
            ax = x + node_w
            parts.append(
                f'<line x1="{ax}" y1="{40 + node_h / 2}" x2="{ax + gap - 6}" '
                f'y2="{40 + node_h / 2}" stroke="{p["accent2"]}" stroke-width="1.6"/>'
                f'<path d="M{ax + gap - 6} {40 + node_h / 2} l-6 -4 l0 8 z" fill="{p["accent2"]}"/>'
            )
    tail_x = 20 + len(view.cells) * (node_w + gap) - gap + 8
    parts.append(_text(tail_x, 68, "NULL", size=11, fill=p["text_faint"], anchor="start"))
    if view.note:
        parts.append(_text(20, h - 12, view.note, size=10, fill=p["text_dim"], anchor="start"))
    return _wrap(parts, w, h)


def _wrap(parts: list[str], w: float, h: float) -> str:
    body = "".join(parts)
    return (
        f'<svg viewBox="0 0 {w:.0f} {h:.0f}" width="100%" height="{h:.0f}" '
        f'preserveAspectRatio="xMidYMid meet" role="img">{body}</svg>'
    )
