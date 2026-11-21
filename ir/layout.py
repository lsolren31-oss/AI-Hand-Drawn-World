"""IR 布局：把图排成"能看"的层级布局。

**不读原图坐标。** 手绘/拍照识别出来的 ``position`` 是笔迹位置，直接画会重叠、
会歪、会挤成一团；用户要的是"一张规整的流程图"，不是"复刻我的草稿纸"。

所以识别完成后统一走这里重排：入口在左、逐层向右、同层上下分开、分支上下不交叉。
纯数据运算，不依赖 cv2 / numpy，界面与输入端共用同一套布局。
"""

from __future__ import annotations

from typing import Any

#: 层与层之间的水平间距（图单位 = px）。
X_GAP = 250.0
#: 同层节点之间的垂直间距。
Y_GAP = 118.0


def layered_layout(
    graph: Any, *, x_gap: float = X_GAP, y_gap: float = Y_GAP
) -> dict[str, tuple[float, float]]:
    """按拓扑层次排版，返回 ``{node_id: (x, y)}``（节点中心点）。

    规则（都是为了让图"看起来像人排的"）：

    1. 从 START（没有则取所有入度为 0 的节点）开始 BFS 分层，**回边不参与推进**；
    2. 同层顺序优先按"父节点在上一层的次序"，让子节点靠近父节点，减少交叉；
    3. 判断节点（菱形）的两条出边：``True`` 分支排在上，``False`` 排在下——
       读图习惯如此，反了会让人误读逻辑；
    4. 同层按 y 轴对称分布，避免整图偏上或偏下。
    """
    nodes = list(graph.nodes)
    if not nodes:
        return {}

    succ: dict[str, list[Any]] = {node.id: [] for node in nodes}
    pred_count: dict[str, int] = {node.id: 0 for node in nodes}
    for edge in graph.edges:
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
    order_in_level: dict[int, list[str]] = {}
    queue: list[tuple[str, int]] = [(start, 0) for start in starts]
    while queue:
        node_id, depth = queue.pop(0)
        if node_id in level:
            continue
        level[node_id] = depth
        order_in_level.setdefault(depth, []).append(node_id)
        # 分支排序：True 在前（上方），False 在后（下方），其余按原顺序
        children = succ.get(node_id, [])
        children = sorted(
            children,
            key=lambda edge: (0 if (edge.label or "") == "True" else 1, edge.to),
        )
        for edge in children:
            if edge.to in level:
                continue  # 已分层：不因回边/交叉边重排
            queue.append((edge.to, depth + 1))

    # 不可达节点（环外孤立点）放到最后一层，别丢
    orphan_level = max(level.values(), default=-1) + 1
    for node in nodes:
        if node.id not in level:
            level[node.id] = orphan_level
            order_in_level.setdefault(orphan_level, []).append(node.id)

    # 同层排序：先按"父节点的层级次序"，再按节点 id，保证结果确定
    parent_rank: dict[str, tuple[int, int]] = {}
    for node in nodes:
        parents = [edge.from_ for edge in graph.edges if edge.to == node.id and edge.from_ in level]
        if parents:
            best = min(parents, key=lambda pid: (level[pid], order_in_level[level[pid]].index(pid)))
            parent_rank[node.id] = (
                level[best],
                order_in_level[level[best]].index(best),
            )

    positions: dict[str, tuple[float, float]] = {}
    for depth, ids in order_in_level.items():
        ordered = sorted(ids, key=lambda nid: (parent_rank.get(nid, (99, 99)), nid))
        offset = -(len(ordered) - 1) * y_gap / 2.0
        for index, node_id in enumerate(ordered):
            positions[node_id] = (depth * x_gap, offset + index * y_gap)
    return positions


__all__ = ["layered_layout"]
