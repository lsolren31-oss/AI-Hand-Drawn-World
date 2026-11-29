"""``FlowGraph`` → 路线图 spec：同一份 IR 的第二个视图（交付层用）。

校正页改的是 IR，这里把 IR 投影成 ``diagram.spec.Roadmap``，所以改完节点
路线图立刻跟着变 —— 执行 / 出代码 / 交付图永远同源。

投影规则（泳道式）：

- 列 = 分支泳道：主流程一列，每个条件 / 并行分叉的各分支各开一列（列名取边标签）；
- 行 = 泳道内的先后顺序（中间表示）；投影时再把连续几行并进一条**阶段色带**，
  带内节点串成装置链，判断 / 循环节点单独成带；
- ``INPUT`` 节点上移成表头卡（panels），``END`` / ``OUTPUT`` 下移成结论带（footer）；
- 每个节点画成一格：kind 中文名 + 图标 + 标签，参数与入边条件放 bullets / chips。
"""

from __future__ import annotations

import re
from collections import deque
from typing import Any

from diagram.spec import Branch, Cell, Column, Footer, Panel, Roadmap, Row, Step
from ir.flow_ir import Edge, FlowGraph, Node, NodeKind

_ACCENTS = ("blue", "green", "orange", "purple", "gray")

#: 泳道（列）上限：再多的并列分支挤进最后一列竖排，比横向拉成纸条好读
_MAX_LANES = 7

_BOOL_LABELS = frozenset({"true", "false"})

_KIND_CN: dict[NodeKind, str] = {
    NodeKind.PROCESS: "处理",
    NodeKind.CONDITION: "判断",
    NodeKind.FOR: "循环",
    NodeKind.WHILE: "循环",
    NodeKind.INPUT: "输入",
    NodeKind.OUTPUT: "输出",
    NodeKind.SUBFLOW: "子流程",
    NodeKind.PARALLEL: "并行",
    NodeKind.JOIN: "汇合",
    NodeKind.TOOL_CALL: "工具",
    NodeKind.HUMAN: "人工",
    NodeKind.WAIT: "等待",
    NodeKind.TRY: "异常",
}

_KIND_GLYPH: dict[NodeKind, str] = {
    NodeKind.PROCESS: "computer",
    NodeKind.CONDITION: "balance",
    NodeKind.FOR: "cycle",
    NodeKind.WHILE: "cycle",
    NodeKind.INPUT: "tip_box",
    NodeKind.OUTPUT: "graph_bar",
    NodeKind.SUBFLOW: "column",
    NodeKind.PARALLEL: "conveyor",
    NodeKind.JOIN: "cycle",
    NodeKind.TOOL_CALL: "robot",
    NodeKind.HUMAN: "light",
    NodeKind.WAIT: "timer",
    NodeKind.TRY: "filter",
}

#: 标签关键词 → 图标。手绘图 / 实验流程的节点标签里通常带着装置名，
#: 命中就用真装置图标，比一律画"电脑"信息量大得多。
_KEYWORD_GLYPH: tuple[tuple[tuple[str, ...], str], ...] = (
    (("离心",), "centrifuge"),
    (("涡旋", "混匀"), "vortex"),
    (("移液", "加样"), "pipette"),
    (("孵育", "培养"), "incubator"),
    (("摇床",), "shaker"),
    (("冻", "保存"), "freezer"),
    (("冰",), "ice_box"),
    (("pcr", "扩增"), "pcr"),
    (("测序",), "sequencer"),
    (("电泳",), "gel_tank"),
    (("胶",), "gel_bands"),
    (("转膜",), "membrane"),
    (("blot", "印迹"), "blot"),
    (("显微",), "microscope"),
    (("扫描",), "scan"),
    (("色谱",), "chromatogram"),
    (("光谱", "吸光"), "spectro"),
    (("ph",), "ph_meter"),
    (("温度", "℃"), "thermometer"),
    (("计时", "分钟", "等待"), "timer"),
    (("细胞",), "cell"),
    (("小鼠", "动物"), "mouse"),
    (("蛋白",), "protein"),
    (("dna", "rna", "核酸"), "dna"),
    (("孔板", "板",), "wellplate"),
    (("磁珠", "磁",), "magnet"),
    (("过滤", "富集"), "filter"),
    (("废液",), "waste"),
    (("烧瓶", "反应"), "flask"),
    (("瓶",), "bottle"),
    (("注射",), "syringe"),
    (("层析", "纯化"), "column"),
    (("统计", "计算", "分析"), "computer"),
    (("曲线", "趋势"), "graph_line"),
    (("柱状", "对比"), "graph_bar"),
    (("服务器", "接口", "api"), "server"),
    (("自动", "机器人"), "robot"),
    (("光照",), "light"),
    (("称量", "天平"), "balance"),
    (("管",), "tube"),
)


