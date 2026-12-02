
from __future__ import annotations

from collections.abc import Callable
from typing import Any

from diagram.palette import Tone

__all__ = ["GLYPHS", "draw_glyph", "glyph_names"]


Op = tuple[Any, ...]


def _r(x: float, y: float, w: float, h: float, rx: float, role: str) -> Op:
    return ("r", x, y, w, h, rx, role)


def _c(cx: float, cy: float, r: float, role: str) -> Op:
    return ("c", cx, cy, r, role)


def _l(x1: float, y1: float, x2: float, y2: float, role: str = "main") -> Op:
    return ("l", x1, y1, x2, y2, role)


def _p(d: str, role: str = "main") -> Op:
    return ("p", d, role)


def _y(points: str, role: str = "main", closed: bool = False) -> Op:
    return ("y", points, role, closed)


def _e(cx: float, cy: float, rx: float, ry: float, role: str) -> Op:
    return ("e", cx, cy, rx, ry, role)



GLYPHS: dict[str, tuple[Op, ...]] = {
    "tube": (
        _p("M -13 -20 L 13 -20 L 13 10 A 13 13 0 0 1 -13 10 Z", "main"),
        _r(-16, -30, 32, 10, 3, "solid"),
        _p("M -12 0 L 12 0 L 12 10 A 12 12 0 0 1 -12 10 Z", "tint"),
        _l(-7, -8, -6, -2, "deep"),
        _l(-7, 0, -6, 4, "deep"),
    ),
    "tube_rack": (
        _r(-32, 8, 64, 10, 3, "solid"),
        _p("M -22 -22 L -14 -22 L -14 8 L -22 8 Z", "main"),
        _p("M -4 -26 L 4 -26 L 4 8 L -4 8 Z", "main"),
        _p("M 14 -22 L 22 -22 L 22 8 L 14 8 Z", "main"),
        _p("M -21 -14 L -15 -14 L -15 -2 L -21 -2 Z", "tint"),
        _p("M 15 -14 L 21 -14 L 21 -2 L 15 -2 Z", "tint"),
    ),
    "flask": (
        _l(-6, -32, -6, -16, "main"),
        _l(6, -32, 6, -16, "main"),
        _l(-9, -32, 9, -32, "main"),
        _p("M -6 -16 L 6 -16 L 28 26 L -28 26 Z", "main"),
        _p("M -14 6 L 14 6 L 28 26 L -28 26 Z", "tint"),
    ),
    "beaker": (
        _p("M -20 -20 L -20 20 A 20 6 0 0 0 20 20 L 20 -20", "main"),
        _l(-24, -20, 22, -20, "main"),
        _p("M 22 -20 L 27 -25", "main"),
        _p("M -19 0 L 19 0 L 19 19 A 19 5 0 0 1 -19 19 Z", "tint"),
        _l(-14, -10, -8, -10, "deep"),
        _l(-14, -2, -8, -2, "deep"),
    ),
    "bottle": (
        _p("M -18 -6 L -18 30 L 18 30 L 18 -6 L 10 -14 L -10 -14 Z", "main"),
        _r(-10, -30, 20, 16, 2, "solid"),
        _p("M -17 6 L 17 6 L 17 29 L -17 29 Z", "tint"),
    ),
    "plate": (
        _e(0, -4, 30, 12, "tint"),
        _p("M -30 -4 A 30 12 0 0 0 30 -4", "main"),
        _l(30, -4, 30, 8, "main"),
        _l(-30, -4, -30, 8, "main"),
        _p("M -30 8 A 30 12 0 0 0 30 8", "main"),
    ),
    "plate_streak": (
        _e(0, 0, 30, 14, "tint"),
        _p("M -30 0 A 30 14 0 0 0 30 0 A 30 14 0 0 0 -30 0", "main"),
        _y("-20,-6 -14,4 -8,-6 0,4 8,-6 16,4 22,-4", "deep"),
    ),
    "wellplate": (
        _r(-30, -22, 60, 44, 4, "main"),
        _c(-19, -11, 4, "tint"), _c(-6, -11, 4, "tint"), _c(7, -11, 4, "tint"), _c(20, -11, 4, "tint"),
        _c(-19, 1, 4, "tint"), _c(-6, 1, 4, "tint"), _c(7, 1, 4, "tint"), _c(20, 1, 4, "tint"),
        _c(-19, 13, 4, "tint"), _c(-6, 13, 4, "tint"), _c(7, 13, 4, "tint"), _c(20, 13, 4, "tint"),
    ),
    "ice_box": (
        _p("M -30 -16 L 30 -16 L 24 26 L -24 26 Z", "main"),
        _r(-18, -10, 14, 12, 2, "tint"),
        _r(2, -12, 14, 12, 2, "tint"),
        _r(-8, 4, 14, 12, 2, "tint"),
        _l(-26, -16, -26, -24, "line"),
        _l(26, -16, 26, -24, "line"),
    ),
    "dewar": (
        _p("M -22 -14 L -22 22 A 22 14 0 0 0 22 22 L 22 -14 Z", "main"),
        _r(-10, -30, 20, 16, 2, "solid"),
        _l(-22, -6, 22, -6, "line"),
        _p("M -14 -34 C -18 -40 -10 -42 -14 -48", "line"),
        _p("M 2 -34 C -2 -40 6 -42 2 -48", "line"),
    ),
    "shaker": (
        _r(-30, 10, 60, 16, 4, "solid"),
        _p("M -8 -20 L -8 -12 M 8 -20 L 8 -12 M -14 -20 L 14 -20 M -8 -12 L 8 -12 L 20 10 L -20 10 Z", "main"),
        _p("M -20 -34 C -14 -40 -6 -40 0 -34", "line"),
        _p("M 0 -34 C 6 -40 14 -40 20 -34", "line"),
    ),
    "centrifuge": (
        _r(-28, -10, 56, 38, 5, "main"),
        _p("M -28 -10 A 28 18 0 0 1 28 -10", "main"),
        _c(0, -10, 6, "tint"),
        _c(-12, -2, 4, "tint"), _c(12, -2, 4, "tint"),
        _l(-18, 16, 18, 16, "deep"),
    ),
    "pipette": (
        _p("M -8 -34 L 8 -34 L 8 -6 L 4 4 L -4 4 L -8 -6 Z", "main"),
        _r(-4, -40, 8, 8, 2, "solid"),
        _p("M -4 4 L 4 4 L 2 24 L -2 24 Z", "tint"),
        _l(-4, -14, 4, -14, "deep"),
    ),
    "tip_box": (
        _r(-30, -6, 60, 32, 4, "main"),
        _y("-24,-6 -20,-22 -16,-6", "deep", True),
        _y("-10,-6 -6,-22 -2,-6", "deep", True),
        _y("4,-6 8,-22 12,-6", "deep", True),
        _y("18,-6 22,-22 26,-6", "deep", True),
    ),
    "gel_tank": (
        _p("M -32 -12 L -32 22 L 32 22 L 32 -12", "main"),
        _l(-36, -12, 36, -12, "main"),
        _l(-20, -30, -20, 6, "deep"),
        _l(20, -30, 20, 6, "deep"),
        _r(-14, -4, 28, 12, 2, "tint"),
        _l(-10, 0, 10, 0, "deep"),
    ),
    "gel_bands": (
        _r(-22, -34, 44, 68, 2, "solid"),
        _r(-7, -34, 14, 5, 0, "white"),
        _l(2, -26, 2, 30, "line"),
        _r(-16, -18, 26, 3, 1, "white"),
        _r(-16, -8, 34, 3, 1, "white"),
        _r(-16, 2, 20, 3, 1, "white"),
        _r(-16, 12, 30, 3, 1, "white"),
        _r(-16, 22, 24, 3, 1, "white"),
    ),
    "blot": (
        _r(-30, -22, 60, 44, 2, "solid"),
        _r(-23, -13, 46, 8, 1, "white"),
        _r(-23, -1, 38, 8, 1, "white"),
        _r(-23, 11, 46, 8, 1, "white"),
    ),
    "column": (
        _r(-14, -30, 28, 54, 3, "main"),
        _r(-18, -36, 36, 8, 3, "solid"),
        _p("M -12 -18 L 12 -18 L 12 22 L -12 22 Z", "tint"),
        _l(-6, 24, -6, 34, "main"),
        _c(-6, 38, 3, "tint"),
    ),
    "chromatogram": (
        _l(-30, 24, 30, 24, "deep"),
        _l(-30, 24, -30, -26, "deep"),
        _p("M -30 24 L -16 24 C -12 24 -10 -6 -6 -10 C -2 -14 2 24 6 24 "
           "C 9 24 10 -2 13 -6 C 16 -10 20 24 30 24", "main"),
    ),
    "spectro": (
        _r(-30, -20, 60, 42, 4, "main"),
        _r(-22, -12, 22, 14, 2, "tint"),
        _l(-16, 10, 22, 10, "deep"),
        _l(-16, 16, 22, 16, "deep"),
        _c(18, 2, 5, "solid"),
    ),
    "incubator": (
        _r(-28, -32, 56, 64, 4, "main"),
        _r(-20, -24, 32, 26, 2, "tint"),
        _l(20, -10, 20, 10, "deep"),
        _c(-8, 16, 5, "solid"),
        _c(12, 16, 5, "solid"),
    ),
    "freezer": (
        _r(-28, -32, 56, 64, 4, "main"),
        _l(-28, -6, 28, -6, "deep"),
        _l(0, 4, 0, 22, "main"),
        _l(-6, 8, 6, 18, "main"),
        _l(6, 8, -6, 18, "main"),
    ),
    "balance": (
        _r(-26, 16, 52, 10, 3, "solid"),
        _l(0, 16, 0, -12, "main"),
        _l(-24, -12, 24, -12, "main"),
        _l(-24, -12, -24, -4, "line"),
        _l(24, -12, 24, -4, "line"),
        _y("-30,-4 -18,-4 -20,4 -28,4", "main", True),
        _y("18,-4 30,-4 28,4 20,4", "main", True),
        _r(-10, 18, 20, 6, 1, "white"),
    ),
    "ph_meter": (
        _p("M -9 -30 L 9 -30 L 9 4 L 4 10 L -4 10 L -9 4 Z", "main"),
        _r(-6, -22, 12, 8, 1, "tint"),
        _l(-2, 10, -2, 26, "main"),
        _c(-2, 30, 4, "tint"),
    ),
    "microscope": (
        _y("-28,26 28,26 20,16 -20,16", "solid", True),
        _r(8, 2, 7, 16, 1, "main"),
        _r(-22, 2, 34, 6, 1, "main"),
        _r(-8, 2, 10, 4, 1, "tint"),
        _p("M -4 -30 L 10 -30 L 4 -6 L -10 -6 Z", "main"),
        _r(-3, -38, 12, 8, 2, "solid"),
        _r(-6, -8, 8, 7, 1, "solid"),
        _c(15, 10, 4, "solid"),
    ),
    "scan": (
        _p("M -28 -18 L -28 -28 L -18 -28", "main"),
        _p("M 18 -28 L 28 -28 L 28 -18", "main"),
        _p("M 28 18 L 28 28 L 18 28", "main"),
        _p("M -18 28 L -28 28 L -28 18", "main"),
        _l(-22, 0, 22, 0, "deep"),
    ),
    "mouse": (
        _e(-6, 6, 24, 15, "tint"),
        _c(18, 2, 12, "tint"),
        _e(-6, 6, 24, 15, "main"),
        _c(18, 2, 12, "main"),
        _c(14, -9, 6, "main"),
        _c(24, -1, 2, "deep"),
        _p("M -29 8 C -38 4 -40 -8 -32 -12", "main"),
        _l(-12, 20, -12, 27, "main"),
        _l(2, 20, 2, 27, "main"),
    ),
    "cell": (
        _c(0, 0, 26, "main"),
        _c(-2, -2, 11, "tint"),
        _c(12, 10, 4, "tint"),
        _c(-14, 12, 3, "tint"),
    ),
    "dna": (
        _p("M -12 -32 C 12 -20 -12 -8 12 4", "main"),
        _p("M 12 -32 C -12 -20 12 -8 -12 4", "main"),
        _p("M -12 4 C 12 16 -12 28 12 34", "main"),
        _p("M 12 4 C -12 16 12 28 -12 34", "main"),
        _l(-6, -24, 6, -24, "deep"),
        _l(-3, -4, 3, -4, "deep"),
        _l(-6, 20, 6, 20, "deep"),
    ),
    "protein": (
        _c(-16, 4, 13, "tint"),
        _c(4, -8, 13, "tint"),
        _c(16, 14, 11, "tint"),
        _c(-16, 4, 13, "main"),
        _c(4, -8, 13, "main"),
        _c(16, 14, 11, "main"),
    ),
    "syringe": (
        _r(-8, -22, 16, 34, 2, "main"),
        _r(-4, -32, 8, 12, 1, "solid"),
        _r(-12, -22, 24, 5, 1, "solid"),
        _l(0, 12, 0, 32, "main"),
        _p("M -6 -6 L 6 -6 L 6 11 L -6 11 Z", "tint"),
    ),
    "magnet": (
        _p("M -22 -26 L -22 8 A 22 22 0 0 0 22 8 L 22 -26", "main"),
        _l(-22, -26, -10, -26, "solid"),
        _l(10, -26, 22, -26, "solid"),
        _l(-22, -26, -22, -10, "line"),
        _l(22, -26, 22, -10, "line"),
    ),
    "filter": (
        _p("M -26 -24 L 26 -24 L 4 8 L 4 22 L -4 22 L -4 8 Z", "main"),
        _l(-18, -12, 18, -12, "deep"),
        _c(0, 30, 3, "tint"),
    ),
    "membrane": (
        _r(-30, -18, 60, 36, 2, "main"),
        _c(-18, -6, 3, "tint"), _c(-4, 4, 3, "tint"), _c(10, -8, 3, "tint"),
        _c(20, 6, 3, "tint"), _c(2, -12, 3, "tint"),
    ),
    "waste": (
        _p("M -20 -20 L 20 -20 L 16 30 L -16 30 Z", "main"),
        _r(-24, -28, 48, 8, 2, "solid"),
        _l(-8, -8, 6, 20, "deep"),
        _l(2, -8, -4, 8, "deep"),
    ),
    "timer": (
        _c(0, 4, 26, "main"),
        _l(0, 4, 0, -12, "deep"),
        _l(0, 4, 12, 10, "deep"),
        _r(-6, -34, 12, 6, 2, "solid"),
    ),
    "thermometer": (
        _r(-5, -30, 10, 44, 5, "main"),
        _c(0, 20, 10, "tint"),
        _l(-9, -14, -2, -14, "deep"),
        _l(-9, -2, -2, -2, "deep"),
        _l(-9, 8, -2, 8, "deep"),
    ),
    "vortex": (
        _r(-24, 14, 48, 16, 4, "solid"),
        _c(0, 6, 11, "tint"),
        _p("M -22 -14 A 22 14 0 1 0 22 -14", "line"),
        _y("18,-18 26,-14 18,-10", "line"),
    ),
    "pcr": (
        _r(-30, -6, 60, 34, 4, "main"),
        _r(-24, -2, 30, 12, 2, "tint"),
        _c(-20, 22, 2, "solid"), _c(-12, 22, 2, "solid"), _c(-4, 22, 2, "solid"),
        _r(12, 0, 12, 10, 1, "deep"),
    ),
    "sequencer": (
        _r(-30, -26, 60, 52, 4, "main"),
        _l(-20, -16, -20, 16, "deep"),
        _l(-12, -16, -12, 16, "deep"),
        _l(-4, -16, -4, 16, "deep"),
        _r(6, -16, 18, 32, 2, "tint"),
    ),
    "computer": (
        _r(-28, -26, 56, 36, 3, "main"),
        _l(-14, 10, -14, 18, "main"),
        _l(14, 10, 14, 18, "main"),
        _l(-20, 18, 20, 18, "main"),
        _l(-20, -14, 8, -14, "deep"),
        _l(-20, -6, 16, -6, "deep"),
        _l(-20, 2, 0, 2, "deep"),
    ),
    "server": (
        _r(-26, -30, 52, 18, 2, "main"),
        _r(-26, -8, 52, 18, 2, "main"),
        _r(-26, 14, 52, 18, 2, "main"),
        _c(-18, -21, 2.5, "solid"), _c(-18, 1, 2.5, "solid"), _c(-18, 23, 2.5, "solid"),
    ),
    "robot": (
        _r(-16, 20, 32, 12, 3, "solid"),
        _l(0, 20, 0, 0, "main"),
        _l(0, 0, 22, -16, "main"),
        _c(0, 0, 5, "solid"),
        _l(22, -16, 28, -26, "main"),
        _l(22, -16, 34, -12, "main"),
    ),
    "conveyor": (
        _r(-32, 6, 64, 10, 4, "main"),
        _c(-20, 20, 5, "solid"), _c(0, 20, 5, "solid"), _c(20, 20, 5, "solid"),
        _r(-22, -12, 16, 14, 2, "tint"),
        _r(6, -12, 16, 14, 2, "tint"),
    ),
    "graph_bar": (
        _l(-28, 26, 28, 26, "deep"),
        _l(-28, 26, -28, -24, "deep"),
        _r(-20, 4, 10, 22, 1, "solid"),
        _r(-6, -8, 10, 34, 1, "solid"),
        _r(8, -18, 10, 44, 1, "tint"),
    ),
    "graph_line": (
        _l(-28, 26, 28, 26, "deep"),
        _l(-28, 26, -28, -24, "deep"),
        _y("-24,14 -12,-4 0,2 12,-16 24,-8", "main"),
        _c(-12, -4, 3, "solid"), _c(12, -16, 3, "solid"),
    ),
    "cycle": (
        _p("M -22 -6 A 22 22 0 0 1 18 -14", "main"),
        _p("M 22 6 A 22 22 0 0 1 -18 14", "main"),
        _y("14,-22 22,-14 12,-10", "main"),
        _y("-14,22 -22,14 -12,10", "main"),
    ),
    "light": (
        _c(0, -6, 18, "tint"),
        _c(0, -6, 18, "main"),
        _l(-6, 14, 6, 14, "deep"),
        _l(-8, 22, 8, 22, "deep"),
        _l(0, -34, 0, -28, "line"),
        _l(-24, -14, -18, -10, "line"),
        _l(24, -14, 18, -10, "line"),
    ),
}


