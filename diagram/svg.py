"""技术路线图 → SVG（纯字符串拼装，无第三方依赖）。

## 为什么手写 SVG，而不是 matplotlib / HTML 截图 / 绘图软件

| 方案 | 结论 | 原因 |
|---|---|---|
| matplotlib | 否 | 多列嵌套卡片、圆角药丸、CJK 折行全靠手算，且默认字体集里没有中文字形，论文里会出豆腐块 |
| HTML + 无头浏览器截图 | 否 | 产出是位图：放大就糊、正文改一个字要重截；而且本仓库没有可用的浏览器和 cairo 工具链（实测 playwright / cairosvg 都不在环境里） |
| Illustrator / Figma | 否 | 图只能由画它的人维护。内容要来自数据（识别结果 / spec 文件） |
| **手写 SVG** | **是** | 矢量（期刊要 300dpi 以上，矢量天然满足）、文本可选中可替换、单文件、任何系统打开都不缺字、Word / LaTeX / PPT 直接嵌 |

## 版式引擎怎么算

坐标系只有一个：左上角原点，单位就是"pt"，整张图的 ``viewBox`` 宽度由 spec 的
``width`` 决定（默认 1680），所有字号、间距都按 ``scale = width / 1680`` 等比缩放。
这样"换宽度"不会破坏版式比例 —— 论文单栏（约 8.4cm）和双栏（17cm）用的是同一张图。

竖向是**两级高度**：

1. 先算每块内容需要多高（文字按"中文字宽≈字号、西文≈0.52×字号"估算折行）；
2. 再按"表头条 → 主体若干行 → 结论带 → 通栏小字"的顺序累加，行与行之间留 18pt
   给连接箭头。

行内高度取该行各列的最大值 —— 同行等高是版式的基本要求，否则箭头会歪。

## 三个刻意的取舍

1. **不做自动缩字**：内容放不下时宁可让图变高，也不缩小字号。论文里 7pt 以下的
   中文基本不可读，缩字等于把问题藏起来。
2. **不用阴影和渐变**：印刷会出摩尔纹，灰度转换后也会脏。层次靠描边和浅底区分。
3. **箭头只画"相邻行之间"**：跨行连线在密集版式里必然穿过卡片，读者会把交叉点
   当成连接点。跨行的语义用编号顺序表达。
"""

from __future__ import annotations

import base64
import html
from dataclasses import dataclass
from typing import Any

from diagram import palette as pal
from diagram.glyphs import draw_glyph
from diagram.spec import Cell, Column, Panel, Roadmap, SpecError
from diagram.theme import Style, style_for

__all__ = ["measure", "physical", "render", "svg_document"]

#: 中文字体栈：Windows 用雅黑，macOS 用苹方，Linux / 投稿系统用思源黑体。
#: 三个都缺时退到 sans-serif（此时中文会走系统默认，仍能显示，只是字重不齐）。
_FONT = "'Microsoft YaHei','PingFang SC','Noto Sans SC','Source Han Sans SC',sans-serif"

#: 版式基准宽度（单位 = "设计稿上的 pt"）。所有字号、间距都写成"在这个宽度下的值"，
#: 再按 ``scale = width / _DESIGN_W`` 等比放大。
#:
#: 这个数是**从论文排版倒推出来**的，不是随手定的：正文基准 11 单位，占比 11/840 =
#: 1.31%；双栏插图宽 17cm = 482pt，于是正文印出来是 11 × 482 / 840 ≈ 6.3pt —— 正好是
#: 论文图内文字的下限（小五 9pt 太挤放不下三列，6pt 是密集版式的地板）。
#:
#: 之前取 1680 时占比只有 0.65%，17cm 印出来 3.2pt，字全糊在一起。**想改字大小时改
#: 这个数，别去改每处的 11 / 14.5**：散着改必然漏，漏掉的那处就在图里溢出。
_DESIGN_W = 840

#: 行距：正文 1.55（中文需要比西文松），标题 1.3。
_LH = 1.55
_LH_TIGHT = 1.3

#: 正文基准字号（``_DESIGN_W`` 单位下的 11 单位）。只给 ``physical()`` 折算实体磅数用，
#: 真正画字的地方一律写 ``s * 11``，两边必须一起改。
_BODY_SIZE = 11.0

#: 1cm = 28.3465pt（TeX 的 bp ≈ 29.0，差 2%，论文里可忽略）。
_PT_PER_CM = 28.3465


def esc(text: str) -> str:
    """XML 转义。用户内容里出现 ``&`` / ``<`` 时不能让整份 SVG 变成非法 XML。"""
    return html.escape(str(text), quote=True)


# ---------------------------------------------------------------- 文字度量


def char_width(ch: str, size: float) -> float:
    """单个字符的估算宽度（pt）。

    中文/全角 ≈ 1em，西文 ≈ 0.52em，空格 ≈ 0.28em。这不是排版级精确值，
    但足够决定折行 —— 真正的字形宽度由浏览器/PDF 渲染器算，这里只要不溢出。
    """
    if ch in " \t":
        return size * 0.28
    if ord(ch) < 128:
        return size * 0.52
    return size


def text_width(text: str, size: float) -> float:
    """整串文字的估算宽度。"""
    return sum(char_width(ch, size) for ch in text)


def wrap(text: str, size: float, max_width: float) -> list[str]:
    """按可用宽度折行；中文逐字断，西文优先在空格处断。

    为什么不按固定字数折：同一行里混着「PDAC」「P=0.6」这类西文时，按字数折会
    让中文行短一截、西文行溢出。这里按像素宽度算，两类字符混排也稳。
    """
    if max_width <= 0:
        return [text]
    lines: list[str] = []
    current = ""
    width = 0.0
    for ch in text:
        w = char_width(ch, size)
        if width + w > max_width and current:
            # 西文单词尽量不从中间断开：回退到最后一个空格
            if ch.isascii() and ch.isalnum() and " " in current:
                head, _, tail = current.rpartition(" ")
                lines.append(head)
                current = tail + ch
                width = text_width(current, size)
                continue
            lines.append(current)
            current, width = ch, w
            continue
        current += ch
        width += w
    if current:
        lines.append(current)
    return lines or [""]


# ---------------------------------------------------------------- 图元


@dataclass
class _Ctx:
    """渲染上下文：缩放系数、画布尺寸、外观风格、已产出的片段。"""

    scale: float
    width: float
    parts: list[str]
    style: Style
    #: ``image.path`` 的解析基准目录（spec 文件所在目录）。空串 = 当前工作目录。
    base_dir: str = ""

    def px(self, value: float) -> float:
        """把"基准宽度下的 pt"换算成当前画布单位。"""
        return value * self.scale

    def r(self, base: float) -> float:
        """圆角：基准值 × 风格的圆角倍率（有的风格要硬朗、有的要圆润）。"""
        return self.scale * base * self.style.radius

    def tone(self, accent: str) -> pal.Tone:
        """槽位 → 颜色。渲染器里不出现任何色值，全走这里。"""
        return self.style.tone(accent)

    def ink(self, key: str) -> str:
        return self.style.ink[key]


def _rect(
    ctx: _Ctx, x: float, y: float, w: float, h: float, *,
    rx: float, fill: str, stroke: str = "none", sw: float = 1.0, opacity: float | None = None,
) -> None:
    extra = f' opacity="{opacity}"' if opacity is not None else ""
    ctx.parts.append(
        f'<rect x="{x:.1f}" y="{y:.1f}" width="{w:.1f}" height="{h:.1f}" '
        f'rx="{rx:.1f}" fill="{fill}" stroke="{stroke}" stroke-width="{sw:.1f}"{extra}/>'
    )


def _text(
    ctx: _Ctx, x: float, y: float, text: str, size: float, *,
    fill: str, weight: int = 400, anchor: str = "start", opacity: float | None = None,
) -> None:
    if not text:
        return
    extra = f' opacity="{opacity}"' if opacity is not None else ""
    ctx.parts.append(
        f'<text x="{x:.1f}" y="{y:.1f}" font-size="{size:.1f}" font-family="{_FONT}" '
        f'font-weight="{weight}" fill="{fill}" text-anchor="{anchor}"{extra}>{esc(text)}</text>'
    )


def _lines(
    ctx: _Ctx, x: float, y: float, lines: list[str], size: float, *,
    fill: str, weight: int = 400, lh: float = _LH, anchor: str = "start",
) -> float:
    """画多行文字，返回最后一行的基线（便于接下一段）。"""
    step = size * lh
    for i, line in enumerate(lines):
        _text(ctx, x, y + i * step, line, size, fill=fill, weight=weight, anchor=anchor)
    return y + (len(lines) - 1) * step


