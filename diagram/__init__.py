"""论文级技术路线图：spec（JSON）→ SVG。

三个文件各管一件事，改版式不用动内容、改内容不用碰代码：

| 文件 | 管什么 | 什么时候改它 |
|---|---|---|
| ``palette.py`` | 配色（四主色 × 三档 + 三级灰） | 换期刊模板 / 换主题色 |
| ``spec.py`` | 数据结构与校验（Panel / Column / Row / Cell / Footer） | 新增一种卡片或一种版式元素 |
| ``svg.py`` | 排版与绘制（折行、高度预算、箭头、图标） | 调间距、字号、圆角 |

最小用法：

>>> from diagram import Roadmap, render
>>> roadmap = Roadmap.of({"title": "标题", "columns": [{"title": "第一列"}]})
>>> svg = render(roadmap)          # 字符串，可直接嵌 HTML 或存成 .svg

从文件读（推荐，内容与代码解耦）：

>>> from diagram import load, svg_document
>>> open("fig.svg", "w", encoding="utf-8").write(svg_document(load("x.roadmap.json")))

为什么必须有 ``width`` 这一层：SVG 的 ``viewBox`` 决定内部坐标，``width`` 决定实际
显示尺寸。论文单栏宽约 8.4cm、双栏约 17cm，同一份内容两个宽度都能出 —— 内部所有
尺寸按 ``width / 1680`` 等比缩放，换宽度不会把版式挤坏。
"""

from __future__ import annotations

from pathlib import Path

from diagram.spec import (
    Cell,
    Column,
    Footer,
    Panel,
    Roadmap,
    Row,
    SpecError,
    dumps,
    load,
    save,
)
from diagram.svg import measure, physical, render, svg_document
from diagram.theme import LOOKS, THEMES, Style, style_for

__all__ = [
    "LOOKS",
    "THEMES",
    "Cell",
    "Column",
    "Footer",
    "Panel",
    "Roadmap",
    "Row",
    "SpecError",
    "Style",
    "dumps",
    "load",
    "measure",
    "physical",
    "render",
    "render_to_file",
    "save",
    "style_for",
    "svg_document",
]


def render_to_file(spec_path: str | Path, out_path: str | Path) -> Path:
    """读 spec → 写 SVG 文件。返回写出的路径。

    单独包一层是因为命令行与界面都要走这一步，且都要"先建目录再写" —— 少写一次
    就少一处 ``FileNotFoundError``。
    """
    roadmap = load(spec_path)
    target = Path(out_path)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(svg_document(roadmap), encoding="utf-8")
    return target
