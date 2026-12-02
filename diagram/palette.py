
from __future__ import annotations

import colorsys
from dataclasses import dataclass

__all__ = [
    "ACCENTS",
    "INK",
    "Tone",
    "contrast",
    "darken",
    "hue",
    "luminance",
    "palette_of",
    "tones",
]


def _rgb(color: str) -> tuple[int, int, int]:
    text = color.lstrip("#")
    if len(text) != 6:
        raise ValueError(f"颜色必须是 #RRGGBB（现在 {color!r}）")
    return int(text[0:2], 16), int(text[2:4], 16), int(text[4:6], 16)


def _hex(rgb: tuple[float, ...]) -> str:
    return "#" + "".join(f"{max(0, min(255, round(v))):02X}" for v in rgb)


def darken(color: str, amount: float = 0.3, toward: str = "#1B2431") -> str:
    """向深色混合（``amount=0`` 不变，``1`` 全变）。用来从 ``main`` 推 ``deep``。"""
    if not 0.0 <= amount <= 1.0:
        raise ValueError(f"amount 必须 0~1（现在 {amount}）")
    src, dst = _rgb(color), _rgb(toward)
    return _hex(tuple(a + (b - a) * amount for a, b in zip(src, dst, strict=True)))


def _linear(channel: int) -> float:
    c = channel / 255
    return c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4


def luminance(color: str) -> float:
    """WCAG 相对亮度（0=黑，1=白）。"""
    r, g, b = (_linear(v) for v in _rgb(color))
    return 0.2126 * r + 0.7152 * g + 0.0722 * b


def contrast(fg: str, bg: str) -> float:
    """两色的对比度（1~21）。"""
    a, b = luminance(fg), luminance(bg)
    high, low = max(a, b), min(a, b)
    return (high + 0.05) / (low + 0.05)


def hue(color: str) -> float:
    """色相角（0~360）。"""
    r, g, b = (v / 255 for v in _rgb(color))
    return colorsys.rgb_to_hls(r, g, b)[0] * 360


@dataclass(frozen=True)
class Tone:
    """一个槽位的四档色。``deep`` 留空时按 ``main`` 自动推。"""

    main: str
    line: str
    tint: str
    deep: str = ""

    def __post_init__(self) -> None:
        if not self.deep:
            object.__setattr__(self, "deep", darken(self.main, 0.3))


ACCENTS: dict[str, Tone] = {
    "blue": Tone("#2E6DB4", "#9CBCDF", "#EDF4FC"),
    "green": Tone("#2E8F5C", "#9CCFB4", "#EDF8F1"),
    "orange": Tone("#D3793C", "#EDB88F", "#FDF2E9"),
    "purple": Tone("#6B589C", "#B6A8D2", "#F2EEF9"),
    "gray": Tone("#4B5563", "#C7CED8", "#F4F6F8"),
}

#: 正文三级灰。论文里不要用纯黑：投影与印刷都会显得糊。
INK = {
    "title": "#16202E",     # 图题
    "text": "#26313F",      # 卡片标题 / 强调
    "body": "#3D4A5C",      # 正文
    "muted": "#6B7889",     # 注释 / 副标题
    "faint": "#9AA6B5",     # 分隔符 / 编号底
    "line": "#D5DEE8",      # 卡片描边
    "bg": "#FFFFFF",
}


def palette_of(name: str) -> Tone:
    """按名字取旧色板；认不得直接报错，不静默回落成灰色。"""
    try:
        return ACCENTS[name]
    except KeyError:
        raise ValueError(
            f"不认识的强调色 {name!r}；可选：{'、'.join(ACCENTS)}"
        ) from None


def tones(names: list[str]) -> list[Tone]:
    """按顺序取一组色（列配色常用）。"""
    return [palette_of(name) for name in names]