def _arrow_down(ctx: _Ctx, x: float, y1: float, y2: float, color: str) -> None:
    """竖向箭头（行列之间）。头是独立三角形，避免依赖 marker 定义。

    三种风格：``line`` 细杆 + 实心头；``chevron`` 只画一个开口的 V（更轻，密集版面
    下不抢眼）；``block`` 粗短杆 + 大实心头（海报感）。
    """
    if y2 - y1 < 8:
        return
    head = ctx.px(7)
    style = ctx.style.arrow
    if style == "chevron":
        ctx.parts.append(
            f'<path d="M {x - head * 0.8:.1f} {y2 - head:.1f} L {x:.1f} {y2:.1f} '
            f'L {x + head * 0.8:.1f} {y2 - head:.1f}" stroke="{color}" '
            f'stroke-width="{ctx.px(1.6):.2f}" fill="none" stroke-linecap="round" '
            f'stroke-linejoin="round"/>'
        )
        return
    if style == "block":
        ctx.parts.append(
            f'<rect x="{x - ctx.px(1.6):.1f}" y="{y1:.1f}" width="{ctx.px(3.2):.1f}" '
            f'height="{y2 - head - y1:.1f}" rx="{ctx.px(1.6):.1f}" fill="{color}"/>'
            f'<path d="M {x - head * 0.75:.1f} {y2 - head:.1f} '
            f'L {x + head * 0.75:.1f} {y2 - head:.1f} L {x:.1f} {y2:.1f} Z" fill="{color}"/>'
        )
        return
    ctx.parts.append(
        f'<path d="M {x:.1f} {y1:.1f} L {x:.1f} {y2 - head:.1f}" stroke="{color}" '
        f'stroke-width="{ctx.px(1.4):.2f}" fill="none" stroke-linecap="round"/>'
        f'<path d="M {x - head * 0.55:.1f} {y2 - head:.1f} L {x + head * 0.55:.1f} {y2 - head:.1f} '
        f'L {x:.1f} {y2:.1f} Z" fill="{color}"/>'
    )


def _arrow_right(ctx: _Ctx, x1: float, x2: float, y: float, color: str) -> None:
    """横向箭头（结论带三块之间）。"""
    if x2 - x1 < 10:
        return
    head = ctx.px(8)
    style = ctx.style.arrow
    if style == "chevron":
        ctx.parts.append(
            f'<path d="M {x2 - head:.1f} {y - head * 0.8:.1f} L {x2:.1f} {y:.1f} '
            f'L {x2 - head:.1f} {y + head * 0.8:.1f}" stroke="{color}" '
            f'stroke-width="{ctx.px(1.8):.2f}" fill="none" stroke-linecap="round" '
            f'stroke-linejoin="round"/>'
        )
        return
    if style == "block":
        ctx.parts.append(
            f'<rect x="{x1:.1f}" y="{y - ctx.px(1.8):.1f}" width="{x2 - head - x1:.1f}" '
            f'height="{ctx.px(3.6):.1f}" rx="{ctx.px(1.8):.1f}" fill="{color}"/>'
            f'<path d="M {x2 - head:.1f} {y - head * 0.75:.1f} L {x2 - head:.1f} '
            f'{y + head * 0.75:.1f} L {x2:.1f} {y:.1f} Z" fill="{color}"/>'
        )
        return
    ctx.parts.append(
        f'<path d="M {x1:.1f} {y:.1f} L {x2 - head:.1f} {y:.1f}" stroke="{color}" '
        f'stroke-width="{ctx.px(1.6):.2f}" fill="none" stroke-linecap="round"/>'
        f'<path d="M {x2 - head:.1f} {y - head * 0.55:.1f} L {x2 - head:.1f} {y + head * 0.55:.1f} '
        f'L {x2:.1f} {y:.1f} Z" fill="{color}"/>'
    )


# ---------------------------------------------------------------- 图标

#: 极简线框图标：只用直线与圆弧，不引字体也不引位图。
#: 论文里图标只是"一眼分得清"，细节越多越像剪贴画。
_ICONS: dict[str, str] = {
    # 人：头 + 肩
    "person": "M -3.0 1.2 A 3.2 3.2 0 1 1 3.0 1.2 M -5.4 6.4 C -5.4 3.4 -3.0 2.6 0 2.6 "
              "C 3.0 2.6 5.4 3.4 5.4 6.4",
    # 文档：矩形 + 折角
    "doc": "M -3.6 -5.2 L 1.6 -5.2 L 3.8 -3.0 L 3.8 5.2 L -3.6 5.2 Z M 1.6 -5.2 L 1.6 -3.0 L 3.8 -3.0",
    # 图像：框 + 山 + 日
    "image": "M -4.6 -3.8 H 4.6 V 3.8 H -4.6 Z M -4.6 2.2 L -1.2 -1.4 L 1.6 1.6 L 3.0 0.4 L 4.6 2.2"
             " M 1.0 -2.2 A 0.9 0.9 0 1 1 1.0 -2.3",
    # 烧瓶：颈 + 底
    "flask": "M -1.6 -5.0 H 1.6 M -1.1 -5.0 V -1.4 L -4.4 4.6 H 4.4 L 1.1 -1.4 V -5.0 M -2.4 2.0 H 2.4",
    # 手术刀：柄 + 刃
    "scalpel": "M -4.6 4.6 L 0.4 -0.4 M 0.4 -0.4 L 4.4 -4.6 L 4.8 -4.2 L 0.8 -0.2 Z",
    # 数据库：三叠盘
    "db": "M -4.4 -3.2 C -4.4 -4.6 4.4 -4.6 4.4 -3.2 C 4.4 -1.8 -4.4 -1.8 -4.4 -3.2 Z"
          " M -4.4 -3.2 V 3.2 C -4.4 4.6 4.4 4.6 4.4 3.2 V -3.2"
          " M -4.4 0 C -4.4 1.4 4.4 1.4 4.4 0",
    # 对勾
    "check": "M -4.2 0.4 L -1.4 3.4 L 4.4 -3.4",
    # 齿轮：圆 + 四点
    "gear": "M 0 -2.2 A 2.2 2.2 0 1 1 0 2.2 A 2.2 2.2 0 1 1 0 -2.2"
            " M 0 -5.0 V -3.4 M 0 3.4 V 5.0 M -5.0 0 H -3.4 M 3.4 0 H 5.0",
}


def _icon(ctx: _Ctx, cx: float, cy: float, name: str, size: float, color: str) -> None:
    """在 (cx, cy) 画一个线框图标；认不得的图标画一个圆点（不报错）。

    图标认不得就不画，会让版面的"每块都有图标"的节奏断掉；画个圆点至少保持
    节奏一致，而且不会误导人以为那个圆点有别的含义。
    """
    path = _ICONS.get(name)
    k = size / 12.0
    if not path:
        ctx.parts.append(f'<circle cx="{cx:.1f}" cy="{cy:.1f}" r="{size * 0.16:.1f}" fill="{color}"/>')
        return
    ctx.parts.append(
        f'<g transform="translate({cx:.1f} {cy:.1f}) scale({k:.3f})">'
        f'<path d="{path}" fill="none" stroke="{color}" stroke-width="1.35" '
        f'stroke-linecap="round" stroke-linejoin="round"/></g>'
    )


# ---------------------------------------------------------------- 高度预算


def _para_height(lines: int, size: float, lh: float = _LH) -> float:
    """n 行文字的占高。n=0 时为 0（不留空）。"""
    return 0 if lines <= 0 else size * lh * (lines - 1) + size * 1.15


def _cell_lines(cell: Cell, size: float, max_width: float) -> tuple[list[str], list[list[str]]]:
    """把 cell 的正文折成行：返回 (引导词行, 每段的行列表)。"""
    head = [cell.header] if cell.header else []
    paras = [wrap(text, size, max_width) for text in cell.paragraphs]
    paras += [wrap(f"· {item}", size, max_width) for item in cell.bullets]
    return head, paras


def _chips_layout(
    chips: list[str], size: float, max_width: float, chip_h: float, gap: float,
) -> list[list[tuple[str, float]]]:
    """把 chips 排成若干行，返回每行的 (文字, 宽度)。

    量高与绘制共用这一个函数 —— 各写一套的后果是"算的时候放得下、画的时候
    被挤出去"，而那排 chip 会静默消失（图上少一个标签，没人会去数）。
    """
    rows: list[list[tuple[str, float]]] = []
    line: list[tuple[str, float]] = []
    used = 0.0
    for chip in chips:
        w = text_width(chip, size) + size * 2.6
        add = w if not line else w + gap
        if line and used + add > max_width:
            rows.append(line)
            line, used, add = [], 0.0, w
        line.append((chip, w))
        used += add
    if line:
        rows.append(line)
    _ = chip_h
    return rows


# ---------------------------------------------------------------- 新零件：装置链 / 说明框 / 分叉 / 贴图
#
# 这四块是"protocol 图"和"矩阵图"的分水岭。共同的一条纪律：**量高与绘制必须共用
# 同一个 layout 函数**。早先 chips 就因为两边各算一遍，导致算得下、画不下，整排标签
# 静默消失；这四个零件元素更多，同源更不能省。

#: 装置图标边长、图标下方标签字号、环与环之间的小箭头宽度、一个环的最小宽度。
_STEP_ICON = 34.0
_STEP_LABEL = 11.0
_STEP_ARROW = 13.0
_STEP_MIN = 58.0
#: 单环宽度上限：一格只有一个装置时不能把它拉满整格，否则图看着像"空框里
#: 漂着一个图标"。宁可让链条居中留白，也不要每一步都横跨整张纸。
_STEP_MAX = 96.0


def _steps_layout(cell: Cell, inner_w: float, s: float) -> tuple[list[list[Any]], float, float]:
    """把装置链排成若干「行」，返回 (每行的 step 列表, 单环宽度, 总高)。

    一行放不下就换行，**不缩字号也不丢环** —— 与 chips 同一条规矩。窄格里（四列版式）
    会退化成每个环独占一行，难看但完整；丢一个环才是真的错。
    """
    steps = cell.steps
    if not steps:
        return [], 0.0, 0.0
    arrow = s * _STEP_ARROW
    per = 1
    while per < len(steps):
        width = (inner_w - per * arrow) / (per + 1)
        if width < s * _STEP_MIN:
            break
        per += 1
    step_w = min((inner_w - (per - 1) * arrow) / per, s * _STEP_MAX)
    bars = [steps[i : i + per] for i in range(0, len(steps), per)]

    icon = s * _STEP_ICON
    label = s * _STEP_LABEL
    bar_heights: list[float] = []
    for bar in bars:
        tallest = 0.0
        for step in bar:
            h = icon + s * 4
            if step.label:
                h += _para_height(len(wrap(step.label, label, step_w - s * 4)), label, _LH_TIGHT)
            if step.sub:
                h += label * 1.15
            tallest = max(tallest, h)
        bar_heights.append(tallest)
    total = sum(bar_heights) + (len(bars) - 1) * s * 8
    return bars, step_w, total


