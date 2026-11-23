"""可复用渲染件（C 的私有资产）。

把"页面上看起来像设计师做的东西"抽成一堆纯函数：纯函数返回 HTML/SVG 字符串，
能被单测覆盖（``tests/test_interface_components.py``），也方便页面层随便拼。

三个关键件：

- ``graph_svg()``：**自绘 SVG 流程图**。不用 matplotlib + networkx 出 PNG，
  理由有三个：① 中文字体在 matplotlib 里是豆腐块重灾区；② 静态 PNG 没法高亮
  "当前执行到哪个节点"；③ 矢量图缩放不糊，投屏效果好。``position`` 缺失
  （手绘识别出来的图经常全 0）时自动退化成按拓扑层次分层布局。
- ``timeline()``：执行事件回放，当前步高亮 + 变量 chip。
- ``metrics()`` / ``badge()``：bento 指标卡与状态徽章。

所有函数都**不读全局状态**，配色从 ``theme.palette()`` 传入。
"""

from __future__ import annotations

import html
import math
import re
import unicodedata
import zlib
from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from typing import Any, NamedTuple

import streamlit as st

from interface import theme

__all__ = [
    "ascii_slug",
    "badge",
    "card",
    "clean_records",
    "empty_state",
    "graph_canvas",
    "graph_svg",
    "hero",
    "marquee",
    "metrics",
    "section",
    "svg_document",
    "timeline",
    "working",
    "working_markup",
]

# ---------------------------------------------------------------- 基础


def esc(value: Any) -> str:
    """HTML 转义。用户输入（项目名、节点 label）一律过这一层再拼标签。"""
    return html.escape("" if value is None else str(value), quote=True)


def _p() -> dict[str, str]:
    """当前配色的快捷入口。"""
    return theme.palette(theme.current_mode())


def _render(markup: str) -> None:
    st.markdown(markup, unsafe_allow_html=True)


#: 公开别名：页面层要拼自定义 HTML 时用它，别去碰下划线函数
render_html = _render


# ---------------------------------------------------------------- 文本组件


def hero(
    title: str,
    subtitle: str = "",
    *,
    eyebrow: str = "",
    grad: str = "",
    badges: Iterable[tuple[str, str]] = (),
) -> None:
    """页头：小标签 + 大标题（可指定渐变片段）+ 一句说明 + 状态徽章。"""
    body = f'<div class="s2w-eyebrow">{esc(eyebrow)}</div>' if eyebrow else ""
    heading = esc(title)
    if grad and grad in title:
        # 只给命中的片段上渐变，其余保持实色，避免整句都在发光
        heading = (
            esc(title).replace(esc(grad), f'<span class="s2w-grad">{esc(grad)}</span>', 1)
        )
    body += f'<h1 class="s2w-h1">{heading}</h1>'
    if subtitle:
        body += f'<p class="s2w-sub">{esc(subtitle)}</p>'
    chips = "".join(badge(text, tone) for text, tone in badges)
    if chips:
        body += f'<div style="margin-top:12px;display:flex;gap:8px;flex-wrap:wrap">{chips}</div>'
    _render(f'<div class="s2w-hero">{body}</div>')


def section(title: str, desc: str = "") -> None:
    """区块标题（比 ``st.subheader`` 更紧凑，右侧可带一句灰字说明）。"""
    extra = f'<span class="s2w-section-desc">{esc(desc)}</span>' if desc else ""
    _render(f'<div class="s2w-section"><span class="s2w-section-title">{esc(title)}</span>{extra}</div>')


@contextmanager
def working(title: str, hint: str = "", *, steps: Iterable[str] = ()) -> Iterator[None]:
    """等一个**阻塞调用**时显示的等待卡（替代 ``st.spinner`` 的细圈）。

    为什么自己画：``st.spinner`` 在深底上只剩一根 12px 灰线、字号也压不住版面，
    十几秒下来像页面死了。这里给一张卡：标题、耗时预期、会流动的进度条，
    外加一行"它在干什么"。

    ``steps`` 是**环节说明**，不是进度：调用是阻塞的，中间没法更新 UI，
    所以绝不能标"当前在第 2 步"——那是在编进度。只把必经环节列出来，
    让用户知道这段时间花在哪、值得等。

    用法::

        with c.working("正在识别这张图", "通常 10–25 秒", steps=["读框线", "认文字", "连拓扑"]):
            graph = svc.create_from_image(data, domain)
    """
    slot = st.empty()
    with slot.container():
        _render(working_markup(title, hint, steps))
    try:
        yield
    finally:
        slot.empty()


def working_markup(title: str, hint: str = "", steps: Iterable[str] = ()) -> str:
    """等待卡的 HTML（纯函数，便于单测；配色全走 CSS 变量，深/浅两套自适应）。"""
    chips = "".join(f"<b>{esc(step)}</b>{arrow}" for step, arrow in _with_arrows(list(steps)))
    return (
        '<div class="s2w-work">'
        '<div class="s2w-work-head">'
        '<span class="s2w-work-dots"><i></i><i></i><i></i></span>'
        f'<span class="s2w-work-title">{esc(title)}</span>'
        + (f'<span class="s2w-work-hint">{esc(hint)}</span>' if hint else "")
        + "</div>"
        '<div class="s2w-work-bar"><span></span></div>'
        + (f'<div class="s2w-work-steps">{chips}</div>' if chips else "")
        + "</div>"
    )


