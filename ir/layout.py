"""IR 布局：把图排成"能看"的层级布局，并顺手把线怎么走算出来。

**不读原图坐标。** 手绘/拍照识别出来的 ``position`` 是笔迹位置，直接画会重叠、
会歪、会挤成一团；用户要的是"一张规整的流程图"，不是"复刻我的草稿纸"。

识别完成后统一走这里重排：入口在左、逐层向右、同层上下分开、分支上下不交叉。
纯数据运算，不依赖 cv2 / numpy，界面与输入端共用同一套布局。

## 两条让图"看着乱"的东西，各有一条对策

1. **同层顺序乱 → 线互相交叉**：按前驱 / 后继的**重心**（barycenter）来回迭代几轮，
   把"想去同一个方向的"节点排到一起。这是 Sugiyama 那套的标准做法。
2. **回边（循环）斜穿整个循环体 → 挡住中间的框**：走图**下方**的通道，
   从源的底边出、目标的底边进。人画流程图也是这么处理循环的。

前向边（层号 +1）永远只跨一层 —— BFS 分层保证了 ``层[to] ≤ 层[from] + 1``，
所以不需要"长边绕行"那套虚节点；真正会压住框的只有回边和同层边。

返回的 ``Layout.routes`` 里放的是一串**折线拐点**（已经算好，按"横—竖—横"交替），
渲染层照着连直线就行 —— 让渲染层去算绕行，最后一定算出一堆互相压着的线。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

#: 层与层之间的水平间距（图单位 = px）。
X_GAP = 250.0
#: 同层节点之间的垂直间距。
Y_GAP = 118.0
#: 重心迭代轮数。再多收益很小，图却会开始"抖"。
_SWEEPS = 6


@dataclass(frozen=True)
class Route:
    """一条边的走法。

    ``exit_side`` / ``entry_side``：从哪个边出去、从哪个边进来（``right`` / ``bottom``）。
    ``points``：中间的拐点，**不含**起点终点 —— 那两个点由渲染层按形状边缘算。
    没有 route 的边就是直连（相邻层之间的直斜线，不会压框）。
    """

    exit_side: str = "right"
    entry_side: str = "left"
    points: tuple[tuple[float, float], ...] = ()


@dataclass(frozen=True)
class Layout:
    """布局结果：真实节点的坐标 + 每条边的走法（按 ``graph.edges`` 下标）。"""

    positions: dict[str, tuple[float, float]]
    routes: dict[int, Route] = field(default_factory=dict)


def layered_routes(graph: Any, *, x_gap: float = X_GAP, y_gap: float = Y_GAP) -> Layout:
    """按拓扑层次排版，返回坐标与走线。

    规则（都是为了让图"看起来像人排的"）：

    1. 从 START（没有则取所有入度为 0 的节点）开始 BFS 分层，**回边不参与推进**；
    2. 同层顺序按前驱重心迭代，让子节点靠近父节点 —— 交叉就是这么消下去的；
    3. 判断节点（菱形）的两条出边：``True`` 分支排在上，``False`` 排在下——
       读图习惯如此，反了会让人误读逻辑；
    4. 同层按 y 轴对称分布，避免整图偏上或偏下。
    """
    nodes = list(graph.nodes)
    if not nodes:
        return Layout({})

    edges = list(graph.edges)
    level, order = _levels(nodes, edges)
    up, down = _adjacency(level, edges)
    _reduce_crossings(order, up, down)

    positions: dict[str, tuple[float, float]] = {}
    bottom: dict[int, float] = {}
    for depth, ids in order.items():
        offset = -(len(ids) - 1) * y_gap / 2.0
        for index, node_id in enumerate(ids):
            positions[node_id] = (depth * x_gap, offset + index * y_gap)
        bottom[depth] = offset + (len(ids) - 1) * y_gap
    return Layout(
        positions,
        _routes(level, edges, positions, bottom, max(order, default=0), x_gap, y_gap),
    )


def layered_layout(
    graph: Any, *, x_gap: float = X_GAP, y_gap: float = Y_GAP
) -> dict[str, tuple[float, float]]:
    """只要坐标的那条路（输入端 / 老调用方用）。走线见 :func:`layered_routes`。"""
    return layered_routes(graph, x_gap=x_gap, y_gap=y_gap).positions


# ---------------------------------------------------------------- 分层 / 排序


def _levels(nodes: list[Any], edges: list[Any]) -> tuple[dict[str, int], dict[int, list[str]]]:
    """BFS 分层 + 每层的初始顺序（True 在上、False 在下）。"""
    succ: dict[str, list[Any]] = {node.id: [] for node in nodes}
    pred_count: dict[str, int] = {node.id: 0 for node in nodes}
    for edge in edges:
        if edge.from_ in succ:
            succ[edge.from_].append(edge)
        if edge.to in pred_count:
            pred_count[edge.to] += 1

    starts = [node.id for node in nodes if node.kind.value == "START"] or [
        node_id for node_id, count in pred_count.items() if count == 0
    ]
    if not starts:
        starts = [nodes[0].id]

    level: dict[str, int] = {}
    order: dict[int, list[str]] = {}
    queue: list[tuple[str, int]] = [(start, 0) for start in starts]
    while queue:
        node_id, depth = queue.pop(0)
        if node_id in level:
            continue
        level[node_id] = depth
        order.setdefault(depth, []).append(node_id)
        # 分支排序：True 在前（上方），False 在后（下方），其余按原顺序
        children = sorted(
            succ.get(node_id, []),
            key=lambda edge: (0 if (edge.label or "") == "True" else 1, edge.to),
        )
        for edge in children:
            if edge.to in level:
                continue  # 已分层：不因回边 / 交叉边重排
            queue.append((edge.to, depth + 1))

    # 不可达节点（环外孤立点）放到最后一层，别丢
    orphan_level = max(level.values(), default=-1) + 1
    for node in nodes:
        if node.id not in level:
            level[node.id] = orphan_level
            order.setdefault(orphan_level, []).append(node.id)
    return level, order


def _adjacency(
    level: dict[str, int], edges: list[Any]
) -> tuple[dict[str, list[str]], dict[str, list[str]]]:
    """重心迭代用的邻接表（u 的前驱 / u 的后继）。

    只收**前向边**：回边若也参与排序，会把同一层的节点往反方向拽，越排越乱。
    """
    up: dict[str, list[str]] = {node_id: [] for node_id in level}
    down: dict[str, list[str]] = {node_id: [] for node_id in level}
    for edge in edges:
        start, end = level.get(edge.from_), level.get(edge.to)
        if start is None or end is None or end <= start:
            continue
        down[edge.from_].append(edge.to)
        up[edge.to].append(edge.from_)
    return up, down


def _reduce_crossings(
    order: dict[int, list[str]], up: dict[str, list[str]], down: dict[str, list[str]]
) -> None:
    """重心法（barycenter）消交叉：下行按前驱、上行按后继，来回几轮。

    相等的重心**保持原顺序**（Python 的 ``sort`` 是稳定的）—— 判断节点的
    True / False 上下关系靠的就是这一点，不能被排序顺手打乱。
    """
    ranks = {depth: {slot: i for i, slot in enumerate(ids)} for depth, ids in order.items()}
    depths = sorted(order)
    for _ in range(_SWEEPS):
        for depth in depths[1:]:  # 下行：看上一层
            _sort_level(order, ranks, depth, up, ranks.get(depth - 1, {}))
        for depth in reversed(depths[:-1]):  # 上行：看下一层
            _sort_level(order, ranks, depth, down, ranks.get(depth + 1, {}))


def _sort_level(
    order: dict[int, list[str]],
    ranks: dict[int, dict[str, int]],
    depth: int,
    neighbours: dict[str, list[str]],
    reference: dict[str, int],
) -> None:
    ids = order.get(depth, [])
    if not ids or not reference:
        return

    def key(item: tuple[int, str]) -> tuple[float, int]:
        index, node_id = item
        seen = [reference[n] for n in neighbours.get(node_id, []) if n in reference]
        return (sum(seen) / len(seen) if seen else float(index), index)

    order[depth] = [node_id for _, node_id in sorted(enumerate(ids), key=key)]
    ranks[depth] = {node_id: i for i, node_id in enumerate(order[depth])}


# ---------------------------------------------------------------- 走线


def _routes(
    level: dict[str, int],
    edges: list[Any],
    positions: dict[str, tuple[float, float]],
    bottom: dict[int, float],
    max_level: int,
    x_gap: float,
    y_gap: float,
) -> dict[int, Route]:
    """给每条"不能画直线"的边算拐点。只有一种情况可以直画：同层、同高。

    三类边，三种走法：

    1. **错层的正向边**（`if` 的 True 往上、False 往下）：走 Z 字——出右 → 在层间空隙
       里竖直走 → 进左。不这么走就是一条斜线，而斜线正是"交叉、挡住"的观感来源：
       一条斜线要同时穿过好几个横向通道，谁压谁全靠运气。
    2. **同层边**：绕进两层之间的缝里竖直走（那里一个框都没有）。
    3. **回边（循环）**：从右边出、绕到全图最右的专用竖直通道、再从底下回来。
       直接往正下方出会撞上"同一列、排在自己下面的兄弟节点"——一个框正好堵在出口上。

    拐点全部落在**层间空隙**（``(level + 0.5) * x_gap``）上，那里天然没有框。
    """
    routes: dict[int, Route] = {}
    channel = (max_level + 0.5) * x_gap  # 全图右边界之外的那条竖通道
    floor = max(bottom.values(), default=0.0) + y_gap * 0.62

    # 同一个出发层的多条错层边会共用同一条缝隙，按"同层同高"分组各让一点，
    # 免得两条线在缝里完全重合、看成一条。
    seen_in_gutter: dict[int, int] = {}
    # 回边同理：多条回边共用一条竖直通道会叠成一堵墙，看起来像个大框而不是线。
    seen_back_edge = 0

    for index, edge in enumerate(edges):
        start, end = level.get(edge.from_), level.get(edge.to)
        if start is None or end is None:
            continue
        if edge.from_ not in positions or edge.to not in positions:
            continue
        x1, y1 = positions[edge.from_]
        x2, y2 = positions[edge.to]

        if end == start:
            # 同层节点在这一版布局里 x 必然相同（一层一列），所以两点之间就是
            # 一条竖直直连——不需要绕缝，绕了反而画出一个多余的小方框。
            routes[index] = Route(exit_side="bottom", entry_side="top", points=())
        elif end < start:
            seen_back_edge += 1
            dip = floor + 10.0 * (index % 3)
            lane = channel + 12.0 * (seen_back_edge - 1)
            routes[index] = Route(
                exit_side="right",
                entry_side="bottom",
                points=((lane, y1), (lane, dip), (x2, dip)),
            )
        elif abs(y2 - y1) > 1.0:
            rank = seen_in_gutter.get(start, 0)
            seen_in_gutter[start] = rank + 1
            gutter = (start + 0.5) * x_gap + _gutter_offset(rank)
            routes[index] = Route(
                exit_side="right",
                entry_side="left",
                points=((gutter, y1), (gutter, y2)),
            )
    return routes


def _gutter_offset(rank: int) -> float:
    """同一条缝里第 ``rank`` 条错层边的横向让位：0, -16, +16, -32, +32 …

    缝宽是一个层间距（默认 250），让 16~32px 既分得开，也离两边的框足够远。
    """
    if rank == 0:
        return 0.0
    step = 16.0 * ((rank + 1) // 2)
    return step if rank % 2 == 1 else -step


__all__ = ["Layout", "Route", "layered_layout", "layered_routes"]