def _draw_steps(ctx: _Ctx, x: float, y: float, inner_w: float, cell: Cell, tone: pal.Tone) -> float:
    """画装置链，返回占用高度。"""
    s = ctx.scale
    bars, step_w, total = _steps_layout(cell, inner_w, s)
    if not bars:
        return 0.0
    arrow = s * _STEP_ARROW
    icon = s * _STEP_ICON
    label = s * _STEP_LABEL
    cy = y
    for bar in bars:
        # 每行按自己的环数居中：两环的行不该被拉到格子两端，一环的行也不该
        # 孤零零贴在左边。量高仍走 _steps_layout，这里只改横向落点。
        chain_w = len(bar) * step_w + (len(bar) - 1) * arrow
        left = x + (inner_w - chain_w) / 2
        tallest = 0.0
        for i, step in enumerate(bar):
            cx = left + i * (step_w + arrow) + step_w / 2
            _device(ctx, cx, cy + icon / 2, step.icon, icon, tone)
            ty = cy + icon + s * 4
            lines = wrap(step.label, label, step_w - s * 4) if step.label else []
            if lines:
                bottom = _lines(ctx, cx, ty + label * 0.9, lines, label, fill=ctx.ink("body"),
                                anchor="middle", lh=_LH_TIGHT)
                ty = bottom + label * 1.05
            if step.sub:
                _text(ctx, cx, ty + label * 0.85, step.sub, label * 0.92,
                      fill=ctx.ink("muted"), anchor="middle")
                ty += label * 1.15
            if i + 1 < len(bar):
                _arrow_right(ctx, left + i * (step_w + arrow) + step_w + s * 1.5,
                             left + (i + 1) * (step_w + arrow) - s * 1.5,
                             cy + icon / 2, tone.main)
            tallest = max(tallest, ty - cy)
        cy += tallest + s * 8
    return total


def _device(ctx: _Ctx, cx: float, cy: float, name: str, size: float, tone: pal.Tone) -> None:
    """画一个装置图标：先试装置库（线框 + 填充），再试老的 8 个线框，最后画个点。

    三级回退是为了"写错名字不要让整张图生不出来"：图标名字是手写的，写错一个字母
    就 abort 整篇论文的插图，代价远大于画个圆点。
    """
    if name and draw_glyph(ctx.parts.append, cx, cy, name, size, tone):
        return
    _icon(ctx, cx, cy, name, size, tone.main)


#: 说明框占的宽度（设计单位）。够放"50 mM Tris pH 8.0"这一行不折行。
_NOTE_W = 165.0


def _note_width(roadmap: Roadmap, width: float, s: float) -> float:
    """整张图右侧要给说明框留多宽。没有任何一行带 note 时返回 0。

    这是**全局**决定而不是逐行决定：如果只给带 note 的那几行缩列宽，
    同一列在不同行里的位置就对不齐，整张图会看着歪。
    """
    if not any(row.note for row in roadmap.rows):
        return 0.0
    return min(s * _NOTE_W, width * 0.30)


#: 说明框的字号（相对缩放系数）。比正文小一档——它是注解，不该和正文抢注意力；
#: 也不能更小：再小一行只放得下 8 个字，条目折成三四行反而把行高顶起来。
_NOTE_TITLE = 10.0
_NOTE_BODY = 9.0


def _note_height(note, note_w: float, s: float) -> float:
    """说明框的高度：标题 + 逐条折行。与 ``_draw_note`` 同源。"""
    pad = s * 7
    body = s * _NOTE_BODY
    height = pad * 2
    if note.title:
        height += _para_height(len(wrap(note.title, s * _NOTE_TITLE, note_w - pad * 2)),
                               s * _NOTE_TITLE, _LH_TIGHT)
        height += s * 3
    for item in note.items:
        height += _para_height(len(wrap(f"· {item}", body, note_w - pad * 2)), body) + s * 2
    return height


def _draw_note(ctx: _Ctx, x: float, y: float, w: float, h: float, note, tone: pal.Tone) -> None:
    """画参数说明框：浅底 + 左侧色条 + 标题 + 条目。"""
    s = ctx.scale
    pad = s * 7
    body = s * _NOTE_BODY
    _rect(ctx, x, y, w, h, rx=ctx.r(7), fill=tone.tint, stroke=tone.line, sw=s * 0.9)
    _rect(ctx, x, y, s * 3, h, rx=s * 1.5, fill=tone.main)
    cy = y + pad
    if note.title:
        lines = wrap(note.title, s * _NOTE_TITLE, w - pad * 2)
        cy = _lines(ctx, x + pad, cy + s * 10, lines, s * _NOTE_TITLE, fill=tone.deep,
                    weight=700, lh=_LH_TIGHT) + s * 3
    for item in note.items:
        lines = wrap(f"· {item}", body, w - pad * 2)
        cy = _lines(ctx, x + pad, cy + body * 0.9, lines, body, fill=ctx.ink("body")) + s * 2


#: 分叉里"是 / 否"两个小标签的宽度、行高。
_BRANCH_TAG = 13.0
_BRANCH_ROW = 13.0


def _branch_layout(branch, inner_w: float, s: float) -> tuple[float, list[tuple[str, list[str], float]]]:
    """分叉版式：返回（总高, [(标签, 目标折行, 行高), …]）。

    版式是"菱形 + 上下两条带标签的去路"，不是真正的曲线路由。理由见 ``docs/已知边界.md``：
    行内自由路由一旦允许，就要处理交叉、避让、回流，那是流程图渲染器该干的事；
    这里只表达"这一步有个判断，两条路各去哪"。
    """
    text_w = inner_w - s * (18 + _BRANCH_TAG + _STEP_ARROW + 4)
    rows: list[tuple[str, list[str], float]] = []
    for label, target in (("是", branch.yes), ("否", branch.no)):
        if not target:
            continue
        lines = wrap(target, s * 10, max(text_w, s * 20))
        rows.append((label, lines, max(s * _BRANCH_ROW, _para_height(len(lines), s * 10))))
    # 问句自己占一行（在菱形右边），去路排在下面 —— 不把问句和去路挤在同一水平线上，
    # 那样问句长了会直接压到"是/否"标签上。
    body = sum(row[2] for row in rows) + max(0, len(rows) - 1) * s * 4
    return s * 16 + body, rows


def _draw_branch(ctx: _Ctx, x: float, y: float, inner_w: float, branch, tone: pal.Tone) -> float:
    """画行内分叉：菱形里写问句，右侧上下两条去路。"""
    s = ctx.scale
    height, rows = _branch_layout(branch, inner_w, s)
    navy = tone.deep
    # 菱形 + 问句：占自己的一行，问句在菱形右侧
    half = s * 6.5
    mid = y + s * 7
    ctx.parts.append(
        f'<path d="M {x + half:.1f} {mid - half:.1f} L {x + s * 13:.1f} {mid:.1f} '
        f'L {x + half:.1f} {mid + half:.1f} L {x:.1f} {mid:.1f} Z" '
        f'fill="{tone.tint}" stroke="{tone.main}" stroke-width="{s * 1.2:.2f}" '
        f'stroke-linejoin="round"/>'
    )
    q_lines = wrap(branch.question, s * 10, inner_w - s * 18)
    _lines(ctx, x + s * 18, y + s * 10.5, q_lines, s * 10, fill=navy,
           weight=700, lh=_LH_TIGHT)
    cy = y + s * 16
    for label, lines, row_h in rows:
        ty = cy + row_h / 2
        _rect(ctx, x + s * 18, ty - s * 5.5, s * _BRANCH_TAG, s * 11,
              rx=ctx.r(3), fill=tone.main)
        _text(ctx, x + s * 18 + s * _BRANCH_TAG / 2, ty + s * 3.4, label, s * 8.5,
              fill="#FFFFFF", anchor="middle")
        _arrow_right(ctx, x + s * 20 + s * _BRANCH_TAG,
                     x + s * 20 + s * _BRANCH_TAG + s * _STEP_ARROW, ty, tone.main)
        _lines(ctx, x + s * 22 + s * _BRANCH_TAG + s * _STEP_ARROW,
               ty - (len(lines) - 1) * s * 5, lines, s * 10, fill=ctx.ink("body"))
        cy += row_h + s * 4
    return height