def _with_arrows(steps: list[str]) -> list[tuple[str, str]]:
    """给阶段名配上箭头（末项不带），返回 (名字, 箭头 HTML)。"""
    return [(step, "" if i == len(steps) - 1 else "<em>→</em>") for i, step in enumerate(steps)]


def badge(text: str, tone: str = "info", *, dot: bool = False) -> str:
    """状态徽章。``tone`` ∈ ok / warn / err / info / mute。"""
    live = " live" if dot else ""
    prefix = f'<span class="s2w-dot{live}"></span>' if dot else ""
    return f'<span class="s2w-badge {esc(tone)}">{prefix}{esc(text)}</span>'


def metrics(items: Iterable[dict[str, Any]]) -> None:
    """bento 指标网格。每项：``{"label","value","hint","tone"}``。"""
    cells: list[str] = []
    for item in items:
        tone = item.get("tone") or ""
        hint = item.get("hint")
        hint_html = f'<div class="s2w-metric-hint">{esc(hint)}</div>' if hint else ""
        cells.append(
            f'<div class="s2w-metric{" tone-" + tone if tone else ""}">'
            f'<div class="s2w-metric-label">{esc(item.get("label", ""))}</div>'
            f'<div class="s2w-metric-value {esc(tone)}">{esc(item.get("value", "-"))}</div>'
            f"{hint_html}</div>"
        )
    _render(f'<div class="s2w-bento">{"".join(cells)}</div>')


def card(title: str, body: str, *, badge_html: str = "") -> None:
    """玻璃卡片（标题 + 一段说明）。``body`` 视为纯文本，需要富文本请自己拼。"""
    chip = f'<span style="margin-left:auto">{badge_html}</span>' if badge_html else ""
    _render(
        f'<div class="s2w-card"><div class="s2w-card-title">{esc(title)}{chip}</div>'
        f'<p class="s2w-card-body">{esc(body)}</p></div>'
    )


def empty_state(title: str, hint: str = "") -> None:
    """空状态占位，比 st.info 更"设计感"，也避免用户以为页面挂了。"""
    _render(
        f'<div class="s2w-empty"><div class="s2w-empty-title">{esc(title)}</div>'
        f"<div>{esc(hint)}</div></div>"
    )


def marquee(items: Iterable[str]) -> None:
    """顶部跑马灯（演示时当"正在发生什么"的氛围条）。内容重复一份实现无缝滚动。"""
    texts = [esc(t) for t in items if t]
    if not texts:
        return
    track = "".join(f"<span>{t}</span>" for t in texts)
    _render(f'<div class="s2w-marquee"><div class="s2w-marquee-track">{track}{track}</div></div>')


# ---------------------------------------------------------------- 时间线


_STATUS_CLASS = {"success": "ok", "failed": "err", "skipped": "mute", "running": "warn"}
_STATUS_TEXT = {"success": "成功", "failed": "失败", "skipped": "跳过", "running": "进行中"}


#: 时间轴一次渲染的事件条数上限（当前步之前 / 之后）。
#: 事件流最长能到 2 万条（见 config.exec_max_events），全量渲染 = 两万个 DOM 节点，
#: 浏览器会直接卡死。回放页的用途是"看当前这步和上下文"，不是浏览全部。
_WINDOW_BEFORE = 80
_WINDOW_AFTER = 20


def timeline_window(total: int, cursor: int) -> tuple[int, int]:
    """时间轴渲染窗口 ``[start, end)``。

    抽成纯函数是为了能直接验边界（第一条 / 最后一条 / 不足一屏），
    不用为了一个越界 bug 去起 Streamlit。
    """
    start = max(0, cursor - _WINDOW_BEFORE)
    end = min(total, cursor + _WINDOW_AFTER + 1)
    return start, end