def glyph_names() -> list[str]:
    """全部可用的图标名（排序后，供 ``--list-icons`` 与报错提示用）。"""
    return sorted(GLYPHS)


def _role_style(role: str, tone: Tone) -> tuple[str, str, float]:
    """把语义角色映射成具体颜色。

    只认表里这七个角色。写错了**不报错也不静默**：按轮廓色画，至少还看得见一个形状
    —— 这个模块是给 40 多个图标共用的，一个拼错的角色不该让整张图的生成失败。
    """
    if role == "solid":
        return tone.main, "none", 0.0
    if role == "tint":
        return tone.tint, "none", 0.0
    if role == "mid":
        return tone.line, "none", 0.0
    if role == "white":
        return "#FFFFFF", "none", 0.0
    if role == "deep":
        return "none", tone.deep, 1.0
    if role == "line":
        return "none", tone.line, 0.85
    return "none", tone.main, 1.0


def draw_glyph(
    part: Callable[[str], None],
    cx: float,
    cy: float,
    name: str,
    size: float,
    tone: Tone,
) -> bool:
    """在 (cx, cy) 画一个装置图标，边长 ``size``。画出来返回 True，认不得返回 False。

    ``part`` 是"往当前图层追加一段 SVG"的回调（渲染器传的是 ``ctx.parts.append``），
    这样这个模块不必知道渲染器的上下文类型，也能被单独测试（收集字符串即可）。
    """
    ops = GLYPHS.get(name)
    if not ops:
        return False
    k = size / 100.0
    stroke = size * 0.055
    body: list[str] = []
    for op in ops:
        kind = op[0]
        role = op[-1] if kind != "y" else op[2]
        fill, stroke_color, width = _role_style(role, tone)
        if kind == "r":
            _, x, y, w, h, rx, _role = op
            body.append(
                f'<rect x="{x:.1f}" y="{y:.1f}" width="{w:.1f}" height="{h:.1f}" '
                f'rx="{rx:.1f}" fill="{fill}" stroke="{stroke_color}" '
                f'stroke-width="{stroke:.2f}"/>'
            )
        elif kind == "c":
            _, px, py, r, _role = op
            body.append(
                f'<circle cx="{px:.1f}" cy="{py:.1f}" r="{r:.1f}" fill="{fill}" '
                f'stroke="{stroke_color}" stroke-width="{stroke:.2f}"/>'
            )
        elif kind == "e":
            _, px, py, rx, ry, _role = op
            body.append(
                f'<ellipse cx="{px:.1f}" cy="{py:.1f}" rx="{rx:.1f}" ry="{ry:.1f}" '
                f'fill="{fill}" stroke="{stroke_color}" stroke-width="{stroke:.2f}"/>'
            )
        elif kind == "l":
            _, x1, y1, x2, y2, _role = op
            body.append(
                f'<path d="M {x1:.1f} {y1:.1f} L {x2:.1f} {y2:.1f}" fill="none" '
                f'stroke="{stroke_color if stroke_color != "none" else fill}" '
                f'stroke-width="{stroke * width:.2f}" stroke-linecap="round"/>'
            )
        elif kind == "p":
            _, d, _role = op
            body.append(
                f'<path d="{d}" fill="{fill}" stroke="{stroke_color}" '
                f'stroke-width="{stroke * max(width, 0.6):.2f}" '
                f'stroke-linejoin="round" stroke-linecap="round"/>'
            )
        elif kind == "y":
            _, points, _role, closed = op
            trail = " L ".join(p.replace(",", " ") for p in points.split()[1:])
            d = f"M {points.split()[0].replace(',', ' ')} L {trail}"
            body.append(
                f'<path d="{d}" fill="{fill if closed else "none"}" '
                f'stroke="{stroke_color if stroke_color != "none" else fill}" '
                f'stroke-width="{stroke * max(width, 0.6):.2f}" stroke-linecap="round" '
                f'stroke-linejoin="round"/>'
            )
    part(
        f'<g transform="translate({cx:.1f} {cy:.1f}) scale({k:.4f})">'
        + "".join(body)
        + "</g>"
    )
    return True