#: PNG / JPEG 的文件头识别与宽高读取（不引 Pillow）。
def _image_probe(raw: bytes) -> tuple[str, int, int]:
    """从文件头判断格式并读出像素宽高。认不出就抛 SpecError。"""
    if raw[:8] == b"\x89PNG\r\n\x1a\n":
        if len(raw) < 24:
            raise SpecError("PNG 文件头不完整")
        width = int.from_bytes(raw[16:20], "big")
        height = int.from_bytes(raw[20:24], "big")
        return "image/png", width, height
    if raw[:2] == b"\xff\xd8":
        # JPEG：逐段扫到 SOFn，段内才有真实尺寸
        pos = 2
        while pos + 9 < len(raw):
            if raw[pos] != 0xFF:
                pos += 1
                continue
            marker = raw[pos + 1]
            if marker in (0xC0, 0xC1, 0xC2, 0xC3, 0xC5, 0xC6, 0xC7, 0xC9, 0xCA, 0xCB):
                height = int.from_bytes(raw[pos + 5 : pos + 7], "big")
                width = int.from_bytes(raw[pos + 7 : pos + 9], "big")
                return "image/jpeg", width, height
            if marker in (0xD8, 0xD9) or 0xD0 <= marker <= 0xD7:
                pos += 2
                continue
            length = int.from_bytes(raw[pos + 2 : pos + 4], "big")
            if length < 2:
                break
            pos += 2 + length
        raise SpecError("JPEG 里找不到 SOF 段，读不出尺寸")
    raise SpecError("只认 PNG / JPEG（文件头对不上）；其他格式请先转 PNG")


_FIGURE_CACHE: dict[tuple[str, int, float], tuple[str, int, int, str]] = {}


def _figure_info(base_dir: str, figure) -> tuple[str, int, int, str]:
    """读一次图片：返回 (MIME, 宽, 高)，并缓存 base64 结果（同一张图可能被引多次）。"""
    from pathlib import Path as _P

    target = (_P(base_dir or ".") / figure.path).resolve()
    try:
        stat = target.stat()
    except OSError:
        raise SpecError(f"贴图找不到：{figure.path}（相对 {base_dir or '.'} 找的）") from None
    key = (str(target), stat.st_size, stat.st_mtime)
    hit = _FIGURE_CACHE.get(key)
    if hit:
        return hit
    raw = target.read_bytes()
    mime, width, height = _image_probe(raw)
    if width <= 0 or height <= 0:
        raise SpecError(f"贴图尺寸不合法：{figure.path} 是 {width}×{height}")
    info = (mime, width, height, base64.b64encode(raw).decode())
    _FIGURE_CACHE[key] = info
    return info


def _figure_layout(figure, inner_w: float, s: float, base_dir: str = "") -> tuple[float, float]:
    """贴图的（宽, 高）：按 ``figure.width`` 取宽，再按原图长宽比定高。

    上限 ``s*130`` 是"一行别被一张图撑成一页"。超出就按高度反算宽度，长宽比不变。
    """
    _mime, pw, ph, _b64 = _figure_info(base_dir, figure)
    width = inner_w * figure.width
    height = width * ph / max(pw, 1)
    cap = s * 130
    if height > cap:
        height = cap
        width = height * pw / max(ph, 1)
    if figure.caption:
        height += s * 12
    return width, height


def _draw_figure(ctx: _Ctx, x: float, y: float, figure, tone: pal.Tone) -> float:
    """贴一张真实影像：细边框 + 等比 + 可选图注。返回占用高度。"""
    s = ctx.scale
    mime, _pw, _ph, b64 = _figure_info(ctx.base_dir, figure)
    width, height = _figure_layout(figure, ctx.width, s, ctx.base_dir)
    img_h = height - (s * 12 if figure.caption else 0)
    ctx.parts.append(
        f'<image x="{x:.1f}" y="{y:.1f}" width="{width:.1f}" height="{img_h:.1f}" '
        f'href="data:{mime};base64,{b64}" preserveAspectRatio="xMidYMid meet"/>'
    )
    _rect(ctx, x, y, width, img_h, rx=ctx.r(2), fill="none", stroke=tone.line, sw=s * 0.9)
    if figure.caption:
        _text(ctx, x + width / 2, y + img_h + s * 9, figure.caption, s * 8.5,
              fill=ctx.ink("muted"), anchor="middle")
    return height


def _cell_height(
    cell: Cell, size: float, max_width: float, pad: float, chip_h: float,
    s: float | None = None, base_dir: str = "",
) -> float:
    """一格占多高。**与 ``_draw_cell`` 必须同源**：这里少算一段，画的时候就压到边框上。

    ``max_width`` 是卡片内宽（已扣掉左右 padding）。``s`` 是缩放系数，省略时按字号反推
    （``size = s * 11``），两条路算出来的数字必须一样。
    """
    s = s if s is not None else size / 11.0
    head, paras = _cell_lines(cell, size, max_width)
    height = pad
    if head:
        height += _para_height(1, size, _LH_TIGHT) + size * 0.35
    if cell.steps:
        _bars, _w, steps_h = _steps_layout(cell, max_width, s)
        height += steps_h + size * 0.5
    for lines in paras:
        height += _para_height(len(lines), size) + size * 0.42
    # 这里每一段都必须和 ``_draw_cell`` 里的加法完全一致：少算 ``s*4`` 这几处间距，
    # 累计起来就是"图注落到卡片外面"。
    if cell.branch:
        branch_h, _rows = _branch_layout(cell.branch, max_width, s)
        height += s * 4 + branch_h + size * 0.5
    if cell.image:
        _w, figure_h = _figure_layout(cell.image, max_width, s, base_dir)
        height += s * 4 + figure_h + size * 0.5
    if cell.chips:
        rows = _chips_layout(cell.chips, size * 0.82, max_width, chip_h, size * 0.5)
        height += len(rows) * chip_h + (len(rows) - 1) * size * 0.5 + pad * 0.5
    return height + pad * 0.7


def _panel_chip_rows(panel: Panel, width: float, s: float) -> list[list[tuple[str, float]]]:
    """表头卡片里 chips 的排布（量高与绘制共用）。"""
    pad = s * 12
    return _chips_layout(panel.chips, s * 9.5, width - pad * 2, s * 19, s * 6)


@dataclass
class _Head:
    """表头那一块的排布结果。

    药丸里同时塞中文标题和右对齐的英文副题，宽度不够时必然打架。退让顺序固定：
    **先在药丸内右对齐 → 副标题落到药丸下面 → 标题折行**。不缩字号：同一条表头
    条上字号不一致，读者第一眼就会觉得"这张图排版坏了"。

    ``pill_h`` 为 0 表示这一种表头（``bar``）没有实底药丸，绘制方要据此换画法。
    """

    block_h: float          # 表头整块占高（含落到下面的副标题）
    pill_h: float           # agent 药丸高度；其它 kind / bar 变体为 0
    title_lines: list[str]
    sub_mode: str           # inline / below / none


def _panel_head(panel: Panel, width: float, s: float, style: Style) -> _Head:
    pad = s * 12
    title_size = s * 14.5
    sub_size = s * 8.5
    sub_gap = s * 8

    if panel.kind != "agent":
        # 「复杂病例」这类卡片不走药丸变体：它靠左上角的实心小方块识别，
        # 换成顶条会跟旁边的 agent 卡片混成一片。
        inner = width - pad * 2 - (s * 16 + s * 7)
        base = s * 11 + s * 16 + s * 9
        if not panel.subtitle:
            return _Head(base, 0.0, [panel.title], "none")
        need = text_width(panel.title, s * 14) + text_width(panel.subtitle, sub_size) + sub_gap
        if need <= inner:
            return _Head(base, 0.0, [panel.title], "inline")
        below = s * 11 + s * 16 + s * 4 + sub_size * 1.35 + s * 6
        return _Head(below, 0.0, [panel.title], "below")

    if style.header == "bar":
        # 无实底：一条彩色细带 + 深色标题。省高度，适合信息密的小图。
        inner = width - pad * 2 - s * 18
        lines = wrap(panel.title, s * 13.5, inner)
        head_h = s * 22 + (len(lines) - 1) * s * 13.5 * _LH_TIGHT
        block = s * 9 + s * 4 + head_h
        mode = "none"
        if panel.subtitle:
            need = text_width(lines[-1], s * 13.5) + text_width(panel.subtitle, sub_size) + sub_gap
            mode = "inline" if len(lines) == 1 and need <= inner else "below"
        if mode == "below":
            block += sub_size * 1.35 + s * 6
        return _Head(block, 0.0, lines, mode)

    # pill / block：只差圆角，几何完全一致
    inner = width - pad * 2 - s * 30 * 0.95
    lines = wrap(panel.title, title_size, inner)
    if len(lines) == 1:
        pill_h = s * 30
        if not panel.subtitle:
            mode = "none"
        elif text_width(panel.title, title_size) + text_width(panel.subtitle, sub_size) + sub_gap <= inner:
            mode = "inline"
        else:
            mode = "below"
    else:
        pill_h = s * 30 + (len(lines) - 1) * title_size * _LH_TIGHT
        mode = "below" if panel.subtitle else "none"

    block = s * 10 + pill_h + s * 10
    if mode == "below":
        block = s * 10 + pill_h + s * 4 + sub_size * 1.35 + s * 8
    return _Head(block, pill_h, lines, mode)


def _panel_height(panel: Panel, width: float, s: float, style: Style) -> float:
    """表头卡片的高度（宽度给定后由内容决定）。"""
    pad = s * 12
    body = s * 11
    height = _panel_head(panel, width, s, style).block_h

    inner = width - pad * 2
    if panel.bullets:
        indent = 0 if panel.kind == "agent" else s * 13
        for item in panel.bullets:
            height += _para_height(len(wrap(item, body, inner - indent)), body) + s * 5
    if panel.chips:
        rows = _panel_chip_rows(panel, width, s)
        height += s * 2 + len(rows) * s * 19 + (len(rows) - 1) * s * 5
    return height + pad


# ---------------------------------------------------------------- 各区块