def glyph_for(node: Node) -> str:
    label = (node.label or "").lower()
    for keywords, glyph in _KEYWORD_GLYPH:
        if any(k in label for k in keywords):
            return glyph
    return _KIND_GLYPH.get(node.kind, "computer")


#: 手绘读图适配器给"读不出可执行语句"的节点塞的占位：
#: ``step7 = '吸附热力学分析'``。它是给解释器兜底用的，不是图上的内容 ——
#: 渲染进交付图就变成一行 ``assign=step7=...``，读者看不懂还以为是乱码。
_PLACEHOLDER_ASSIGN = re.compile(r"^step\d+\s*=\s*(?:'.*'|\".*\")$")


def _visible_params(node: Node) -> dict[str, Any]:
    """只把"人能读懂"的参数交给交付图；执行占位留在 IR 里，不投影。"""
    return {
        key: value
        for key, value in node.params.items()
        if not (
            key == "assign"
            and isinstance(value, str)
            and _PLACEHOLDER_ASSIGN.fullmatch(value.strip())
        )
    }


def _view_without_splits(graph: FlowGraph) -> tuple[list[Node], list[Any]]:
    """投影视图里抹掉推断分叉点：N 路扇出还原成一路排开的并列分支。

    IR 只允许二叉判断，adapter 把"一个框引出九条线"铺成一串 ``split_*`` 合成分叉点：
    执行需要那棵二叉树，读者不需要——读者要看的是一排并列通道，不是九节长的
    "分叉点"竖链（每节还各占一条色带时，图会变成两万像素高的纸条）。
    """
    split_ids = {n.id for n in graph.nodes
                 if n.id.startswith("split_") or (n.label or "").strip() == "分叉点"}
    if not split_ids:
        return list(graph.nodes), list(graph.edges)
    outs: dict[str, list[Any]] = {n.id: [] for n in graph.nodes}
    for e in graph.edges:
        outs.setdefault(e.from_, []).append(e)

    def resolve(target: str, label: str | None, seen: set[str]) -> list[tuple[str, str | None]]:
        if target not in split_ids:
            return [(target, label)]
        if target in seen:
            return []
        seen.add(target)
        leaves: list[tuple[str, str | None]] = []
        for e in outs.get(target, ()):
            leaves += resolve(e.to, e.label or label, seen)
        return leaves

    nodes = [n for n in graph.nodes if n.id not in split_ids]
    edges: list[Any] = []
    have: set[tuple[str, str]] = set()
    for e in graph.edges:
        if e.from_ in split_ids:
            continue
        for target, label in resolve(e.to, e.label, set()):
            if target == e.from_ or (e.from_, target) in have:
                continue
            have.add((e.from_, target))
            edges.append(Edge(from_=e.from_, to=target, label=label,
                              type="conditional" if label else e.type,
                              inferred=e.inferred))
    return nodes, edges


def _topo_order(nodes: list[Node], edges: list[Any]) -> list[Node]:
    indeg = {n.id: 0 for n in nodes}
    outs: dict[str, list[Any]] = {n.id: [] for n in nodes}
    for e in edges:
        if e.from_ in indeg and e.to in indeg:
            outs[e.from_].append(e)
            indeg[e.to] += 1
    queue = deque(n.id for n in nodes if indeg[n.id] == 0)
    order: list[str] = []
    while queue:
        cur = queue.popleft()
        order.append(cur)
        for e in outs[cur]:
            indeg[e.to] -= 1
            if indeg[e.to] == 0:
                queue.append(e.to)
    if len(order) != len(nodes):  # 有环：结构校验早该拦，兜底保序不死循环
        seen = set(order)
        order += [n.id for n in nodes if n.id not in seen]
    by_id = {n.id: n for n in nodes}
    return [by_id[i] for i in order]


