"""技术路线图的外观风格（theme + 形状变体）。

## 为什么"不雷同"不能靠随机

用户要的是"每个人的图长得不一样"。最省事的做法是渲染时 `random.choice` 一个配色 ——
但那样**同一份 spec 每出一次图就换一个样**：改完正文重出一张，前后两张图像是两个
人画的，论文里图号对不上、答辩时被问"这张和上文那张是一套吗"。

所以风格由**内容指纹**决定：

```
风格 = 查表( sha256(内容规范化后的 JSON) )
```

- 同一份内容 → 永远同一个风格（可复现，重出不跳变）；
- 不同内容 → 落到不同风格（用户的图不会撞脸）；
- 想强制某个外观 → spec 里写 ``"style": "ocean"``，指纹不再参与。

## 槽位而不是颜色名

spec 里的 ``accent`` 取 ``blue / green / orange / purple / gray`` 是**槽位别名**，
不是说"这列必须是蓝的"：槽位 0 在 ``paper`` 里是商务蓝，在 ``morandi`` 里是雾蓝，
在 ``sunset`` 里是砖红。这样换主题不用改内容，也不会出现"绿色主题里还留着一列蓝"。

## 形状也是风格的一部分

只换颜色，"不雷同"是很弱的：两张图布局一模一样、只是换了个色相，一眼还是一套模板。
所以风格还带四个形状维度（表头 / 行首 / 卡片 / 箭头），组合出来的差异是结构级的。

**组合必须预校验**：不是所有组合都好看（比如"无边框卡片 + tint 底色"会糊成一片），
所以候选是 ``LOOKS`` 这张**人工筛过的清单**，指纹只在清单里挑，不自由组合。
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from typing import Any

from diagram.palette import INK, Tone

__all__ = [
    "LOOKS",
    "THEMES",
    "Look",
    "Style",
    "content_seed",
    "resolve",
    "style_for",
    "tone_of",
]


@dataclass(frozen=True)
class Style:
    """一次渲染用的完整外观：版式 + 五组颜色 + 四个形状维度 + 圆角倍率。"""

    name: str
    slots: tuple[Tone, Tone, Tone, Tone]
    neutral: Tone
    ink: dict[str, str]
    layout: str = "matrix"   # matrix / swimlane / band
    header: str = "pill"     # pill / block / bar
    rail: str = "chip"       # chip / numeral / bar
    card: str = "outline"    # outline / tint / left
    arrow: str = "line"      # line / chevron / block
    ornament: str = "diamond"  # diamond / bar / none
    radius: float = 1.0

    def tone(self, accent: str) -> Tone:
        """按槽位别名取色。认不得的名字报错并列出可选值。"""
        return tone_of(self, accent)


def _mix_white(color: str, fraction: float) -> str:
    """向白色混合：``fraction=0`` 原色，``1`` 纯白。浅底与描边都由主色推。"""
    text = color.lstrip("#")
    out = []
    for i in (0, 2, 4):
        channel = int(text[i : i + 2], 16)
        out.append(round(channel + (255 - channel) * fraction))
    return "#" + "".join(f"{v:02X}" for v in out)


def _slot(main: str) -> Tone:
    """一个槽位：只给主色，浅底与描边按比例推出来。

    手写 ``line`` / ``tint`` 的后果是十六个色值彼此不协调（"这个浅底偏灰、那个偏黄"），
    而且换主色时总有几个忘了改。按比例推出来的色相天然一致。
    """
    return Tone(main=main, line=_mix_white(main, 0.58), tint=_mix_white(main, 0.90))


#: 槽位别名 → 槽位序号（-1 表示中性灰）。
#: 名字保留 ``blue`` 这些旧写法是为了老 spec 不用改；语义上是"第 1 主色"。
_SLOTS: dict[str, int] = {
    "blue": 0, "primary": 0, "一": 0,
    "green": 1, "secondary": 1, "二": 1,
    "orange": 2, "tertiary": 2, "三": 2,
    "purple": 3, "accent": 3, "四": 3,
    "gray": -1, "neutral": -1, "中性": -1,
}


def tone_of(style: Style, accent: str) -> Tone:
    """按别名取色；认不得就报错并列出可用槽位。"""
    index = _SLOTS.get(accent)
    if index is None:
        raise ValueError(
            f"不认识的 accent {accent!r}；可用槽位：{'、'.join(sorted(_SLOTS))}"
        )
    return style.neutral if index < 0 else style.slots[index]


#: 六套主题，每套只写 4 个主色（浅底 / 描边 / 深色档全部推导）。
#: 选色标准见 ``palette.py``：色相两两 ≥25°，深色档对浅底 ≥4.5。
_THEME_MAINS: dict[str, tuple[str, str, str, str]] = {
    # 学术蓝绿橙紫：最"安全"的一套，投中文期刊的默认观感
    "paper": ("#2E6DB4", "#2E8F5C", "#D3793C", "#6B589C"),
    # 莫兰迪灰调：饱和度很低，适合印刷品与封面图
    "morandi": ("#4A6E8A", "#5F8468", "#A9745A", "#6E5F7D"),
    # 深海 + 沙金：对比强，投影仪上也清楚
    "ocean": ("#1B5170", "#2C8377", "#B5852F", "#4C5391"),
    # 松林：深绿主导，暖赭点题
    "forest": ("#2F6B4F", "#6B7F3A", "#A75A3C", "#4A5A72"),
    # 石板冷灰：低饱和四色，最克制，适合正文里的小图
    "slate": ("#35506B", "#5E7A52", "#A0703A", "#6B5A76"),
    # 落日：砖红主导，暖调海报感
    "sunset": ("#A8442F", "#B8862A", "#8E4A6B", "#3E5C7E"),
}

#: 主题名 → Style（"第一种组合"的母版；具体外观由 ``LOOKS`` 决定）
THEMES: dict[str, Style] = {
    name: Style(
        name=name,
        slots=(_slot(mains[0]), _slot(mains[1]), _slot(mains[2]), _slot(mains[3])),
        neutral=_slot("#4B5563"),
        ink=dict(INK),
    )
    for name, mains in _THEME_MAINS.items()
}


@dataclass(frozen=True)
class Look:
    """一种预校验过的完整外观 = 主题 + 形状组合。"""

    theme: str
    layout: str
    header: str
    rail: str
    card: str
    arrow: str
    ornament: str
    radius: float

    @property
    def name(self) -> str:
        return f"{self.theme}-{self.layout}-{self.header}-{self.rail}"

    def build(self) -> Style:
        base = THEMES[self.theme]
        return Style(
            name=self.name,
            slots=base.slots,
            neutral=base.neutral,
            ink=dict(base.ink),
            layout=self.layout,
            header=self.header,
            rail=self.rail,
            card=self.card,
            arrow=self.arrow,
            ornament=self.ornament,
            radius=self.radius,
        )


def _look(
    theme: str, layout: str, header: str, rail: str, card: str, arrow: str,
    ornament: str, radius: float,
) -> Look:
    return Look(theme, layout, header, rail, card, arrow, ornament, radius)


#: **人工筛过的**组合清单。指纹只在这张表里挑，所以"闭眼挑也不会挑出难看的"。
#: 六个主题 × 三种版式 = 18 套外观；``test_every_look_renders`` 逐套渲染验证。
#:
#: 三种版式的差别是**结构级**的，不是换个色就算另一套模板：
#:
#: | layout | 长什么样 |
#: |---|---|
#: | ``matrix`` | 左侧编号行首 + 右侧若干列，格子对齐成网格（最像表格） |
#: | ``swimlane`` | 每列一条贯通的浅底泳道，行与行之间用细线分，不用箭头 |
#: | ``band`` | 每一行是一条通栏色带，阶段名在带内左上，内容在带内横排 |
LOOKS: tuple[Look, ...] = (
    _look("paper", "matrix", "pill", "chip", "outline", "line", "diamond", 1.0),
    _look("paper", "swimlane", "block", "bar", "outline", "chevron", "bar", 0.8),
    _look("paper", "band", "bar", "numeral", "tint", "block", "none", 1.3),
    _look("morandi", "band", "block", "numeral", "tint", "chevron", "bar", 0.7),
    _look("morandi", "matrix", "pill", "chip", "outline", "line", "none", 1.1),
    _look("morandi", "swimlane", "bar", "bar", "tint", "chevron", "bar", 0.6),
    _look("ocean", "swimlane", "bar", "chip", "outline", "line", "none", 1.0),
    _look("ocean", "matrix", "pill", "numeral", "tint", "chevron", "diamond", 1.2),
    _look("ocean", "band", "block", "bar", "outline", "block", "bar", 0.7),
    _look("forest", "matrix", "pill", "bar", "outline", "line", "diamond", 1.4),
    _look("forest", "band", "block", "chip", "tint", "chevron", "none", 0.9),
    _look("forest", "swimlane", "bar", "numeral", "outline", "line", "bar", 1.0),
    _look("slate", "band", "block", "numeral", "tint", "chevron", "bar", 0.5),
    _look("slate", "matrix", "pill", "chip", "outline", "line", "none", 0.8),
    _look("slate", "swimlane", "bar", "bar", "tint", "block", "bar", 0.6),
    _look("sunset", "swimlane", "bar", "chip", "tint", "block", "none", 1.6),
    _look("sunset", "band", "pill", "bar", "outline", "chevron", "diamond", 1.2),
    _look("sunset", "matrix", "block", "numeral", "left", "line", "bar", 0.8),
)


def _canonical(payload: Any) -> str:
    """内容规范化：键排序 + 紧凑分隔符，保证同一份内容得出同一个字符串。"""
    return json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def content_seed(title: str, columns: list[str], rows: list[str], extra: str = "") -> str:
    """风格指纹：只看"结构性内容"，不看 width / print_cm。

    为什么排除这些：用户把图从 17cm 改成 24cm，不该换一套配色 —— 那是同一个作者
    的同一张图。指纹只跟着**文字与结构**走。
    """
    return hashlib.sha256(
        _canonical({"title": title, "columns": columns, "rows": rows, "extra": extra}).encode("utf-8")
    ).hexdigest()


def resolve(spec: Any, seed: str) -> Style:
    """把 spec 里的 ``style`` 解析成 Style。

    - ``"auto"`` / 缺省：按指纹在 ``LOOKS`` 里挑一种；
    - 主题名（``"ocean"``）：用该主题的**第一种**组合（可预测）；
    - ``"ocean-pill-numeral-tint"`` 这种全名：精确指定；
    - ``{"theme": "ocean", "header": "bar"}``：在主题内挑第一个匹配的组合。
    """
    if spec is None or spec == "" or spec == "auto":
        index = int(seed[:8], 16) % len(LOOKS)
        return LOOKS[index].build()

    if isinstance(spec, dict):
        theme = str(spec.get("theme", ""))
        if theme not in THEMES:
            raise ValueError(f"不认识的 theme {theme!r}；可选：{'、'.join(THEMES)}")
        candidates = [look for look in LOOKS if look.theme == theme]
        for key in ("header", "rail", "card", "arrow", "ornament"):
            if key in spec:
                candidates = [look for look in candidates if getattr(look, key) == spec[key]]
        if not candidates:
            raise ValueError(f"主题 {theme} 下没有匹配 {spec} 的组合，换一个字段试试")
        return candidates[0].build()

    name = str(spec)
    if name in THEMES:
        return next(look for look in LOOKS if look.theme == name).build()
    for look in LOOKS:
        if look.name == name:
            return look.build()
    raise ValueError(
        f"不认识的 style {name!r}；可选主题：{'、'.join(THEMES)}，"
        f"或全名（如 {LOOKS[0].name}）"
    )


def style_for(roadmap: Any, override: Any = None) -> Style:
    """给一张图定风格：显式 override > spec.style > 内容指纹。"""
    seed = content_seed(
        roadmap.title,
        [column.title for column in roadmap.columns],
        [row.title for row in roadmap.rows],
        extra=roadmap.subtitle,
    )
    chosen = override if override is not None else getattr(roadmap, "style", "auto")
    return resolve(chosen, seed)