def _draw_title(ctx: _Ctx, y: float, title: str, subtitle: str) -> float:
    s = ctx.scale
    x_mid = ctx.width / 2
    _text(ctx, x_mid, y + s * 30, title, s * 33, fill=ctx.ink("title"), weight=700, anchor="middle")
    y += s * 30 + s * 10
    if subtitle:
        ornament = ctx.style.ornament
        if ornament == "diamond":
            text = f"◆◆  {subtitle}  ◆◆"
        elif ornament == "bar":
            text = f"——  {subtitle}  ——"
        else:
            text = subtitle
        _text(ctx, x_mid, y + s * 14, text, s * 13.5, fill=ctx.ink("muted"), anchor="middle")
        y += s * 14 + s * 14
    return y + s * 6


def _draw_panels(ctx: _Ctx, y: float, panels: list[Panel], x0: float, width: float) -> float:
    """表头条：按 weight 分宽度，等高排列。返回条带底部 y。"""
    if not panels:
        return y
    s = ctx.scale
    gap = s * 12
    total = sum(p.weight for p in panels)
    avail = width - gap * (len(panels) - 1)
    widths = [avail * p.weight / total for p in panels]

    heights = [_panel_height(p, w, s, ctx.style) for p, w in zip(panels, widths, strict=True)]
    band = max(heights)

    x = x0
    for panel, w, _h in zip(panels, widths, heights, strict=True):
        tone = ctx.tone(panel.accent)
        _rect(ctx, x, y, w, band, rx=ctx.r(9), fill=tone.tint, stroke=tone.line, sw=s * 1.0)
        _draw_panel_content(ctx, x, y, w, panel, tone)
        x += w + gap
    return y + band


def _draw_panel_content(ctx: _Ctx, x: float, y: float, w: float, panel: Panel, tone: pal.Tone) -> None:
    s = ctx.scale
    pad = s * 12  # 与 _panel_height 一致：量高和绘制用同一个内边距
    head = _panel_head(panel, w, s, ctx.style)
    sub_size = s * 8.5
    sub_gap = s * 8

    if panel.kind == "agent":
        icon = panel.icon or "gear"
        if ctx.style.header == "bar":
            # 顶条变体：一条彩色细带 + 深色标题（省高度，信息密时用）
            _rect(ctx, x + pad, y + s * 9, w - pad * 2, s * 4, rx=ctx.r(2), fill=tone.main)
            _icon(ctx, x + pad + s * 8, y + s * 13 + s * 13, icon, s * 12, tone.main)
            text_x = x + pad + s * 18
            baseline = y + s * 13 + s * 16
            _lines(ctx, text_x, baseline, head.title_lines, s * 13.5,
                   fill=tone.deep, weight=700, lh=_LH_TIGHT)
            if head.sub_mode == "inline":
                _text(ctx, x + w - pad - sub_gap, baseline, panel.subtitle, sub_size,
                      fill=ctx.ink("muted"), anchor="end")
            elif head.sub_mode == "below":
                _text(ctx, text_x, y + s * 9 + s * 4 + s * 22 + sub_size, panel.subtitle,
                      sub_size, fill=ctx.ink("muted"))
        else:
            # 药丸 / 圆角块：彩色实底 + 白色标题（副标题优先右对齐，放不下就落到下面）
            radius = min(head.pill_h / 2, s * 15) if ctx.style.header == "pill" else ctx.r(7)
            _rect(ctx, x + pad, y + s * 10, w - pad * 2, head.pill_h, rx=radius, fill=tone.main)
            icon_cy = y + s * 10 + min(head.pill_h, s * 30) / 2
            _icon(ctx, x + pad + s * 15, icon_cy, icon, s * 13, "#FFFFFF")
            text_x = x + pad + s * 30 * 0.95
            baseline = y + s * 10 + (s * 30) * 0.63
            _lines(ctx, text_x, baseline, head.title_lines, s * 14.5,
                   fill="#FFFFFF", weight=700, lh=_LH_TIGHT)
            if head.sub_mode == "inline":
                _text(ctx, x + w - pad - sub_gap, baseline, panel.subtitle, sub_size,
                      fill="#FFFFFF", anchor="end", opacity=0.9)
            elif head.sub_mode == "below":
                _text(ctx, text_x, y + s * 10 + head.pill_h + s * 4 + sub_size * 0.95,
                      panel.subtitle, sub_size, fill=ctx.ink("muted"))
    else:
        # 实心小方块 + 深色标题（"复杂病例"这类）
        box = s * 16
        _rect(ctx, x + pad, y + s * 11, box, box, rx=ctx.r(4), fill=tone.main)
        _icon(ctx, x + pad + box / 2, y + s * 11 + box / 2, panel.icon or "person", s * 10, "#FFFFFF")
        baseline = y + s * 11 + box * 0.78
        _text(ctx, x + pad + box + s * 7, baseline, panel.title, s * 14, fill=ctx.ink("text"), weight=700)
        if head.sub_mode == "inline":
            _text(ctx, x + w - pad, baseline, panel.subtitle, sub_size,
                  fill=ctx.ink("muted"), anchor="end")
        elif head.sub_mode == "below":
            _text(ctx, x + pad, y + s * 11 + s * 16 + s * 4 + sub_size * 0.95, panel.subtitle,
                  sub_size, fill=ctx.ink("muted"))

    cy = y + head.block_h

    inner = w - pad * 2
    body = s * 11
    for item in panel.bullets:
        indent = s * 13 if panel.kind != "agent" else 0
        dot_x = x + pad + s * 4
        lines = wrap(item, body, inner - indent)
        if panel.kind != "agent":
            ctx.parts.append(f'<circle cx="{dot_x:.1f}" cy="{cy - body * 0.3:.1f}" r="{s * 1.8:.1f}" fill="{tone.main}"/>')
        last = _lines(ctx, x + pad + indent, cy + body * 0.86, lines, body, fill=ctx.ink("body"), lh=_LH)
        cy = last + body * 0.55 + s * 5

    if panel.chips:
        cy += s * 2
        chip_h = s * 19
        for line in _panel_chip_rows(panel, w, s):
            cx = x + pad
            for chip, cw in line:
                _rect(ctx, cx, cy, cw, chip_h, rx=chip_h / 2, fill="#FFFFFF", stroke=tone.line, sw=s * 1.0)
                _text(ctx, cx + cw / 2, cy + chip_h * 0.68, chip, s * 9.5, fill=ctx.ink("body"), anchor="middle")
                cx += cw + s * 6
            cy += chip_h + s * 5


def _draw_columns_header(ctx: _Ctx, y: float, columns: list[Column], xs: list[float], widths: list[float]) -> float:
    """列标题（放在主体区顶部）：细线 + 居中的列名。"""
    s = ctx.scale
    for column, x, w in zip(columns, xs, widths, strict=True):
        tone = ctx.tone(column.accent)
        line_y = y + s * 6
        ctx.parts.append(
            f'<path d="M {x + w * 0.08:.1f} {line_y:.1f} L {x + w * 0.92:.1f} {line_y:.1f}" '
            f'stroke="{tone.line}" stroke-width="{s * 1.2:.2f}" stroke-linecap="round"/>'
        )
        _text(ctx, x + w / 2, line_y + s * 16, column.title, s * 12.5, fill=tone.deep, weight=700, anchor="middle")
        if column.subtitle:
            _text(ctx, x + w / 2, line_y + s * 29, column.subtitle, s * 9, fill=ctx.ink("muted"), anchor="middle")
    return y + s * 36


def _draw_rail(ctx: _Ctx, x: float, y: float, w: float, h: float, row, tone: pal.Tone) -> None:
    """行首：编号 + 行标题 + 副标题。三种变体共用同一份折行结果。"""
    s = ctx.scale
    variant = ctx.style.rail
    box = s * 25
    lines = _rail_lines(row, w, s, ctx.style)

    if variant == "numeral":
        # 大号描边数字：不用实底块，靠字重和字号压住行首
        _text(ctx, x + s * 2, y + s * 3 + box * 0.78, str(row.number), s * 24,
              fill=tone.main, weight=700)
        text_x = x + s * 26
    elif variant == "bar":
        # 竖色条：行首变成一条"书脊"，行与行之间更连贯。
        # 编号单独占一行放在标题上方 —— 与标题同基线会直接被字压掉（踩过）。
        _rect(ctx, x, y, s * 3.5, max(h, s * 24), rx=ctx.r(2), fill=tone.main)
        _text(ctx, x + s * 10, y + s * 3 + s * 9, str(row.number), s * 9,
              fill=tone.deep, weight=700)
        text_x = x + s * 10
    else:
        _rect(ctx, x, y + s * 3, box, box, rx=ctx.r(6), fill=tone.main)
        _text(ctx, x + box / 2, y + s * 3 + box * 0.72, str(row.number), s * 14,
              fill="#FFFFFF", weight=700, anchor="middle")
        text_x = x + box + s * 9

    top = y + s * 3 + (box * 0.62 if variant == "chip" else s * 24 if variant == "bar" else s * 16)
    baseline = _lines(ctx, text_x, top, lines, s * 14.5,
                      fill=ctx.ink("text"), weight=700, lh=_LH_TIGHT)
    if row.subtitle:
        # 副标题也要折行：不折的话 "Fractionation" 会直接压到第一张卡片上
        sub = wrap(row.subtitle, s * 9, w - _rail_reserve(ctx.style, s))
        _lines(ctx, text_x, baseline + s * 12, sub, s * 9,
               fill=ctx.ink("muted"), lh=_LH_TIGHT)