def roadmap_from_graph(graph: FlowGraph) -> Roadmap:
    v_nodes, v_edges = _view_without_splits(graph)
    nodes = _topo_order(v_nodes, v_edges)
    outs: dict[str, list[Any]] = {n.id: [] for n in v_nodes}
    ins: dict[str, list[Any]] = {n.id: [] for n in v_nodes}
    for e in v_edges:
        if e.from_ in outs and e.to in ins:
            outs[e.from_].append(e)
            ins[e.to].append(e)

    inputs = [n for n in nodes if n.kind is NodeKind.INPUT]
    ends = [n for n in nodes if n.kind is NodeKind.END]
    outputs = [n for n in nodes if n.kind is NodeKind.OUTPUT]
    matrix = [n for n in nodes if n.kind not in (NodeKind.INPUT, NodeKind.OUTPUT,
                                                 NodeKind.END, NodeKind.START)]
    if not matrix:  # 只有输入输出的极简图：全铺进矩阵，否则一张空图没法看
        matrix = [n for n in nodes if n.kind is not NodeKind.START]
        inputs, outputs = [], []

    lane_of: dict[str, int] = {}
    lane_title: list[str] = ["主流程"]
    lane_start_row: list[int] = [0]
    row_of: dict[str, int] = {}
    occupied: set[tuple[int, int]] = set()
    loop_chips: dict[str, str] = {}
    matrix_ids = {n.id for n in matrix}
    term_ids = {n.id for n in nodes if n.kind in (NodeKind.OUTPUT, NodeKind.END)}
    by_id = {n.id: n for n in v_nodes}

    def new_lane(title: str, start_row: int) -> int:
        lane_title.append(title or f"分支 {len(lane_title)}")
        lane_start_row.append(start_row)
        return len(lane_title) - 1

    for n in matrix:
        if n.id not in lane_of:
            preds = [e.from_ for e in ins[n.id] if e.from_ in lane_of]
            if preds:
                lane_of[n.id] = lane_of[preds[0]]
            else:
                lane_of[n.id] = 0
        same_lane_preds = [row_of[p] for p in (e.from_ for e in ins[n.id])
                           if p in row_of and lane_of.get(p) == lane_of[n.id]]
        if same_lane_preds:
            row = max(same_lane_preds) + 1
        else:
            opened = [e.from_ for e in ins[n.id] if e.from_ in row_of]
            row = max([row_of[p] + 1 for p in opened], default=0)
            row = max(row, lane_start_row[lane_of[n.id]])
        while (row, lane_of[n.id]) in occupied:  # 同泳道撞行就下移，不丢节点
            row += 1
        occupied.add((row, lane_of[n.id]))
        row_of[n.id] = row
        # 回边（循环）不开列也不当主续：画成源节点上的 chips，避免死循环
        back = [e for e in outs[n.id] if e.to in row_of]
        if back:
            loop_chips[n.id] = f"回边 → {by_id[back[0].to].label or back[0].to}"
        fwd = [e for e in outs[n.id]
               if e.to not in row_of and (e.to in matrix_ids
                                          or (e.to in term_ids and n.kind in (NodeKind.WHILE, NodeKind.FOR)))]
        if n.kind in (NodeKind.WHILE, NodeKind.FOR):
            main_idx = next((i for i, e in enumerate(fwd) if e.to in term_ids), 0)
        else:
            main_idx = 0
        for i, e in enumerate(fwd):
            if i == main_idx or e.to in lane_of:
                continue
            if len(lane_title) >= _MAX_LANES:  # 并列分支太多：挤进最后一列竖排
                lane_of[e.to] = len(lane_title) - 1
                continue
            title = e.label or ""
            # 分叉链抹掉后边标签只剩 True/False，拿它当泳道名没有信息量；
            # 循环的 True/False 出口除外（那正是"循环体"的名字）。
            if not title or (title.lower() in _BOOL_LABELS
                             and n.kind not in (NodeKind.WHILE, NodeKind.FOR)):
                title = (by_id[e.to].label or "").strip()[:12]
            lane_of[e.to] = new_lane(title or f"分支 {i}", row_of[n.id] + 1)

    row_count = max(row_of.values(), default=-1) + 1
    at: dict[tuple[int, int], Node] = {}
    for n in matrix:
        at[(row_of[n.id], lane_of[n.id])] = n

    # 阶段分组：连续几行节点并进一条色带（带内串成小流程），判断 / 循环节点
    # 单独成带 —— 参考图里读者先看到"几个阶段"，再看到阶段里的通道与装置链。
    branch_kinds = (NodeKind.CONDITION, NodeKind.WHILE, NodeKind.FOR, NodeKind.PARALLEL)
    # 色带容量随图规模放大：小图一条带一个阶段，大图一条带装下整个并行层，
    # 否则四十行的图会切出十几条色带，又长又碎。
    cap = 3 if row_count <= 12 else 4 if row_count <= 24 else 6
    stage_rows: list[list[int]] = []
    cur: list[int] = []
    for r in range(row_count):
        n0 = at.get((r, 0))
        if n0 is not None and n0.kind in branch_kinds:
            if cur:
                stage_rows.append(cur)
            stage_rows.append([r])
            cur = []
            continue
        if len(cur) >= cap:
            stage_rows.append(cur)
            cur = []
        cur.append(r)
    if cur:
        stage_rows.append(cur)

    columns = [Column(title=t, accent=_ACCENTS[i % len(_ACCENTS)])
               for i, t in enumerate(lane_title)]
    rows: list[Row] = []
    for stage in stage_rows:
        cells: list[Cell | None] = []
        title = ""
        for lane in range(len(lane_title)):
            nodes = [at[(r, lane)] for r in stage if (r, lane) in at]
            if not nodes:
                cells.append(None)
                continue
            if lane == 0 and not title:
                title = nodes[0].label or nodes[0].id
            chips: list[str] = []
            for n in nodes:
                chips += [e.label for e in ins[n.id]
                          if e.label and not (e.label.lower() in _BOOL_LABELS
                                              and by_id[e.from_].kind
                                              not in (NodeKind.WHILE, NodeKind.FOR))]
                if n.id in loop_chips:
                    chips.append(loop_chips[n.id])
            branch = None
            for n in nodes:
                if n.kind is not NodeKind.CONDITION:
                    continue
                terms = [by_id[e.to] for e in outs[n.id] if e.to in term_ids]
                if len(terms) >= 2:  # 两岔都直接收尾：画格内分叉，不开空泳道
                    branch = Branch(question=n.label or "?",
                                    yes=terms[0].label or terms[0].id,
                                    no=terms[1].label or terms[1].id)
                    break
            cells.append(Cell(
                header="" if lane == 0 else lane_title[lane],
                steps=[Step(icon=glyph_for(n), label=n.label or n.id) for n in nodes],
                bullets=[f"{k}={v}" for n in nodes
                         for k, v in list(_visible_params(n).items())[:1]][:3],
                chips=chips[:3],
                branch=branch,
            ))
        if all(c is None or c.is_empty for c in cells):
            continue
        rows.append(Row(number=len(rows) + 1, title=title or f"第 {len(rows) + 1} 阶段",
                        cells=cells))

    panels = [
        Panel(title=n.label or "输入", accent=_ACCENTS[i % len(_ACCENTS)],
              kind="list", icon=glyph_for(n),
              bullets=[f"{k}={v}" for k, v in list(_visible_params(n).items())[:4]]
                      or ["上游输入"])
        for i, n in enumerate(inputs)
    ]
    conds = [n.label for n in matrix if n.kind is NodeKind.CONDITION and n.label]
    footer = Footer(
        left_title="分支条件" if conds else "",
        left_bullets=conds[:4],
        center=ends[0].label if ends else "",
        right_title="输出" if outputs else "",
        right_bullets=[n.label for n in outputs][:4],
    )
    return Roadmap(
        title=graph.name or "技术路线",
        subtitle=f"{graph.domain} · {len(graph.nodes)} 节点 / {len(graph.edges)} 连线",
        columns=columns,
        rows=rows,
        panels=panels,
        footer=footer if not footer.is_empty else None,
        style=_band_look(graph.name),
    )


def _band_look(name: str) -> str:
    """投影图钉死 band 版式（通栏阶段色带 + 带内横排 + 带间粗箭头）。

    这是最接近"论文技术路线图模板"的一种版式：读者先看到几个阶段色带，
    再看到带内的通道与装置链；matrix 一行一节点太像表格，swimlane 没有箭头。
    六套 band 外观里按图名指纹挑一套，同一张图永远同一套配色。
    """
    import zlib

    from diagram.theme import LOOKS

    looks = [look for look in LOOKS if look.layout == "band"]
    return looks[zlib.crc32((name or "").encode("utf-8")) % len(looks)].name