def timeline(events: list[Any], cursor: int) -> None:
    """执行事件回放。``cursor`` 是"看到第几步"（0 基），当前步高亮。

    变量是**执行后快照**，只展示当前这一步的（全量展示会糊成一片）。
    只渲染游标附近的窗口，两端用省略提示交代剩余步数。
    """
    if not events:
        empty_state("还没有事件", "先在左侧填输入参数，再点「开始执行」")
        return

    start, end = timeline_window(len(events), cursor)

    blocks: list[str] = []
    if start:
        blocks.append(
            f'<div class="s2w-ev"><div class="s2w-ev-msg">… 前面还有 {start} 步'
            "（用「← 上一步」往回翻，或开自动播放）</div></div>"
        )

    for idx in range(start, end):
        ev = events[idx]
        status = getattr(ev, "status", "success")
        active = " active" if idx == cursor else ""
        kind_class = _STATUS_CLASS.get(status, "mute")
        variables = getattr(ev, "variables", None) or {}
        chips = "".join(
            f'<span class="s2w-chip">{esc(k)} = <b>{esc(_short(v))}</b></span>'
            for k, v in list(variables.items())[:8]
        )
        chip_row = f'<div class="s2w-var-chips">{chips}</div>' if chips else ""
        nxt = getattr(ev, "next_node", None)
        arrow = f'<span class="s2w-badge mute">→ {esc(nxt)}</span>' if nxt else ""
        blocks.append(
            f'<div class="s2w-ev {kind_class}{active}">'
            f'<div class="s2w-ev-head">'
            f'<span class="s2w-ev-step">#{getattr(ev, "step", idx + 1)}</span>'
            f'<span class="s2w-ev-node">{esc(getattr(ev, "node_id", ""))}</span>'
            f"{badge(_STATUS_TEXT.get(status, status), kind_class)}"
            f"{arrow}</div>"
            f'<div class="s2w-ev-msg">{esc(getattr(ev, "message", ""))}</div>'
            f"{chip_row}</div>"
        )

    if end < len(events):
        blocks.append(
            f'<div class="s2w-ev"><div class="s2w-ev-msg">… 后面还有 {len(events) - end} 步</div></div>'
        )

    _render(f'<div class="s2w-timeline">{"".join(blocks)}</div>')


def _short(value: Any, limit: int = 22) -> str:
    """变量值的短展示：长字符串/列表截断，None 显示成字面量。"""
    text = "None" if value is None else str(value)
    return text if len(text) <= limit else text[: limit - 1] + "…"


# ---------------------------------------------------------------- 图渲染（SVG）

#: 普通节点尺寸（图形单位，最终由 viewBox 缩放）
NODE_W, NODE_H = 156, 58
#: 菱形（判断/循环）需要更方正的框，否则文字压到斜边上
DIAMOND_W, DIAMOND_H = 148, 88

_BRANCH_KINDS = {"CONDITION", "WHILE", "FOR"}
_TERMINAL_KINDS = {"START", "END"}
_IO_KINDS = {"INPUT", "OUTPUT"}

#: 每种节点在中文字典里的简称（图例与无障碍标题用）
KIND_ZH = {
    "START": "开始",
    "END": "结束",
    "PROCESS": "处理",
    "INPUT": "输入",
    "OUTPUT": "输出",
    "CONDITION": "判断",
    "FOR": "for",
    "WHILE": "while",
    "SUBFLOW": "子流程",
    "PARALLEL": "并行",
    "JOIN": "汇合",
    "TOOL_CALL": "工具",
    "HUMAN": "人工",
    "WAIT": "等待",
    "TRY": "异常",
}


def _size_of(kind: str, scale: float = 1.0) -> tuple[float, float]:
    w, h = (DIAMOND_W, DIAMOND_H) if kind in _BRANCH_KINDS else (NODE_W, NODE_H)
    return w * scale, h * scale


#: 坐标离群判据：任一坐标超过 ``_OUTLIER_ABS``，或偏离中位数 ``_OUTLIER_MAD_K`` 倍 MAD，
#: 就认为这张图混入了"哨兵坐标"（占位值而不是真实像素），整图改用层次布局。
#: 踩过的坑：sketch 通道补出来的 END 曾用 ``y=1e6`` 当"排最后"的标记，画布被拉成
#: 112 万像素高，整张图缩成一条缝 —— 看起来像"识别彻底失败"。
_OUTLIER_ABS = 50_000.0
_OUTLIER_MAD_K = 20.0