def _draw_cell(ctx: _Ctx, x: float, y: float, w: float, h: float, cell: Cell, tone: pal.Tone) -> None:
    """一个内容块：卡片 + 引导词 + 正文 + 标签。卡片画法由风格决定。"""
    s = ctx.scale
    pad = s * 10
    variant = ctx.style.card
    if variant == "tint":
        # 浅底卡片描一圈自己的浅描边：在白色页面上靠底色分界还行，在阶段带
        # （底色也是浅灰）里就没边可分了 —— 一圈描边在这个版式里是必需的。
        _rect(ctx, x, y, w, h, rx=ctx.r(8), fill=tone.tint, stroke=tone.line, sw=s * 0.8)
    elif variant == "left":
        _rect(ctx, x, y, w, h, rx=ctx.r(8), fill="#FFFFFF", stroke=tone.line, sw=s * 1.0)
        _rect(ctx, x, y + ctx.r(8), s * 3, max(0.0, h - ctx.r(16)), rx=s * 1.5, fill=tone.main)
    else:
        _rect(ctx, x, y, w, h, rx=ctx.r(8), fill="#FFFFFF", stroke=tone.line, sw=s * 1.0)
    body = s * 11
    inner = w - pad * 2 - (s * 4 if variant == "left" else 0)
    # 行高常常由别的东西撑起来（右侧说明框、同行更高的卡片）。这时把内容整体往下
    # 挪一点，空白就分到上下两边 —— 全堆在底下会让卡片看起来"空了半张"。
    filled = _cell_height(cell, body, inner, pad, s * 18, s, ctx.base_dir)
    slack = max(0.0, (h - filled) * 0.4)
    cy = y + pad + slack

    if cell.header:
        lines = wrap(cell.header, s * 11.5, inner)
        cy = _lines(ctx, x + pad, cy + s * 12, lines, s * 11.5,
                    fill=tone.deep, weight=700, lh=_LH_TIGHT) + s * 7
    if cell.steps:
        cy += _draw_steps(ctx, x + pad, cy, inner, cell, tone) + body * 0.5
    for text in cell.paragraphs:
        lines = wrap(text, body, inner)
        cy = _lines(ctx, x + pad, cy + body * 0.9, lines, body, fill=ctx.ink("body")) + body * 0.5
    for item in cell.bullets:
        lines = wrap(f"· {item}", body, inner)
        cy = _lines(ctx, x + pad, cy + body * 0.9, lines, body, fill=ctx.ink("body")) + body * 0.45
    if cell.branch:
        cy += _draw_branch(ctx, x + pad, cy + s * 4, inner, cell.branch, tone) + body * 0.5
    if cell.image:
        img_w, _img_h = _figure_layout(cell.image, inner, s, ctx.base_dir)
        cy += _draw_figure(ctx, x + pad + max(0.0, (inner - img_w) / 2),
                           cy + s * 4, cell.image, tone) + body * 0.5

    if cell.chips:
        chip_h = s * 18
        chip_size = body * 0.82
        gap = body * 0.5
        rows = _chips_layout(cell.chips, chip_size, inner, chip_h, gap)
        block = len(rows) * chip_h + (len(rows) - 1) * s * 5
        cy = max(cy + s * 4, y + h - pad - block)
        chip_bg = "#FFFFFF" if variant == "tint" else tone.tint
        for line in rows:
            cx = x + pad
            for chip, cw in line:
                _rect(ctx, cx, cy, cw, chip_h, rx=chip_h / 2, fill=chip_bg,
                      stroke=tone.line if variant == "tint" else "none", sw=s * 0.9)
                _text(ctx, cx + cw / 2, cy + chip_h * 0.68, chip, chip_size,
                      fill=tone.deep, anchor="middle")
                cx += cw + gap
            cy += chip_h + s * 5


def _draw_footer(ctx: _Ctx, y: float, roadmap: Roadmap, x0: float, width: float) -> float:
    """结论带：左综合 → 中结论 → 右方案，三块之间横向箭头。"""
    footer = roadmap.footer
    if footer is None or footer.is_empty:
        return y
    s = ctx.scale
    tone = ctx.tone(footer.accent)
    pad = s * 12
    body = s * 10.5

    gap = s * 34
    left_w = width * 0.31
    center_w = width * 0.20
    right_w = width - left_w - center_w - gap * 2

    # 高度：左右两块里较高的那个
    def block_h(title: str, bullets: list[str], w: float) -> float:
        h = pad * 2 + s * 16
        for item in bullets:
            h += _para_height(len(wrap(item, body, w - pad * 2 - s * 12)), body) + s * 5
        _ = title
        return max(h, s * 66)

    h_left = block_h(footer.left_title, footer.left_bullets, left_w)
    h_right = block_h(footer.right_title, footer.right_bullets, right_w)
    band = max(h_left, h_right, s * 70)

    # 左：浅底 + 左侧色条
    _rect(ctx, x0, y, left_w, band, rx=ctx.r(9), fill=tone.tint, stroke=tone.line, sw=s * 1.0)
    _rect(ctx, x0, y, s * 4, band, rx=s * 2, fill=tone.main)
    _text(ctx, x0 + pad, y + pad + s * 10, footer.left_title, s * 13, fill=tone.deep, weight=700)
    cy = y + pad + s * 22
    for item in footer.left_bullets:
        lines = wrap(item, body, left_w - pad * 2 - s * 12)
        ctx.parts.append(f'<circle cx="{x0 + pad + s * 3:.1f}" cy="{cy + body * 0.55:.1f}" r="{s * 1.7:.1f}" fill="{tone.main}"/>')
        last = _lines(ctx, x0 + pad + s * 11, cy + body * 0.9, lines, body, fill=ctx.ink("body"))
        cy = last + body * 0.45 + s * 4

    # 中：实心结论药丸
    cx0 = x0 + left_w + gap
    pill_h = s * 46
    _rect(ctx, cx0, y + (band - pill_h) / 2, center_w, pill_h, rx=pill_h / 2, fill=tone.main)
    _text(ctx, cx0 + center_w / 2, y + band / 2 + s * 5.5, footer.center, s * 14, fill="#FFFFFF", weight=700, anchor="middle")
    _arrow_right(ctx, x0 + left_w + s * 6, cx0 - s * 6, y + band / 2, tone.main)
    _arrow_right(ctx, cx0 + center_w + s * 6, cx0 + center_w + gap - s * 6, y + band / 2, tone.main)

    # 右：白底 + 顶部色条
    rx0 = cx0 + center_w + gap
    _rect(ctx, rx0, y, right_w, band, rx=ctx.r(9), fill="#FFFFFF", stroke=tone.line, sw=s * 1.0)
    _rect(ctx, rx0, y, right_w, s * 4, rx=s * 2, fill=tone.main)
    _text(ctx, rx0 + pad, y + pad + s * 10, footer.right_title, s * 13, fill=tone.deep, weight=700)
    cy = y + pad + s * 22
    for item in footer.right_bullets:
        lines = wrap(item, body, right_w - pad * 2 - s * 12)
        ctx.parts.append(f'<circle cx="{rx0 + pad + s * 3:.1f}" cy="{cy + body * 0.55:.1f}" r="{s * 1.7:.1f}" fill="{tone.main}"/>')
        last = _lines(ctx, rx0 + pad + s * 11, cy + body * 0.9, lines, body, fill=ctx.ink("body"))
        cy = last + body * 0.45 + s * 4

    return y + band


def _draw_footnote(ctx: _Ctx, y: float, text: str) -> float:
    """通栏小字（"多轮对话 → 证据整合 → …"）。"""
    if not text:
        return y
    s = ctx.scale
    _text(ctx, ctx.width / 2, y + s * 14, text, s * 10.5, fill=ctx.ink("muted"), anchor="middle")
    return y + s * 22


# ---------------------------------------------------------------- 主入口


def style_of(roadmap: Roadmap, override: Any = None) -> Style:
    """这张图用哪套外观：显式 override > spec.style > 内容指纹。"""
    return style_for(roadmap, override)


def measure(roadmap: Roadmap, style: Style | None = None) -> tuple[float, float]:
    """算出画布宽高（单位数），不绘制任何东西。

    单独抽出来是因为"印出来到底多大"这句话必须能回答：SVG 只有 viewBox 就不带
    物理尺寸，插进 Word 里默认按 96dpi 铺开 —— 一张 1680 单位宽的图会变成 44cm。
    作者需要先知道高度，才能决定这图放进论文该缩到多少。

    ``style`` 必须和 ``render`` 用同一个：表头变体会改变表头高度（``bar`` 更矮），
    两边不一致的话 viewBox 就会短一截，最后一行被裁掉。
    """
    roadmap.validate()
    chosen = style or style_of(roadmap)
    width = float(roadmap.width)
    s = width / _DESIGN_W
    margin = width * 0.017
    content_w = width - margin * 2

    # 只量不画：用一个丢掉的 ctx 走一遍标题，拿到它占的高度
    probe = _Ctx(scale=s, width=width, parts=[], style=chosen, base_dir=roadmap.base_dir)
    y = _draw_title(probe, margin, roadmap.title, roadmap.subtitle)
    if roadmap.panels:
        y += _panels_height(roadmap.panels, content_w, s, chosen) + s * 18
    if roadmap.rows:
        y += _columns_height(s, chosen.layout) + _rows_height(roadmap, content_w, s, chosen)
    if roadmap.footer is not None and not roadmap.footer.is_empty:
        y += s * 20 + _footer_height(roadmap, content_w, s)
    if roadmap.footnote:
        y += s * 22
    return width, y + margin * 1.4


def _size_attrs(roadmap: Roadmap, width: float, height: float) -> str:
    """``width`` / ``height`` 属性：给了印刷宽度就写 cm，否则写单位数。"""
    if roadmap.print_cm > 0:
        return f'width="{roadmap.print_cm:g}cm" height="{roadmap.print_cm * height / width:.2f}cm"'
    return f'width="{width:.0f}" height="{height:.0f}"'


