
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