def _has_sentinel_coord(values: list[float]) -> bool:
    """坐标里是否混进了哨兵值（1e6 这类占位，而不是像素坐标）。"""
    if any(abs(v) > _OUTLIER_ABS for v in values):
        return True
    if len(values) < 4:  # 点太少时 MAD 不可靠，只信上面的绝对阈值
        return False
    ordered = sorted(values)
    mid = ordered[len(ordered) // 2]
    devs = sorted(abs(v - mid) for v in values)
    mad = devs[len(devs) // 2]
    if mad <= 0:  # 一半以上的点重合：不是离群，是"挤在一起"，另有判据处理
        return False
    limit = _OUTLIER_MAD_K * 1.4826 * mad
    return any(abs(v - mid) > limit for v in values)


def _positions(graph: Any) -> dict[str, tuple[float, float]]:
    """取坐标；退化（全 0 / 全同一点 / 混入哨兵值）时按拓扑层次重排。

    手绘识别出的图 ``position`` 常常全是 0 —— 直接画会叠成一坨，
    所以这里必须有兜底，而不是"让用户自己发现图糊了"。

    三种情况都重排：
    - 全部挤在 30px 以内（等于没坐标）；
    - 混入哨兵值（某个轴跨度大到不可能是像素坐标）；
    - 单点离群（一个坐标偏离中位数几十倍 MAD）—— 单个假坐标就够毁掉整张图。
    """
    raw = {
        n.id: (float(n.position.get("x", 0.0)), float(n.position.get("y", 0.0)))
        for n in graph.nodes
    }
    xs = [p[0] for p in raw.values()]
    ys = [p[1] for p in raw.values()]
    spread_x = (max(xs) - min(xs)) if xs else 0.0
    spread_y = (max(ys) - min(ys)) if ys else 0.0
    if len(raw) < 2 or (spread_x <= 30 and spread_y <= 30):
        return _layered(graph)
    if _has_sentinel_coord(xs) or _has_sentinel_coord(ys):
        return _layered(graph)
    return raw


def _layered(graph: Any) -> dict[str, tuple[float, float]]:
    """按 BFS 层次布局：入口在最左，逐层向右，同层向下排。"""
    succ: dict[str, list[str]] = {}
    pred_count: dict[str, int] = {n.id: 0 for n in graph.nodes}
    for edge in graph.edges:
        succ.setdefault(edge.from_, []).append(edge.to)
        if edge.to in pred_count:
            pred_count[edge.to] += 1

    starts = [n.id for n in graph.nodes if n.kind.value == "START"] or [
        nid for nid, cnt in pred_count.items() if cnt == 0
    ]
    if not starts and graph.nodes:
        starts = [graph.nodes[0].id]

    level: dict[str, int] = {}
    queue: list[tuple[str, int]] = [(sid, 0) for sid in starts]
    while queue:
        node_id, depth = queue.pop(0)
        if node_id in level:
            continue
        level[node_id] = depth
        for nxt in succ.get(node_id, []):
            queue.append((nxt, depth + 1))

    # 环外孤立节点（不可达）单独排到最后一层，别丢
    orphan_level = (max(level.values()) + 1) if level else 0
    for node in graph.nodes:
        level.setdefault(node.id, orphan_level)

    buckets: dict[int, list[str]] = {}
    for node in graph.nodes:
        buckets.setdefault(level.get(node.id, 0), []).append(node.id)

    x_gap, y_gap = 232.0, 118.0
    out: dict[str, tuple[float, float]] = {}
    for depth, ids in buckets.items():
        offset = -(len(ids) - 1) * y_gap / 2
        for idx, node_id in enumerate(ids):
            out[node_id] = (depth * x_gap, offset + idx * y_gap)
    return out


def _layout_scale(pos: dict[str, tuple[float, float]], edges) -> tuple[float, float]:
    """按"相邻节点实际间距"反推 (坐标放大系数, 节点缩小系数)。

    为什么需要：``position`` 是人填或识别出来的，间距毫无规律。仓库里的
    ``sum_to_n`` 就用 160px 间距配 156px 宽的框 —— 画出来两个框只差 4px，
    看着像贴在一起。这里取间距中位数：
    ① 先把坐标整体拉开（最多 1.2 倍，再多整图就被压得看不清）；
    ② 拉开后仍挤，就按比例缩小节点框（最小 0.78 倍）。
    """
    gaps: list[float] = []
    for edge in edges:
        a, b = pos.get(edge.from_), pos.get(edge.to)
        if a is None or b is None:
            continue
        dx, dy = abs(b[0] - a[0]), abs(b[1] - a[1])
        if dx >= dy and dx > 0:
            gaps.append(dx)
        elif dy > 0:
            # 垂直间距天然更密（节点高只有宽的 1/3），折算成等效水平间距再取中位数
            gaps.append(dy * 2.2)
    if not gaps:
        return 1.0, 1.0

    gaps.sort()
    gap = gaps[len(gaps) // 2]
    spread = min(1.2, max(1.0, (NODE_W + 58) / gap))
    room = gap * spread
    shrink = min(1.0, max(0.78, (room - 46) / NODE_W))
    return spread, shrink


def _wrap_label(text: str, max_units: int, max_lines: int = 2) -> list[str]:
    """按显示宽度折行（中文算 2 单位），超行数用省略号收尾。"""
    if not text:
        return [""]
    lines: list[str] = []
    current = ""
    used = 0
    for ch in text:
        w = 2 if unicodedata.east_asian_width(ch) in "WF" else 1
        if used + w > max_units and current:
            lines.append(current)
            current, used = "", 0
            if len(lines) == max_lines:
                lines[-1] = lines[-1][:-1] + "…"
                return lines
        current += ch
        used += w
    if current:
        lines.append(current)
    return lines[:max_lines]


def _shape(
    kind: str, cx: float, cy: float, size: tuple[float, float], pal: dict[str, str], *, hot: bool
) -> str:
    """按节点类型画形状。SVG 里没有"主题"，颜色必须全部内联。"""
    w, h = size
    unit = w / NODE_W  # 缩放后的形状细节（平行四边形斜切、六边形切角）跟着一起缩
    hw, hh = w / 2, h / 2
    stroke = pal["accent"] if hot else pal["border_strong"]
    width = 2.6 if hot else 1.5
    fill = pal["accent_bg"] if hot else pal["panel_solid"]
    common = f'fill="{fill}" stroke="{stroke}" stroke-width="{width}"'

    if kind in _TERMINAL_KINDS:
        return (
            f'<rect x="{cx - hw:.1f}" y="{cy - hh:.1f}" width="{w:.1f}" height="{h:.1f}" '
            f'rx="{hh:.1f}" {common}/>'
        )
    if kind in _BRANCH_KINDS:
        points = (
            f"{cx:.1f},{cy - hh:.1f} {cx + hw:.1f},{cy:.1f} "
            f"{cx:.1f},{cy + hh:.1f} {cx - hw:.1f},{cy:.1f}"
        )
        return f'<polygon points="{points}" {common}/>'
    if kind in _IO_KINDS:
        skew = 16.0 * unit
        points = (
            f"{cx - hw + skew:.1f},{cy - hh:.1f} {cx + hw:.1f},{cy - hh:.1f} "
            f"{cx + hw - skew:.1f},{cy + hh:.1f} {cx - hw:.1f},{cy + hh:.1f}"
        )
        return f'<polygon points="{points}" {common}/>'
    if kind == "JOIN":
        cut = 14.0 * unit
        points = (
            f"{cx - hw + cut:.1f},{cy - hh:.1f} {cx + hw - cut:.1f},{cy - hh:.1f} "
            f"{cx + hw:.1f},{cy:.1f} {cx + hw - cut:.1f},{cy + hh:.1f} "
            f"{cx - hw + cut:.1f},{cy + hh:.1f} {cx - hw:.1f},{cy:.1f}"
        )
        return f'<polygon points="{points}" {common}/>'
    dash = ' stroke-dasharray="6 4"' if kind in {"HUMAN", "WAIT", "TRY", "SUBFLOW"} else ""
    return (
        f'<rect x="{cx - hw:.1f}" y="{cy - hh:.1f}" width="{w:.1f}" height="{h:.1f}" '
        f'rx="{13 * unit:.1f}" {common}{dash}/>'
    )


def _exit_point(
    ax: float, ay: float, bx: float, by: float, hw: float, hh: float
) -> tuple[float, float]:
    """从矩形中心沿 (a→b) 方向射出，求与矩形边框的交点（箭头要贴边，不能戳进框里）。"""
    dx, dy = bx - ax, by - ay
    if dx == 0 and dy == 0:
        return ax, ay
    tx = hw / abs(dx) if dx else math.inf
    ty = hh / abs(dy) if dy else math.inf
    t = min(tx, ty)
    return ax + dx * t * 1.02, ay + dy * t * 1.02


def _segment(x1: float, y1: float, x2: float, y2: float) -> tuple[str, float, float]:
    """返回 (直线 path d, 线段中点 x, 线段中点 y)。

    以前这里画的是三次贝塞尔曲线：看着"柔"，但两条边挨得近时曲线会互相
    穿插、绕出一团看不出谁接谁的花；改直线后"上→下"的方向感一眼就成立。
    代价是 A→C 的长边可能从中间的 C 框上压过去 —— 认了：分层布局下这种
    边本来就少，而"看不清走向"比"偶尔压一格"更耽误事。
    """
    d = f"M {x1:.1f},{y1:.1f} L {x2:.1f},{y2:.1f}"
    return d, (x1 + x2) / 2, (y1 + y2) / 2


class _Frame(NamedTuple):
    """一张图画出来需要的全部几何量。别用裸 tuple：漏一个字段就得数下标。"""

    pos: dict[str, tuple[float, float]]
    sizes: dict[str, tuple[float, float]]
    min_x: float
    min_y: float
    vb_w: float
    vb_h: float
    shrink: float


def _frame(graph: Any) -> _Frame:
    """算出画一张图需要的坐标系。

    抽出来是为了让"这张图有多宽"能被别处问到 —— 图比容器宽的时候要提示
    "左右拖动查看"，不然右侧节点被裁一半，看着像渲染坏了。
    """
    pos = _positions(graph)
    spread, shrink = _layout_scale(pos, graph.edges)
    if spread != 1.0:
        pos = {nid: (x * spread, y * spread) for nid, (x, y) in pos.items()}
    sizes = {n.id: _size_of(n.kind.value, shrink) for n in graph.nodes}

    xs = [pos[n.id][0] for n in graph.nodes]
    ys = [pos[n.id][1] for n in graph.nodes]
    # 上下留白够放节点 id 标签即可，留太多会把图压成一条细线
    pad_x, pad_y = NODE_W * shrink * 0.7, NODE_H * shrink * 0.95
    min_x, max_x = min(xs) - pad_x, max(xs) + pad_x
    min_y, max_y = min(ys) - pad_y, max(ys) + pad_y
    return _Frame(
        pos=pos,
        sizes=sizes,
        min_x=min_x,
        min_y=min_y,
        vb_w=max(max_x - min_x, 320.0),
        vb_h=max(max_y - min_y, 200.0),
        shrink=shrink,
    )


def natural_width(graph: Any) -> float:
    """这张图按自然尺寸画出来有多宽（px）。比容器宽就得横向滚。"""
    if graph is None or not graph.nodes:
        return 0.0
    return _frame(graph).vb_w


def natural_height(graph: Any) -> float:
    """这张图按自然尺寸画出来有多高（px）。

    校正页用它决定画布给多高：小图不该留一大块空白，大图要能内部滚动，
    否则一条长流程会把下面的编辑面板整个推到屏幕外面。
    """
    if graph is None or not graph.nodes:
        return 0.0
    return _frame(graph).vb_h


def graph_svg(
    graph: Any,
    *,
    highlight: str | None = None,
    mode: str | None = None,
    max_width: int = 1180,
    min_render_width: int | None = None,
    clickable: bool = False,
    show_ids: bool = True,
    standalone: bool = False,
) -> str:
    """把 ``FlowGraph`` 画成内联 SVG。

    - ``highlight``：高亮节点 id（执行回放时指"当前走到哪"）。
    - 默认按**自然尺寸**渲染（1 图单位 = 1px）并允许容器横向滚动：
      缩放到 300px 宽的栏里时字号只剩 6~7px，等于没画。宁可让用户滑一下。
    - 推断边（``edge.inferred``）用琥珀色虚线，和实线区分开 ——
      这是"算法猜的，请人工确认"，不能当事实展示。
    - ``clickable``：每个节点包一层 ``<g data-node="id">``，配合
      ``interface.graph_edit`` 的组件，点框即选中（校正页在图上直接改）。
    - ``show_ids``：框下面那行 ``n3``。给人看的图关掉，对照事件流时留着。
    - ``standalone``：按"要存成文件"出图 —— 宽高写死成绝对像素（不写
      ``width="100%"``，否则存下来的文件在别的软件里没有固有尺寸），
      并铺一层底色（不铺的话深色节点落在白底上、浅色主题的字落在黑底上，
      都会糊成一片）。下载走这条路径。
    """
    pal = theme.palette(mode or theme.current_mode())
    if graph is None or not graph.nodes:
        return ""

    frame = _frame(graph)
    pos, sizes = frame.pos, frame.sizes
    min_x, min_y, vb_w, vb_h = frame.min_x, frame.min_y, frame.vb_w, frame.vb_h
    shrink = frame.shrink

    if standalone:
        # 文件里没有页面 CSS，尺寸只能自带；保留 viewBox 让矢量缩放依旧成立
        head = (
            f'<svg xmlns="http://www.w3.org/2000/svg" '
            f'viewBox="{min_x:.1f} {min_y:.1f} {vb_w:.1f} {vb_h:.1f}" '
            f'width="{vb_w:.0f}" height="{vb_h:.0f}" role="img" '
            f'aria-label="流程图：{esc(getattr(graph, "name", ""))}">'
        )
    else:
        head = (
            f'<svg viewBox="{min_x:.1f} {min_y:.1f} {vb_w:.1f} {vb_h:.1f}" '
            f'width="100%" style="max-width:{max_width}px;'
            f'min-width:{min_render_width or int(vb_w)}px;display:block;margin:0 auto" '
            f'xmlns="http://www.w3.org/2000/svg" role="img" '
            f'aria-label="流程图：{esc(getattr(graph, "name", ""))}">'
        )

    parts: list[str] = [head]
    if standalone:
        parts.append(
            f'<rect x="{min_x:.1f}" y="{min_y:.1f}" width="{vb_w:.1f}" height="{vb_h:.1f}" '
            f'fill="{pal["bg"]}"/>'
        )
    parts += [
        # 箭头必须是自包含的 marker：下载出去的 SVG 没有页面上那套 CSS
        "<defs>",
        f'<marker id="s2w-arrow" viewBox="0 0 10 10" refX="9" refY="5" '
        f'markerWidth="7" markerHeight="7" orient="auto-start-reverse">'
        f'<path d="M 0 0 L 10 5 L 0 10 z" fill="{pal["text_faint"]}"/></marker>',
        f'<marker id="s2w-arrow-hot" viewBox="0 0 10 10" refX="9" refY="5" '
        f'markerWidth="7" markerHeight="7" orient="auto-start-reverse">'
        f'<path d="M 0 0 L 10 5 L 0 10 z" fill="{pal["accent"]}"/></marker>',
        f'<marker id="s2w-arrow-guess" viewBox="0 0 10 10" refX="9" refY="5" '
        f'markerWidth="7" markerHeight="7" orient="auto-start-reverse">'
        f'<path d="M 0 0 L 10 5 L 0 10 z" fill="{pal["warn"]}"/></marker>',
        "</defs>",
    ]

    # ---- 边 ----
    for edge in graph.edges:
        if edge.from_ not in pos or edge.to not in pos:
            continue  # 悬空边：结构校验会拦，但草稿态可能出现，渲染时直接跳过
        ax, ay = pos[edge.from_]
        bx, by = pos[edge.to]
        aw, ah = sizes[edge.from_]
        bw, bh = sizes[edge.to]
        x1, y1 = _exit_point(ax, ay, bx, by, aw / 2, ah / 2)
        x2, y2 = _exit_point(bx, by, ax, ay, bw / 2, bh / 2)
        d, mx, my = _segment(x1, y1, x2, y2)

        guessed = bool(getattr(edge, "inferred", None))
        touches_current = highlight in {edge.from_, edge.to} if highlight else False
        if guessed:
            stroke, dash, marker, width = pal["warn"], '7 5', "s2w-arrow-guess", 1.8
        elif touches_current:
            stroke, dash, marker, width = pal["accent"], "", "s2w-arrow-hot", 2.4
        else:
            stroke, dash, marker, width = pal["text_faint"], "", "s2w-arrow", 1.5

        dash_attr = f' stroke-dasharray="{dash}"' if dash else ""
        parts.append(
            f'<path d="{d}" fill="none" stroke="{stroke}" stroke-width="{width}"'
            f'{dash_attr} marker-end="url(#{marker})" opacity="0.9"/>'
        )

        label = edge.label or ("推断" if guessed else "")
        if label:
            color = pal["warn"] if guessed else (
                pal["accent"] if touches_current else pal["text_dim"]
            )
            tw = 15 + len(label) * 8
            parts.append(
                f'<rect x="{mx - tw / 2:.1f}" y="{my - 10:.1f}" width="{tw}" height="20" '
                f'rx="6" fill="{pal["bg_soft"]}" stroke="{color}" stroke-width="1" opacity="0.96"/>'
                f'<text x="{mx:.1f}" y="{my + 4:.1f}" text-anchor="middle" '
                f'font-size="11" font-family="sans-serif" font-weight="600" '
                f'fill="{color}">{esc(label)}</text>'
            )

    # ---- 节点 ----
    for node in graph.nodes:
        cx, cy = pos[node.id]
        w, h = sizes[node.id]
        hot = node.id == highlight
        if clickable:
            parts.append(f'<g class="s2w-node" data-node="{esc(node.id)}">')
        if hot:
            # 选中的框：贴着形状包一圈软光 + 一圈描边。不用大椭圆——宽节点
            # （如 `going_down(S-1)`）配椭圆会在文字后面变成一团模糊虚影。
            pad = max(4.0, 4.0 * shrink)
            parts.append(
                f'<rect x="{cx - w / 2 - pad:.1f}" y="{cy - h / 2 - pad:.1f}" '
                f'width="{w + 2 * pad:.1f}" height="{h + 2 * pad:.1f}" rx="{9 + pad:.1f}" '
                f'fill="{pal["accent"]}" opacity="0.08"/>'
                f'<rect x="{cx - w / 2 - pad:.1f}" y="{cy - h / 2 - pad:.1f}" '
                f'width="{w + 2 * pad:.1f}" height="{h + 2 * pad:.1f}" rx="{9 + pad:.1f}" '
                f'fill="none" stroke="{pal["accent"]}" stroke-width="1.5" opacity="0.65"/>'
            )
        parts.append(_shape(node.kind.value, cx, cy, sizes[node.id], pal, hot=hot))

        label = (node.label or "").strip() or node.id
        # 折行宽度跟着框宽走：框窄了还按 17 单位折行会溢出框外
        font = max(10.0, 12.5 * shrink)
        max_units = max(8, int(w / 8.6))
        lines = _wrap_label(label, max_units)
        line_h = font * 1.2
        first_y = cy - (len(lines) - 1) * line_h / 2 + font * 0.37
        text_fill = pal["accent"] if hot else pal["text"]
        for idx, line in enumerate(lines):
            parts.append(
                f'<text x="{cx:.1f}" y="{first_y + idx * line_h:.1f}" text-anchor="middle" '
                f'font-size="{font:.1f}" font-family="system-ui, sans-serif" '
                f'font-weight="{600 if hot else 500}" fill="{text_fill}">{esc(line)}</text>'
            )
        # 节点 id 作为"技术标识"压在框下方，方便对照事件流 / 校正表
        if show_ids:
            parts.append(
                f'<text x="{cx:.1f}" y="{cy + h / 2 + 15:.1f}" text-anchor="middle" '
                f'font-size="{max(8.5, 10 * shrink):.1f}" font-family="monospace" '
                f'fill="{pal["text_faint"]}" opacity="0.85">{esc(node.id)}</text>'
            )
        if clickable:
            parts.append("</g>")

    parts.append("</svg>")
    return "".join(parts)


def svg_document(
    graph: Any,
    *,
    mode: str | None = None,
    highlight: str | None = None,
    show_ids: bool = True,
) -> str:
    """渲染成**一份能独立打开的 .svg 文件**（带 XML 声明、绝对宽高、自带底色）。

    为什么给的是 SVG 而不是 PNG：项目里没有可用的光栅化工具链，用 Pillow 自己
    描一遍等于把 ``graph_svg`` 重写一份 —— 两个渲染器迟早长得不一样，而用户
    只会看到其中一份。SVG 是矢量、体积小、Word / PPT / 浏览器 / Figma 都能
    直接插，放大不糊，正好是要投屏演示的用法。要 PNG 就在浏览器里开这个文件
    再另存/截图，那条路上中文字体用的是系统字体，不会出豆腐块。
    """
    body = graph_svg(graph, mode=mode, highlight=highlight, show_ids=show_ids, standalone=True)
    if not body:
        return ""
    return '<?xml version="1.0" encoding="UTF-8"?>\n' + body


def _download_key(graph: Any) -> str:
    """下载按钮的 key。

    必须能区分中文图名：``ascii_slug`` 会把"奇数判断"整串折成空、回落成
    ``graph``，同一页要是出现两张中文名的图（草稿 + 结果），固定 key 就撞了，
    Streamlit 会抛 DuplicateWidgetID 把整页刷白。crc32 定长、稳定、不吃随机种子。
    """
    summary = zlib.crc32(str(getattr(graph, "name", "") or "").encode("utf-8")) & 0xFFFF
    return f"s2w-dl-{ascii_slug(getattr(graph, 'name', '') or '')}-{summary:04x}"


def graph_canvas(
    graph: Any,
    *,
    highlight: str | None = None,
    show_legend: bool = True,
    download: bool = True,
    download_key: str | None = None,
) -> None:
    """图预览卡：SVG + 图例 + 「下载图片」。无图时给空状态而不是空白。"""
    if graph is None or not graph.nodes:
        empty_state("还没有图", "先在左侧上传图片 / 输入文字描述，或手动新建节点")
        return
    svg = graph_svg(graph, highlight=highlight)
    legend = ""
    if show_legend:
        # 图比容器宽的时候要说一声：横向溢出会被当成"渲染坏了 / 图没画完"，
        # 而实际上滑一下就能看到。这里只能用固定阈值猜容器宽（服务端量不到），
        # 所以取整页布局下的实际画布宽（约 1085）再留一点余量；宁可少提示，
        # 也不要对着一张完全装得下的图喊"左右拖动"。
        hint = ""
        if natural_width(graph) > 1120:
            hint = '<span class="scroll-hint">↔ 图较宽，可左右拖动查看</span>'
        legend = (
            '<div class="s2w-legend">'
            '<span class="solid"><i></i>原始连线</span>'
            '<span class="dashed"><i></i>推断连线（算法补齐，请人工确认）</span>'
            f"{hint}"
            "</div>"
        )
    _render(
        '<div class="s2w-canvas">'
        f'<div class="s2w-canvas-scroll">{svg}</div>'
        f"{legend}"
        "</div>"
    )

    if download:
        file_text = svg_document(graph, highlight=highlight)
        if file_text:
            st.download_button(
                "下载图片",
                data=file_text.encode("utf-8"),
                file_name=f"{ascii_slug(graph.name)}.svg",
                mime="image/svg+xml",
                key=download_key or _download_key(graph),
                help="矢量图，插进 Word / PPT 放大不糊；要 PNG 就在浏览器里打开再另存",
            )


# ---------------------------------------------------------------- 表格清洗


def clean_records(df: Any) -> list[dict[str, Any]]:
    """``st.data_editor`` 的 DataFrame → 干净的 ``list[dict]``。

    这是 Streamlit + 表格的头号坑：空单元格回来是 ``NaN`` / ``None`` / 空串，
    直接喂给 pydantic 会报一堆"Input should be a valid string"之类的天书。
    这里统一丢掉空值，并把 numpy 标量转成原生 Python 类型。
    """
    if df is None:
        return []
    records = df.to_dict("records") if hasattr(df, "to_dict") else list(df)
    out: list[dict[str, Any]] = []
    for row in records:
        item: dict[str, Any] = {}
        for key, value in row.items():
            if value is None:
                continue
            if isinstance(value, float) and math.isnan(value):
                continue
            if hasattr(value, "item") and not isinstance(value, (str, bytes)):
                try:
                    value = value.item()
                except (ValueError, AttributeError):
                    pass
            if isinstance(value, str):
                value = value.strip()
                if not value:
                    continue
            item[str(key)] = value
        out.append(item)
    return out


def parse_json_cell(raw: Any) -> tuple[dict[str, Any], str | None]:
    """解析 ``params`` 列（JSON 文本）。返回 (dict, 错误信息)。

    **不抛异常**：用户手打错的 JSON 只该在表格旁边提示一行红字，
    不该让整个页面崩掉、连带丢掉他没保存的编辑。
    """
    import json

    if raw is None:
        return {}, None
    if isinstance(raw, dict):
        return raw, None
    text = str(raw).strip()
    if not text:
        return {}, None
    try:
        parsed = json.loads(text)
    except ValueError as exc:
        return {}, f"params 不是合法 JSON：{exc}"
    if not isinstance(parsed, dict):
        return {}, "params 必须是 JSON 对象（形如 {\"assign\": \"x = 1\"}）"
    return parsed, None


_SLUG = re.compile(r"[^A-Za-z0-9_\-]+")


def safe_node_id(raw: str, *, fallback: str = "node") -> str:
    """把节点 id 收干净：IR 要求非空且不含空白字符。"""
    text = _SLUG.sub("_", (raw or "").strip())
    return text[:40] or fallback


def ascii_slug(name: str, *, fallback: str = "graph", limit: int = 40) -> str:
    """生成 ASCII 文件名。

    中文项目名进下载文件名，在 Windows + 某些浏览器组合下会变成乱码，
    所以下载一律走 ASCII，中文只留在 JSON 内部的 ``name`` 字段里。
    """
    cleaned = "".join(ch if (ch.isascii() and (ch.isalnum() or ch in "-_")) else "-" for ch in name or "")
    cleaned = cleaned.strip("-")
    return (cleaned or fallback)[:limit]