def physical(roadmap: Roadmap, cm: float = 0.0, style: Style | None = None) -> dict[str, float]:
    """按给定印刷宽度算出实体尺寸与正文磅数。

    ``body_pt`` 是最该先看的那个数：它只跟**印刷宽度**有关，跟 ``width`` 无关 ——
    版式内部全部等比缩放，所以把 ``width`` 从 1680 改成 800 不会让字变大，只会
    让坐标更粗。想让 7pt 的中文看得清，只能减少内容或加大印刷宽度。
    """
    width, height = measure(roadmap, style)
    target = cm or roadmap.print_cm
    if target <= 0:
        target = width / 96 * 2.54  # 没指定就按 96dpi 位图折成厘米
    return {
        "width_cm": target,
        "height_cm": target * height / width,
        "body_pt": _BODY_SIZE * target * _PT_PER_CM / _DESIGN_W,
    }


def render(roadmap: Roadmap, style: Style | None = None) -> str:
    """把 spec 渲染成内联 SVG（``width`` 为绝对像素，可直接嵌进论文）。

    ``style`` 不给就按内容指纹定（同一份内容永远同一套外观）。
    """
    chosen = style or style_of(roadmap)
    width, total_h = measure(roadmap, chosen)
    scale = width / _DESIGN_W
    ctx = _Ctx(scale=scale, width=width, parts=[], style=chosen, base_dir=roadmap.base_dir)

    margin = width * 0.017
    x0 = margin
    content_w = width - margin * 2
    s = scale

    ctx.parts.append(
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {width:.0f} {total_h:.0f}" '
        f'{_size_attrs(roadmap, width, total_h)} role="img" '
        f'aria-label="{esc(roadmap.title)}">'
    )
    ctx.parts.append(f'<rect x="0" y="0" width="{width:.0f}" height="{total_h:.0f}" fill="{ctx.ink("bg")}"/>')

    y = margin
    y = _draw_title(ctx, y, roadmap.title, roadmap.subtitle)
    if roadmap.panels:
        y = _draw_panels(ctx, y, roadmap.panels, x0, content_w) + s * 18
    if roadmap.rows:
        y = _draw_body(ctx, y, roadmap, x0, content_w)
    if roadmap.footer is not None and not roadmap.footer.is_empty:
        y += s * 20
        y = _draw_footer(ctx, y, roadmap, x0, content_w)
    y = _draw_footnote(ctx, y, roadmap.footnote)

    ctx.parts.append("</svg>")
    return "".join(ctx.parts)


def _panels_height(panels: list[Panel], width: float, s: float, style: Style) -> float:
    gap = s * 12
    total = sum(p.weight for p in panels)
    avail = width - gap * (len(panels) - 1)
    return max(_panel_height(p, avail * p.weight / total, s, style) for p in panels)


def _columns_height(s: float, layout: str = "matrix") -> float:
    """列标题那一行的高度。``band`` 没有独立列标题行（列名在表头条上，阶段名在带内）。

    必须跟着 scale 走，否则换宽度时总高会差一截，最后一行就被裁掉
    （SVG 的 viewBox 是不会自动长个子的）。
    """
    return 0.0 if layout == "band" else s * 36


def _rail_width(width: float, s: float) -> float:
    """行首宽度：够放"①假设生成 / Hypothesis"两行，又不挤占正文。

    按宽度比例取 13.5%，但有一个**下限** ``s*108``：只按比例算的话，一旦右侧多出
    说明框（正文区一下子窄 30%），"诱导表达"这种四字标题就会被折成"诱导表 / 达" ——
    那是排版事故，不是风格。
    """
    return max(width * 0.135, s * 108)


def _rail_reserve(style: Style, s: float) -> float:
    """行首里"编号"占掉的宽度（左侧留给方块 / 大数字 / 竖条）。"""
    return {"chip": s * 34, "numeral": s * 26, "bar": s * 10}.get(style.rail, s * 34)


def _rail_lines(row, rail: float, s: float, style: Style) -> list[str]:
    """行标题的折行结果（长标题宁可折两行，也不压到第一张卡片上）。

    可用宽度跟着行首变体走：``chip`` 让出一个方块，``numeral`` 让出大号数字，
    ``bar`` 只让出一条细色条。算错就会压到第一列卡片上。
    """
    return wrap(row.title, s * 14.5, rail - _rail_reserve(style, s))


def _rail_height(row, rail: float, s: float, style: Style) -> float:
    lines = _rail_lines(row, rail, s, style)
    head = {"chip": s * 25 * 0.62, "numeral": s * 18, "bar": s * 26}.get(style.rail, s * 25 * 0.62)
    height = s * 3 + head + (len(lines) - 1) * s * 14.5 * _LH_TIGHT
    if row.subtitle:
        sub = wrap(row.subtitle, s * 9, rail - _rail_reserve(style, s))
        height += s * 6 + _para_height(len(sub), s * 9, _LH_TIGHT)
    return max(height, s * 62)


def _note_box(roadmap: Roadmap, width: float, s: float, layout: str) -> tuple[float, float]:
    """说明框的 (x, 宽)。没有 note 时返回 (0, 0)。

    位置统一贴右边界；带式版式要再收一个内边距，否则说明框会顶出色带。
    """
    note_w = _note_width(roadmap, width, s)
    if not note_w:
        return 0.0, 0.0
    if layout == "band":
        return width - s * 14 - note_w, note_w
    return width - note_w, note_w


def _body_geometry(
    roadmap: Roadmap, width: float, s: float, layout: str = "matrix",
) -> tuple[float, float, list[float], list[float]]:
    """主体区几何：行首宽、列宽、每列 x 起点。

    ``band`` 没有行首列（阶段名在带内），所以列宽要把整条宽度分掉。
    有说明框时先扣掉它那一整条 —— 逐行扣会让同一列在不同行里错开。
    """
    gap = s * 14
    col_count = len(roadmap.columns)
    note_w = _note_width(roadmap, width, s)
    usable = width - (note_w + gap) if note_w else width

    if layout == "band":
        pad = s * 14
        col_w = (usable - pad * 2 - gap * (col_count - 1)) / col_count
        xs = [pad + i * (col_w + gap) for i in range(col_count)]
        return 0.0, col_w, xs, [col_w] * col_count

    rail = _rail_width(usable, s)
    col_w = (usable - rail - gap * col_count) / col_count
    xs = [rail + gap + i * (col_w + gap) for i in range(col_count)]
    return rail, col_w, xs, [col_w] * col_count


def _cell_max_height(row, col_w: float, s: float, base_dir: str = "") -> float:
    pad = s * 10
    chip_h = s * 18
    return max(
        (
            _cell_height(cell, s * 11, col_w - pad * 2, pad, chip_h, s, base_dir)
            for cell in row.cells
            if cell is not None
        ),
        default=s * 40,
    )


#: 阶段带里行号徽标的宽度（设计单位），三种画法各占多宽。
_BAND_BADGE_W = {"chip": 20.0, "numeral": 30.0, "bar": 14.0}


def _band_badge_w(style: Style, s: float) -> float:
    return _BAND_BADGE_W.get(style.rail, 22.0) * s


def _band_label(row, width: float, s: float, style: Style) -> tuple[list[str], float]:
    """阶段带里那行标签（``1  感知解析``）的折行、高度与行号徽标宽度。

    行号在这里也要按 ``style.rail`` 换画法——不然 band 版式会把 ``rail`` 吃掉，
    三套 band 模板除了配色就长得一模一样，"模板要换样子"就落空了。
    """
    badge = _band_badge_w(style, s)
    lines = wrap(row.title, s * 16, width - s * 30 - badge)
    height = max(_para_height(len(lines), s * 16, _LH_TIGHT), s * 21)
    return lines, badge, height


def _draw_band_badge(ctx: _Ctx, x: float, y: float, row, tone, s: float) -> None:
    """阶段带左上角的行号徽标：胶囊 / 大号数字 / 竖条 + 数字。"""
    variant = ctx.style.rail
    if variant == "chip":
        _rect(ctx, x, y, s * 13, s * 13, rx=ctx.r(4), fill=tone.main)
        _text(ctx, x + s * 6.5, y + s * 9.4, str(row.number), s * 9,
              fill="#FFFFFF", weight=700, anchor="middle")
        return
    if variant == "bar":
        _rect(ctx, x, y, s * 3.5, s * 15, rx=ctx.r(1.5), fill=tone.main)
        _text(ctx, x + s * 9, y + s * 10.6, str(row.number), s * 10, fill=tone.deep, weight=700)
        return
    # numeral：大号浅色数字，不占边框
    _text(ctx, x, y + s * 16, str(row.number), s * 18, fill=tone.main, weight=700)


def _row_heights(roadmap: Roadmap, width: float, s: float, style: Style) -> list[float]:
    """每一行占多高。

    - ``matrix``：行高 = max(最高卡片, 行首块)，同行等高（箭头才不会歪）；
    - ``band``：行高 = 带内标签 + 最高卡片 + 上下内边距。
    """
    band = style.layout == "band"
    _rail, col_w, _xs, _ws = _body_geometry(roadmap, width, s, style.layout)
    note_w = _note_width(roadmap, width, s)
    heights: list[float] = []
    for row in roadmap.rows:
        cell_h = _cell_max_height(row, col_w, s, roadmap.base_dir)
        if band:
            _lines, _badge, label_h = _band_label(row, width, s, style)
            height = s * 12 + label_h + s * 8 + cell_h + s * 12
        else:
            rail = _rail_width(width, s)
            height = max(cell_h, _rail_height(row, rail, s, style))
        # 说明框比卡片高时，行高要按说明框算 —— 否则框会伸到下一行里
        if row.note:
            height = max(height, _note_height(row.note, note_w, s) + s * 16)
        heights.append(height)
    return heights


