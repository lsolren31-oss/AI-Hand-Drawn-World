"""技术路线图的配色基元（论文用）。

## 一档颜色有四个角色，不是三个

| 字段 | 用在哪 | 约束 |
|---|---|---|
| ``main`` | 实底填充（药丸表头、编号方块、色条）+ 白色字压在上面 | 与白字的对比度 ≥ 4.5 |
| ``deep`` | **当文字色**用（卡片引导词、chip 文字、列标题） | 与**自己的 tint** ≥ 4.5（WCAG AA） |
| ``line`` | 描边、连线 | 与白底可辨即可，别抢正文 |
| ``tint`` | 卡片填充、chip 底 | 与正文 ``#3D4A5C`` ≥ 7（AAA），因为字号会被缩到 6pt |

``deep`` 不手写：由 ``main`` 向深色混合 30% 得到。手写四套十六个色值必然出错，而且
换主题时要一个个重算 —— 现在改 ``main`` 一个数，``deep`` 自动跟上。

**为什么必须有 ``deep``**：第一版直接拿 ``main`` 当文字色，实测对白底只有 3.2:1、
对浅底 2.9:1，chip 里 6pt 的中文印出来发虚。3.2 连 AA 都不到，不是"看着还行"的问题。

## 灰度可分性：诚实一点的说明

主色转灰度后的**相对亮度**都落在 0.07~0.28 一带，槽位之间只差 0.01~0.03 ——
"只靠明暗区分四列"这条路走不通。真正的区分靠三样：**色相**（相邻槽位 ≥25°）、
**位置**（列的位置是固定的）、**文字标签**。浅底 tint 更接近白（相对亮度 0.85+），
黑白打印时整片趋同，四列的分组线索全靠描边与标签 —— 参考版式也是这样。

所以这里守住三条**能验的**性质（``tests/test_diagram.py`` 逐主题检查）：

1. ``deep`` 对 ``tint`` ≥ 4.5、对白底 ≥ 4.5（小字能看清）；
2. ``tint`` 对正文 ``#3D4A5C`` ≥ 7（正文压在浅底上不发灰）；
3. 四个槽位的色相两两相差 ≥ 25°（彩印时一眼分得开）。

改颜色只改 ``theme.py``；这个文件只放"颜色是什么、怎么算深一档"。
"""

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


#: 旧版静态色板。新代码请走 ``theme.py``（按主题提供槽位），这里只为兼容保留。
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