def _row_gap(s: float, style: Style) -> float:
    """行间距：带与带之间留窄一点（靠底色区分），矩阵靠箭头留宽一点。"""
    return s * 22 if style.layout == "band" else s * 34


def _rows_height(roadmap: Roadmap, width: float, s: float, style: Style) -> float:
    heights = _row_heights(roadmap, width, s, style)
    return sum(heights) + _row_gap(s, style) * max(0, len(heights) - 1)


def _draw_row_note(
    ctx: _Ctx, row, roadmap: Roadmap, y: float, h: float, width: float, layout: str,
) -> None:
    """在行右侧画参数说明框（三种版式共用）。这一行没有 note 时什么都不做。"""
    if not row.note:
        return
    x, note_w = _note_box(roadmap, width, ctx.scale, layout)
    if not note_w:
        return
    # 说明框贴着内容收边，不跟着行高拉伸：一行里贴了张胶图时行会很高，
    # 让两行字的说明框跟着长到 400 多，看起来像一个空框。
    note_h = min(h, _note_height(row.note, note_w, ctx.scale))
    _draw_note(ctx, x, y, note_w, note_h, row.note, ctx.tone(row.note.accent))


def _draw_body(ctx: _Ctx, y: float, roadmap: Roadmap, x0: float, width: float) -> float:
    """主体区：按 ``style.layout`` 分派到三种版式。"""
    if ctx.style.layout == "band":
        return _draw_body_band(ctx, y, roadmap, width)
    if ctx.style.layout == "swimlane":
        return _draw_body_swimlane(ctx, y, roadmap, x0, width)
    return _draw_body_matrix(ctx, y, roadmap, x0, width)


def _draw_body_matrix(ctx: _Ctx, y: float, roadmap: Roadmap, x0: float, width: float) -> float:
    """矩阵式：左侧编号行首 + 右侧列，同行等高，行间画箭头。"""
    s = ctx.scale
    rail, col_w, xs, ws = _body_geometry(roadmap, width, s)
    heights = _row_heights(roadmap, width, s, ctx.style)
    gap = _row_gap(s, ctx.style)

    y = _draw_columns_header(ctx, y, roadmap.columns, xs, ws)

    for index, row in enumerate(roadmap.rows):
        h = heights[index]
        tone = ctx.tone(roadmap.columns[index % len(roadmap.columns)].accent)
        _draw_rail(ctx, x0, y, rail, h, row, tone)
        for i, cell in enumerate(row.cells):
            if cell is None or cell.is_empty:
                continue
            _draw_cell(ctx, xs[i], y, col_w, h, cell, ctx.tone(roadmap.columns[i].accent))
        _draw_row_note(ctx, row, roadmap, y, h, width, "matrix")

        # 行间箭头：画在每列的中间，只连"两边都有内容"的相邻行
        nxt = roadmap.rows[index + 1] if index + 1 < len(roadmap.rows) else None
        if nxt is not None:
            for i, cell in enumerate(row.cells):
                nxt_cell = nxt.cells[i] if i < len(nxt.cells) else None
                if cell is None or nxt_cell is None or cell.is_empty or nxt_cell.is_empty:
                    continue
                col_tone = ctx.tone(roadmap.columns[i].accent)
                _arrow_down(ctx, xs[i] + col_w / 2, y + h + s * 6, y + h + gap - s * 6, col_tone.main)
        y += h + gap
    return y - gap if roadmap.rows else y


def _draw_body_swimlane(ctx: _Ctx, y: float, roadmap: Roadmap, x0: float, width: float) -> float:
    """泳道式：每列一条贯通的浅底泳道，行与行之间用细线分（不画箭头）。

    与矩阵式的差别是**阅读方式**：矩阵式让人横着比（同一阶段各通道在做什么），
    泳道式让人竖着看（一个通道从头走到尾）。所以泳道里不能有行间箭头 ——
    箭头会把视线钉在"横着走"，正好和版式想表达的相反。
    """
    s = ctx.scale
    rail, col_w, xs, ws = _body_geometry(roadmap, width, s)
    heights = _row_heights(roadmap, width, s, ctx.style)
    gap = _row_gap(s, ctx.style)
    head_h = _columns_height(s, ctx.style.layout)
    body_h = sum(heights) + gap * max(0, len(heights) - 1)

    # 先铺泳道底色（在卡片下面），列标题也落在泳道里
    for i, column in enumerate(roadmap.columns):
        tone = ctx.tone(column.accent)
        _rect(ctx, xs[i] - s * 7, y - s * 4, col_w + s * 14, body_h + head_h + s * 8,
              rx=ctx.r(10), fill=tone.tint, stroke="none")
    y = _draw_columns_header(ctx, y, roadmap.columns, xs, ws)

    for index, row in enumerate(roadmap.rows):
        h = heights[index]
        tone = ctx.tone(roadmap.columns[index % len(roadmap.columns)].accent)
        _draw_rail(ctx, x0, y, rail, h, row, tone)
        for i, cell in enumerate(row.cells):
            if cell is None or cell.is_empty:
                continue
            _draw_cell(ctx, xs[i], y, col_w, h, cell, ctx.tone(roadmap.columns[i].accent))
        _draw_row_note(ctx, row, roadmap, y, h, width, "swimlane")
        if index + 1 < len(roadmap.rows):
            line_y = y + h + gap / 2
            ctx.parts.append(
                f'<path d="M {xs[0] - s * 4:.1f} {line_y:.1f} '
                f'L {xs[-1] + col_w + s * 4:.1f} {line_y:.1f}" '
                f'stroke="{ctx.ink("line")}" stroke-width="{s * 1.0:.2f}" '
                f'stroke-dasharray="{s * 5:.1f} {s * 5:.1f}"/>'
            )
        y += h + gap
    return y - gap if roadmap.rows else y


def _draw_body_band(ctx: _Ctx, y: float, roadmap: Roadmap, width: float) -> float:
    """阶段带式：每一行是一条通栏色带，阶段名在带内左上，内容在带内横排。

    最不像"表格"的一种：没有行首列、没有列标题行，读者先看到"四个阶段"，
    再看到每个阶段里的三条通道。适合阶段数少、每阶段内容多的情况。
    """
    s = ctx.scale
    tone = ctx.tone("gray")
    _rail, col_w, xs, ws = _body_geometry(roadmap, width, s, "band")
    heights = _row_heights(roadmap, width, s, ctx.style)
    gap = _row_gap(s, ctx.style)

    for index, row in enumerate(roadmap.rows):
        h = heights[index]
        _rect(ctx, 0, y, width, h, rx=ctx.r(10), fill=tone.tint, stroke=tone.line, sw=s * 0.9)

        accent = ctx.tone(roadmap.columns[index % len(roadmap.columns)].accent)
        lines, badge, label_h = _band_label(row, width, s, ctx.style)
        top = y + s * 12
        _draw_band_badge(ctx, s * 14, top + s * 2.5, row, accent, s)
        for i, line in enumerate(lines):
            _text(ctx, s * 14 + badge, top + s * 12 + i * s * 16 * _LH_TIGHT, line, s * 16,
                  fill=ctx.ink("text"), weight=700)
        if row.subtitle:
            # 有说明框时副标题得停在框的左边，否则贴着右边界会压到框上
            note_x, note_w = _note_box(roadmap, width, s, "band")
            sub_right = note_x - s * 10 if note_w else width - s * 14
            _text(ctx, sub_right, top + s * 12, row.subtitle, s * 9,
                  fill=ctx.ink("muted"), anchor="end")

        cell_y = y + s * 12 + label_h + s * 8
        cell_h = h - (s * 12 + label_h + s * 8) - s * 12
        for i, cell in enumerate(row.cells):
            if cell is None or cell.is_empty:
                continue
            _draw_cell(ctx, xs[i], cell_y, col_w, cell_h, cell,
                       ctx.tone(roadmap.columns[i].accent))
        _draw_row_note(ctx, row, roadmap, cell_y, cell_h, width, "band")

        nxt = roadmap.rows[index + 1] if index + 1 < len(roadmap.rows) else None
        if nxt is not None:
            _arrow_down(ctx, width / 2, y + h + s * 4, y + h + gap - s * 4, tone.main)
        y += h + gap
    return y - gap if roadmap.rows else y


def _footer_height(roadmap: Roadmap, width: float, s: float) -> float:
    footer = roadmap.footer
    assert footer is not None
    pad = s * 12
    body = s * 10.5
    left_w = width * 0.31
    center_w = width * 0.20
    gap = s * 34
    right_w = width - left_w - center_w - gap * 2

    def block_h(bullets: list[str], w: float) -> float:
        h = pad * 2 + s * 16
        for item in bullets:
            h += _para_height(len(wrap(item, body, w - pad * 2 - s * 12)), body) + s * 5
        return max(h, s * 66)

    return max(block_h(footer.left_bullets, left_w), block_h(footer.right_bullets, right_w), s * 70)


def svg_document(roadmap: Roadmap, style: Style | None = None) -> str:
    """带 XML 声明的一份文件内容（存盘用）。"""
    return '<?xml version="1.0" encoding="UTF-8"?>\n' + render(roadmap, style)
