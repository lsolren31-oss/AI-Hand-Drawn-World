"""手绘 → IR 整合（B12）。

对外契约（冻结）::

    to_graph(image_bytes: bytes, domain: Domain) -> FlowGraph

流水线：预处理（B8）→ 形状检测（B9）→ 节点文字 OCR（B10）→ 边检测（B11）
→ 结构补齐 → diagnose_payload 自检 → parse_graph。
手绘结果允许不完美：``provenance.source="sketch"``、``needs_review=True``，
由 C 的人工校正页兜底。
"""

from __future__ import annotations

import copy
import logging
import re
from itertools import combinations
from typing import Any

from config import get_settings
from inputs.edge_detector import _LABEL_MAP, detect_edges
from inputs.image_processor import ImageProcessError, _cv2, preprocess
from inputs.shape_detector import (
    DetectedShape,
    detect_filled_shapes,
    detect_shapes,
    reading_order,
)
from inputs.text_blocks import merge_with_shapes, to_shapes
from inputs.text_recognizer import OCRError, TextRecognizer
from ir import Domain, FlowGraph, Provenance, diagnose_payload, parse_graph

logger = logging.getLogger("inputs.sketch_adapter")

#: 几何通道认出的节点少于这个数时，才启用 OCR 文字块补位通道。
#: 典型手绘流程图 ≥6 个节点；少于 6 个说明框线识别已经不可靠，
#: 而 OCR 大概率还能认出字（实测样本：几何 1 个 vs 文字 9 个）。
_MIN_GEOMETRY_NODES = 6

#: 填充块通道认出这么多节点时直接采信（典型电子图，不必再跑内孔通道）。
#: 低于这个数就"两条通道比一比"——涂黑的手绘框只被它认出 3 个，
#: 而内孔通道能认全，见 `_detect_nodes` 的说明。
_FILL_TRUST_NODES = 5

_IDENT_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
_ASSIGN_RE = re.compile(r"^\s*[A-Za-z_一-鿿][\w一-鿿]*\s*=[^=]")


class SketchAdapterError(Exception):
    """手绘 → IR 失败；message 携带诊断错误列表。"""

    def __init__(self, message: str, errors: list[str] | None = None) -> None:
        """记录失败原因与诊断错误列表。"""
        self.errors = errors or []
        detail = "\n".join(self.errors)
        super().__init__(f"{message}\n{detail}" if detail else message)


def _ocr_texts(
    shapes: list[DetectedShape], image: Any, recognizer: TextRecognizer | None
) -> list[str]:
    texts: list[str] = []
    for shape in shapes:
        text = ""
        if recognizer is not None:
            try:
                text = recognizer.recognize_region(image, shape.bbox)
            except OCRError as exc:
                logger.warning("OCR 不可用，节点文字降级为空：%s", exc)
                recognizer = None
        texts.append(text.strip())
    return texts


#: 手写判断里的单个 `=` 是"等于"，不是赋值：`S=0?` 要变成 `S == 0`。
#: 负向断言保证不动 `>=` `<=` `!=` `==`。
_SINGLE_EQUAL = re.compile(r"(?<![<>=!])=(?!=)")

#: 表达式里允许出现、但**不该被声明成变量**的名字（内置函数与字面量）。
#: 漏掉一个就会被声明成 int，反而让生成的代码跑不通。
_EXPR_BUILTINS = frozenset(
    "True False None and or not if else in is abs len min max sum int float str bool "
    "round sorted list dict set tuple range any all print".split()
)


def _clean_expr(text: str) -> str:
    """把节点文字清理成候选表达式：去问号，并把手写的单个 `=` 归一成 `==`。

    `S=0?` 这种写法在纸上人人看得懂，但 IR 里 `S=0` 是赋值、不是判断——
    不归一化就会一路走到 E005，用户看到的是"识别失败"，其实只差一个等号。
    """
    expr = text.replace("？", "").replace("?", "").replace("＝", "=").strip()
    return _SINGLE_EQUAL.sub("==", expr)


def _declare_expr_vars(expr: str, variables: dict[str, Any]) -> None:
    """把表达式里出现的标识符补进变量表。

    E005 会把"用了没声明的变量"判成错误，而手绘图上根本没有地方声明变量
    （`S=0?` 里的 S 是从外部进来的）。识别阶段拿不到类型，统一按 int=0 占位，
    用户在校正页能看到并改。不这么做，一张读得完全正确的图也过不了校验。
    """
    for name in _IDENT_RE.findall(expr):
        if name not in _EXPR_BUILTINS and name not in variables:
            variables[name] = {"type": "int", "default": 0}


def _placeholder_assign(text: str, index: int, variables: dict[str, Any]) -> dict[str, Any]:
    """读不出可执行语句时，把这一步的原文存进一个常量变量。

    两个都不能用的写法：``{"code": "pass"}`` 会被 A8 判 E005（`code` 参数同样要过
    ``validate_assignment``）；``step2 = 0`` 能跑但回放页一排 0 看不出这一步原本要做什么。
    保留原文至少让用户读到"这里画的是『得到一个方案』"（见 docs/已知边界.md §三）。
    """
    placeholder = f"step{index}"
    body = (text or "").strip() or "（未识别的流程）"
    variables.setdefault(placeholder, {"type": "str", "default": ""})
    return {"assign": f"{placeholder} = {body!r}"}


def _build_node(
    shape: DetectedShape,
    text: str,
    index: int,
    role: str,
    variables: dict[str, Any],
    forced_kind: str | None = None,
) -> dict[str, Any]:
    """按形状类别 + 文字语义构造节点 payload。role: first/last/middle。

    ``forced_kind``：调用方（VLM 通道）已经**照文字**判定这是起点/终点时传进来，
    优先于 ``role``。原来的实现只认 ``role``，于是"中间位置写着结束"的圆角矩形
    一律落回 PROCESS，结构补齐再给它接一条出边——实测长出 `结束 → 结束`
    这种边，把一张读得完全正确的图变成 E003（END 有多条出边）。
    """
    nid = f"n{index}"
    label = text or f"节点{index}"
    params: dict[str, Any] = {}
    kind = "PROCESS"

    if forced_kind in ("START", "END"):
        kind = forced_kind
        label = text or ("开始" if kind == "START" else "结束")
    elif shape.kind == "rounded_rect":
        if role == "first":
            kind, label = "START", text or "开始"
        elif role == "last":
            kind, label = "END", text or "结束"
    elif shape.kind == "diamond":
        kind = "CONDITION"
        expr = _clean_expr(text)
        if not expr or not re.search(r"[<>=!%+\-*/]", expr):
            expr = "flag == True"
            variables.setdefault("flag", {"type": "bool", "default": True})
        else:
            _declare_expr_vars(expr, variables)
        params = {"expr": expr}
    elif shape.kind == "parallelogram":
        if "输入" in text or "input" in text.lower():
            kind = "INPUT"
            match = _IDENT_RE.search(text.replace("输入", " "))
            var = match.group(0) if match else f"var_{index}"
            params = {"var": var}
            variables.setdefault(var, {"type": "int", "default": 0})
        else:
            kind = "OUTPUT"
            expr = _clean_expr(re.sub(r"输出|打印|print", "", text, flags=re.IGNORECASE))
            if not expr:
                # 读不出输出对象：宁可打印占位文本，也不要引用未声明变量
                # （否则 A8 报 E005，生成的代码会直接 NameError）
                expr = repr("（未能识别的输出）")
            elif _IDENT_RE.fullmatch(expr) and expr not in variables:
                expr = repr(expr)  # 只写了变量名、但图里没声明过：当普通文本输出
            elif not _IDENT_RE.fullmatch(expr) and not re.search(r"[+\-*/%()\[\]'\"]", expr):
                expr = repr(expr)
            params = {"expr": expr}
    elif shape.kind == "arrow":
        kind = "PROCESS"  # 箭头理论上不作为节点；兜底
    else:  # rectangle / 未知
        kind = "PROCESS"
        if _ASSIGN_RE.match(text):
            params = {"assign": text.strip()}
            target = text.split("=", 1)[0].strip()
            if _IDENT_RE.fullmatch(target):
                variables.setdefault(target, {"type": "int", "default": 0})
        else:
            # 读不出赋值语句：退成"把原文存进一个变量"的常量步骤。
            params = _placeholder_assign(text, index, variables)

    # 兜底：任何 PROCESS 节点都必须带 assign|expr|code，否则结构校验 S008 直接报错。
    # 圆角矩形的「中间」角色会落到这里（它既不是 START/END，也没有专属参数）。
    if kind == "PROCESS" and not params:
        params = _placeholder_assign(text, index, variables)

    return {
        "id": nid,
        "kind": kind,
        "label": label,
        "params": params,
        "position": {"x": float(shape.center[0]), "y": float(shape.center[1])},
    }


def _repair_structure(payload: dict[str, Any]) -> int:
    """结构补齐：保证 START/END、无悬空节点、分支恰好两条 True/False 出边。

    Returns:
        补出来的边数（调用方据此判断"拓扑到底是读出来的还是编出来的"）。
    """
    nodes: list[dict] = payload["nodes"]
    edges: list[dict] = payload["edges"]
    added_count = 0
    ids = [n["id"] for n in nodes]
    kinds = {n["id"]: n["kind"] for n in nodes}

    if "START" not in kinds.values():
        nodes.insert(0, {"id": "start_auto", "kind": "START", "label": "开始",
                         "params": {}, "position": {"x": 0.0, "y": -60.0}})
        ids.insert(0, "start_auto")
        kinds["start_auto"] = "START"
    if "END" not in kinds.values():
        # 坐标要落在真实范围里：这里曾经写死 y=1e6 当"排到最后"的哨兵，
        # 结果这个假坐标一路流进 IR，界面的画布被拉成 112 万像素高——
        # 整张图缩成一条缝，看起来像"识别彻底失败"。
        ys = sorted(n["position"]["y"] for n in nodes if n.get("position"))
        xs = sorted(n["position"]["x"] for n in nodes if n.get("position"))
        bottom = (ys[-1] + 120.0) if ys else 0.0
        nodes.append({"id": "end_auto", "kind": "END", "label": "结束",
                      "params": {}, "position": {"x": xs[len(xs) // 2] if xs else 0.0,
                                                 "y": bottom}})
        ids.append("end_auto")
        kinds["end_auto"] = "END"

    start_id = next(nid for nid in ids if kinds[nid] == "START")
    end_id = next(nid for nid in ids if kinds[nid] == "END")
    # 起止节点一律不参与拓扑补齐。原来只排除"第一个" START/END，于是多分支各自结束时，
    # 第 2、3 个 END 会被当成普通悬空节点接出去——实测长出 `结束 → 结束` 这种边，
    # 把一张读得完全正确的图变成 E003（END 有多条出边）。
    terminals = {nid for nid in ids if kinds[nid] in ("START", "END")}
    order = [nid for nid in ids if nid not in terminals]

    def outs(nid: str) -> list[dict]:
        """取节点出边。"""
        return [e for e in edges if e["from"] == nid]

    def ins(nid: str) -> list[dict]:
        """取节点入边。"""
        return [e for e in edges if e["to"] == nid]

    def add(frm: str, to: str, **kw: Any) -> None:
        """追加一条去重、无自环的边（补齐而来，标记 inferred）。"""
        nonlocal added_count
        if frm == to:
            return
        if any(e["from"] == frm and e["to"] == to for e in edges):
            return
        edges.append({"from": frm, "to": to, "inferred": True, **kw})
        added_count += 1

    # 非分支节点不得有 conditional 出边
    for edge in edges:
        if edge.get("type") == "conditional" and kinds.get(edge["from"]) != "CONDITION":
            edge.pop("type", None)
            edge.pop("label", None)

    # 入口先接好：阅读顺序的第一个节点由 START 引进来，它就不算孤岛了。
    # 否则配对阶段会把它当成"可被别人领走的孤岛"，实测把 n1 连到了 n0 上——
    # 一条反向边直接让整张图成环。
    if not outs(start_id):
        add(start_id, order[0] if order else end_id)

    # ① 孤岛 ↔ 缺出口：先让"需要一根线"的两头互相满足。
    #    CONDITION 缺第二条出边、普通节点一条出边都没有——都是需求方；没入边的节点是供给方。
    #    这比"孤岛接阅读顺序的前一个"准得多，实测踩过：`个人界面` 是孤岛，它前面恰好是
    #    另一个分支的末梢 `登录界面`，照老规则就连出一条根本不存在的 "登录界面 → 个人界面"，
    #    而它真正的上游是一个缺 False 出口的判断。按"就近配对"就能接对。
    orphans = [nid for nid in order if not ins(nid)]

    def _demand(nid: str) -> int:
        """这个节点还缺几条出边。"""
        return max(0, (2 if kinds[nid] == "CONDITION" else 1) - len(outs(nid)))

    # 判断节点先拿：它缺的是"另一条分支"，孤岛几乎总是它漏读的那一支；
    # 普通节点可能只是分支末梢，本来就该收尾到 END。实测顺序反了会把
    # `创意编辑`（末梢）连到 `个人界面`（另一个判断的下游），又造一条跨支线的假边。
    for nid in [nid for nid in order if kinds[nid] == "CONDITION"] + [
        nid for nid in order if kinds[nid] != "CONDITION"
    ]:
        for _ in range(_demand(nid)):
            if not orphans:
                break
            here = order.index(nid)
            candidates = [o for o in orphans if o != nid]
            if not candidates:
                break
            target = min(candidates, key=lambda o: (abs(order.index(o) - here), order.index(o)))
            orphans.remove(target)
            add(nid, target)

    # ② 剩下的孤岛：接阅读顺序的前一个；前一个已有出口就接 START——
    #    否则等于给前一个节点凭空加一条出边，又造一个分支。
    for pos, nid in enumerate(order):
        if ins(nid):
            continue
        prev = order[pos - 1] if pos > 0 else start_id
        if prev != start_id and outs(prev):
            prev = start_id
        add(prev, nid)

    # ③ 剩下的悬空节点：接下一个，下一个已被别人占了就先收尾到 END。
    #    下家有上游说明它属于另一条支线，接过去就是凭空造一条跨支线的连线。
    for pos, nid in enumerate(order):
        if outs(nid):
            continue
        nxt = order[pos + 1] if pos + 1 < len(order) else end_id
        # 实测：三段并列流程的末端被这样硬串成了一条链，语义全错。
        # 判不准时宁可错在收尾，也不要篡改主干走向。
        if nxt != end_id and ins(nxt):
            nxt = end_id
        add(nid, nxt)

    # 分支节点：恰好两条 True/False conditional 出边
    for nid in ids:
        if kinds[nid] != "CONDITION":
            continue
        branch_outs = outs(nid)
        if len(branch_outs) > 2:
            for extra in branch_outs[2:]:
                edges.remove(extra)
            branch_outs = branch_outs[:2]
        pos = order.index(nid) if nid in order else -1
        fallback = order[pos + 1] if 0 <= pos < len(order) - 1 else end_id
        while len(branch_outs) < 2:
            target = fallback if len(branch_outs) == 0 else end_id
            if target == nid or any(e["to"] == target for e in branch_outs):
                target = end_id
            edge = {"from": nid, "to": target, "inferred": True}
            edges.append(edge)
            added_count += 1
            branch_outs.append(edge)
        for edge, label in zip(branch_outs, ("True", "False"), strict=True):
            edge["label"] = label
            edge["type"] = "conditional"

    # 清理指向不存在节点 / 自环的边
    id_set = set(ids)
    payload["edges"] = [
        e for e in edges if e["from"] in id_set and e["to"] in id_set and e["from"] != e["to"]
    ]
    return added_count


def _all_reachable(payload: dict[str, Any], start_id: str) -> bool:
    """从 START 出发，是否每个节点都走得到（用来判断"删掉这条边会不会丢东西"）。"""
    adjacency: dict[str, list[str]] = {}
    for edge in payload["edges"]:
        adjacency.setdefault(edge["from"], []).append(edge["to"])
    seen = {start_id}
    stack = [start_id]
    while stack:
        for nxt in adjacency.get(stack.pop(), ()):
            if nxt not in seen:
                seen.add(nxt)
                stack.append(nxt)
    return all(node["id"] in seen for node in payload["nodes"])


def _converge_fanout(payload: dict[str, Any]) -> tuple[int, int]:
    """把非分支节点的"多出口"改成二叉判断链，返回 (新增节点数, 新增边数)。

    流程图 IR 只让 ``CONDITION`` 有两条出边，而真实手绘里很常见的画法是**一个框
    引出三条线**（产品首页并列三个入口）。VLM 会把这种画法如实读成 3 条出边，
    于是一张读得完全正确的图最后卡在 E003 上——这是"理解对了但表达不了"。

    处理分两步，优先做**不撒谎**的那一步：

    1. **能无损删的先删**：某条多余出边删掉之后所有节点仍从 START 可达，说明它
       是被多读出来的冗余边，直接删；
    2. 剩下的删了就丢内容（删了目标分支整段变成不可达），此时在原节点后面插一个
       合成分叉点，把 k 路分叉铺成 k-1 个二叉判断的链：

       ::

           原： A --→ b1, A --→ b2, A --→ b3
           后： A → S1 -True→ b1
                     -False→ S2 -True→ b2
                                -False→ b3

    合成分叉点标 ``label="分叉点"``、``expr="flag == True"``（与"菱形里没写字"
    走的是同一套占位约定），并且**只标记为推断**：日志逐条打、置信度按个数降档、
    整张图本来就走 needs_review 的人工校正页——用户能看见、能删掉。
    """
    nodes: list[dict[str, Any]] = payload["nodes"]
    edges: list[dict[str, Any]] = payload["edges"]
    kinds = {node["id"]: node["kind"] for node in nodes}
    start_id = next((n["id"] for n in nodes if n["kind"] == "START"), None)
    if start_id is None:
        return 0, 0

    added_nodes = added_edges = 0
    for nid in [node["id"] for node in nodes]:
        if kinds[nid] in ("CONDITION", "FOR", "WHILE", "END"):
            continue
        outs = [e for e in edges if e["from"] == nid]
        if len(outs) <= 1:
            continue

        # ① 无损删：删完还都走得到，就是多读的边
        kept = list(outs)
        for edge in reversed(outs[1:]):
            edges.remove(edge)
            if _all_reachable(payload, start_id):
                kept.remove(edge)
                logger.warning("多余出边已删除（删后仍全部可达，判为多读）：%s -> %s",
                               nid, edge["to"])
            else:
                edges.append(edge)  # 删了就丢内容，放回去走 ②
        if len(kept) <= 1:
            continue

        # ② 铺二叉判断链：原节点只留一条出边通到第一个合成分叉点
        for edge in kept:
            edges.remove(edge)
        splits = [f"split_{nid}_{i}" for i in range(len(kept) - 1)]
        for split_id in splits:
            nodes.append({
                "id": split_id,
                "kind": "CONDITION",
                "label": "分叉点",
                "params": {"expr": "flag == True"},
                "position": {"x": 0.0, "y": 0.0},
            })
            payload.setdefault("variables", {}).setdefault(
                "flag", {"type": "bool", "default": True}
            )
            added_nodes += 1
        logger.warning(
            "节点 %s 有 %d 条出边，流程图只支持二叉判断：已插入 %d 个推断分叉点"
            "（%s；原图此处是多路分支，请人工确认）",
            nid, len(kept), len(splits), "、".join(splits),
        )
        edges.append({"from": nid, "to": splits[0], "inferred": True})
        added_edges += 1
        for index, split_id in enumerate(splits):
            edges.append({"from": split_id, "to": kept[index]["to"],
                          "type": "conditional", "label": "True", "inferred": True})
            tail = splits[index + 1] if index + 1 < len(splits) else kept[-1]["to"]
            edges.append({"from": split_id, "to": tail,
                          "type": "conditional", "label": "False", "inferred": True})
            added_edges += 2

    return added_nodes, added_edges


def _topology_violations(payload: dict[str, Any]) -> int:
    """数一数（已补齐结构的）payload 有多"不像"一张流程图：分值越小越自洽。

    只看结构约束（每个节点该有几条出边、START 不许有入边、不许成环），
    不看像素——所以它和识别器是独立的两票。
    """
    nodes: list[dict] = payload["nodes"]
    edges: list[dict] = payload["edges"]
    kinds = {n["id"]: n["kind"] for n in nodes}
    score = 0
    for node_id, kind in kinds.items():
        outs = sum(1 for e in edges if e["from"] == node_id)
        if kind == "CONDITION":
            score += abs(outs - 2)
        elif kind == "END":
            score += outs
        else:
            score += max(0, outs - 1)
        if kind == "START":
            score += sum(1 for e in edges if e["to"] == node_id)
    adjacency = {nid: [e["to"] for e in edges if e["from"] == nid] for nid in kinds}
    color: dict[str, int] = {}

    def visit(node_id: str) -> None:
        """DFS 染色，遇到回边就重罚（环是最硬的结构错误）。"""
        nonlocal score
        color[node_id] = 1
        for nxt in adjacency[node_id]:
            if color.get(nxt, 0) == 1:
                score += 5
            elif not color.get(nxt):
                visit(nxt)
        color[node_id] = 2

    for node_id in kinds:
        if not color.get(node_id):
            visit(node_id)
    return score


def _score_orientation(payload: dict[str, Any], flips: tuple[int, ...]) -> int:
    """把 flips 指定的边翻个方向、补齐结构，再看还剩几处违规。"""
    trial: dict[str, Any] = copy.deepcopy(payload)
    for index in flips:
        edge = trial["edges"][index]
        edge["from"], edge["to"] = edge["to"], edge["from"]
    _repair_structure(trial)
    return _topology_violations(trial)


def _repair_orientation(payload: dict[str, Any]) -> None:
    """纠正连线箭头方向：墨迹密度判方向会偶发反向，用拓扑自洽性兜底。

    做法是「枚举翻转组合 → 补齐结构 → 数违规」，取违规最少的那个组合：
    单个贪心翻转会遇到「必须同时翻两条才自洽」的僵局，也会为了消掉末端违规
    而把正确的边翻反，所以这里直接枚举（最多同时翻两条，再多就意味着识别本身
    不可信，不硬凑）。整幅图本来就自洽时一条都不动；怎么翻都不合法就原样返回，
    交给后续校验明确报错——宁可报错，也不要一张错的图。
    """
    edges: list[dict] = payload["edges"]
    if len(edges) < 2:
        return
    best_flips: tuple[int, ...] = ()
    best_score = _score_orientation(payload, ())
    if best_score == 0:
        return
    # 小图允许同时翻两条（存在「必须成对翻才自洽」的僵局）；大图只用单条翻，
    # 避免组合爆炸——但候选范围始终是全部边，不做截断。
    sizes = (1, 2) if len(edges) <= 12 else (1,)
    for size in sizes:
        for flips in combinations(range(len(edges)), size):
            if any(edges[i]["from"] == edges[i]["to"] for i in flips):
                continue
            score = _score_orientation(payload, flips)
            if score < best_score:
                best_flips, best_score = flips, score
        if best_score == 0:
            break
    if not best_flips:
        return
    for index in best_flips:
        flipped = edges[index]
        flipped["from"], flipped["to"] = flipped["to"], flipped["from"]
        logger.warning("连线方向已按拓扑自洽性纠正：%s → %s", flipped["from"], flipped["to"])


def _detect_nodes(
    processed: Any, recognizer: TextRecognizer | None = None
) -> tuple[Any, list[DetectedShape], bool]:
    """选一条能认出最多节点的识别通道，返回 (binary, shapes, 是否用了 OCR 补位)。

    两条几何通道对应两类输入，各有所长：
    - **填充块通道**（`detect_filled_shapes`）：画图工具/白板导出的电子图 —— 节点有
      彩色填充、连线是细线，按填充块分割比按墨迹阈值稳得多（实测 8 节点全中）；
    - **内孔通道**（`detect_shapes`）：手绘与扫描件 —— 白纸黑线，靠闭合内孔定位。

    两条通道都可能"认出一些、漏掉一些"，所以这里**不比绝对门槛，比相对数量**：
    填充块通道先跑，能认出 ≥ ``_FILL_TRUST_NODES`` 个才直接采信（这是典型电子图，
    再跑一遍内孔通道纯属浪费）；落在"说不清"的区间（3~4 个）时，内孔通道也跑一遍，
    谁认得多用谁。

    改这个判定的原因是踩过的坑：原来只要填充块 ≥ 3 个就接管，而**涂黑的手绘框**
    （实心图形）恰好只被填充块通道认出 3 个、被内孔通道认出 5 个——于是走错通道，
    少认的 2 个框没被挖除，残留的填充体把连线挤成碎片，最后"3 个节点、0 条连线"
    整体失败。26 例畸变矩阵里的"实心"一例就是这么回归的。
    """
    filled = detect_filled_shapes(processed.corrected)
    if filled is not None:
        filled_shapes, fill_mask = filled
        filled_nodes = sum(1 for shape in filled_shapes if shape.kind != "arrow")
        if filled_nodes >= _FILL_TRUST_NODES:
            logger.info("识别通道：填充块（节点 %d 个）", filled_nodes)
            return _augment_with_text(fill_mask, filled_shapes, processed, recognizer)

        binary, shapes = _select_binary(processed)
        inner_nodes = sum(1 for shape in shapes if shape.kind != "arrow")
        if filled_nodes > inner_nodes:
            logger.info(
                "识别通道：填充块（%d 个 > 内孔 %d 个）", filled_nodes, inner_nodes
            )
            return _augment_with_text(fill_mask, filled_shapes, processed, recognizer)
        logger.info(
            "识别通道：内孔（%d 个 ≥ 填充块 %d 个）", inner_nodes, filled_nodes
        )
        return _augment_with_text(binary, shapes, processed, recognizer)

    binary, shapes = _select_binary(processed)
    return _augment_with_text(binary, shapes, processed, recognizer)


def _augment_with_text(
    binary: Any,
    shapes: list[DetectedShape],
    processed: Any,
    recognizer: TextRecognizer | None,
) -> tuple[Any, list[DetectedShape], bool]:
    """几何通道节点太少时，用 OCR 文字块补节点。

    只在"框线认不出、字还认得出"时生效。补出来的节点**没有轮廓证据**，
    置信度压到 0.3，并且与已有形状按重叠度去重（有真实轮廓的优先）。
    标注 `used_text=True` 让调用方对拓扑更保守——补出来的节点如果连不出
    足够的边，说明整张图的线也没认出来，此时必须报错而不是补成一张假图。
    """
    geometry_nodes = sum(1 for shape in shapes if shape.kind != "arrow")
    if recognizer is None or geometry_nodes >= _MIN_GEOMETRY_NODES:
        return binary, shapes, False
    if get_settings().vlm_ready:
        # 配了 VLM 就不在这里跑 OCR：CV 拓扑救不回来时反正要换 VLM 通道，
        # OCR 补的节点会连 CV 结果一起被丢掉——而纯 CPU paddle 跑整图 OCR
        # 的那几分钟是实打实计在「读图」步骤头上的。VLM 不可用才回退到补节点。
        return binary, shapes, False
    try:
        regions = recognizer.recognize_regions(processed.corrected)
    except OCRError as exc:
        logger.warning("OCR 文字块通道不可用，节点数保持 %d：%s", geometry_nodes, exc)
        return binary, shapes, False

    text_shapes, _labels = to_shapes(regions, processed.corrected.shape)
    merged, added = merge_with_shapes(shapes, text_shapes)
    if not added:
        return binary, shapes, False
    logger.warning(
        "几何通道只认出 %d 个节点，OCR 文字块补入 %d 个（无轮廓证据，置信度 0.3）",
        geometry_nodes,
        added,
    )
    return binary, reading_order(merged), True


#: 文字连通块的判据：超过这个尺寸的墨迹块是框线 / 连线，不是字。
_TEXT_MAX_AREA = 900
_TEXT_MAX_SIDE = 52
#: 一个"文字区域"至少要这么多墨迹像素，否则是噪点聚出来的假区域。
#: 强噪声（σ=25）会把笔画打碎成几十个小点，聚完能凑出 30 个"文字区域"——
#: 不按墨迹量筛掉，拿区域数当"框有没有漏认"的证据就会全线误判。
_TEXT_MIN_INK = 60


def _merge_by_gap(
    blocks: list[list[int]], gap_x: float, gap_y: float, max_w: float, max_h: float
) -> list[list[int]]:
    """把横向/纵向间隙都不超过阈值的块合并成一个簇。

    ``max_w`` / ``max_h`` 是**合并上限**：不加约束会链式传播——A 挨着 B、B 挨着 C，
    最后半张图黏成一个簇（实测把上方 5 个节点圈进同一个框）。
    一个节点框的尺寸有上限，超过就不该再合并。

    每个块是 ``[x, y, w, h, ink]``；合并时 ``ink`` 累加——调用方要靠它区分
    "真文字簇"和"噪点凑出来的簇"。
    """
    clusters = [list(b) for b in blocks]
    changed = True
    while changed:
        changed = False
        merged: list[list[int]] = []
        for box in clusters:
            for host in merged:
                dx = max(0, max(box[0], host[0]) - min(box[0] + box[2], host[0] + host[2]))
                dy = max(0, max(box[1], host[1]) - min(box[1] + box[3], host[1] + host[3]))
                if dx > gap_x or dy > gap_y:
                    continue
                x0, y0 = min(box[0], host[0]), min(box[1], host[1])
                x1 = max(box[0] + box[2], host[0] + host[2])
                y1 = max(box[1] + box[3], host[1] + host[3])
                if (x1 - x0) > max_w or (y1 - y0) > max_h:
                    continue
                host[:] = [x0, y0, x1 - x0, y1 - y0, host[4] + box[4]]
                changed = True
                break
            else:
                merged.append(box)
        clusters = merged
    return clusters


def _text_hint_boxes(binary: Any) -> list[tuple[int, int, int, int]]:
    """从墨迹里找"文字区域"当位置证据 —— **不需要 OCR**。

    为什么需要这一步：手绘框大量**不闭合**（断笔、字压在框线上），内孔通道在上面
    直接失效——实测一张 12 节点的真实手绘只认出 1 个节点。而 VLM 不出坐标，
    位置只能靠算法排，画出来跟原图完全不像（位置对齐 0/12）。

    字本身是稳定的小连通块，且天然落在各自框里。把小块按"一个节点框的尺寸上限"
    聚类，就得到节点文字所在的区域：实测 12 个节点的真实手绘 → 17 个簇，
    其中 11 个与节点一一对应。

    Returns:
        按阅读顺序（先上后下、先左后右）排好的 bbox 列表；块太少时返回空。
    """
    if binary is None or getattr(binary, "ndim", 0) != 2:
        return []
    try:
        cv2 = _cv2()  # 主 venv 没有 cv2：这一步只是位置加分项，缺了就退化成空列表
    except ImageProcessError:
        return []
    count, _labels, stats, _centroids = cv2.connectedComponentsWithStats(binary, connectivity=8)
    height, width = binary.shape
    blocks: list[list[int]] = []
    for index in range(1, count):
        x, y, w, h, area = (int(v) for v in stats[index][:5])
        if x <= 1 or y <= 1 or x + w >= width - 1 or y + h >= height - 1:
            continue  # 贴边的块是页面边框 / 阴影，不是字
        if area <= _TEXT_MAX_AREA and max(w, h) <= _TEXT_MAX_SIDE:
            blocks.append([x, y, w, h, area])
    if len(blocks) < 4:
        return []

    median_h = sorted(b[3] for b in blocks)[len(blocks) // 2]
    gap_x = max(16.0, 2.2 * median_h)
    gap_y = max(10.0, 1.2 * median_h)
    clusters = _merge_by_gap(blocks, gap_x, gap_y, max(140.0, width * 0.32), max(80.0, height * 0.22))
    boxes = [
        (c[0], c[1], c[2], c[3])
        for c in clusters
        if c[2] >= 30 and c[3] >= 16 and c[4] >= _TEXT_MIN_INK  # 末项：墨迹够多才算字
    ]
    return sorted(boxes, key=lambda b: (b[1] + b[3] / 2.0, b[0] + b[2] / 2.0))


def _select_binary(processed: Any) -> tuple[Any, list[DetectedShape]]:
    """挑一个能认出更多节点的二值图，返回 (binary, shapes)。

    两种二值化各有适配的输入类型，靠"数出多少节点"来选，不给输入分类打标签：
    - 自适应阈值：适合光照不均的**拍照**（纸张、阴影）。代价是对"彩色填充 +
      细边框"的**电子绘制图**会把填充也算成墨迹，整个框被填实、内孔消失；
    - Canny 边缘：只认灰度突变，对填充色不敏感，正好救回上面那类图。

    这是真实样本实测出来的：同一张电子流程图，自适应阈值认出 0 个节点，
    Canny 认出 6 个。
    """
    candidates = [processed.binary]
    try:
        cv2 = _cv2()
        gray = processed.gray
        candidates.append(cv2.Canny(cv2.GaussianBlur(gray, (3, 3), 0), 30, 90))
    except Exception:  # noqa: BLE001 - 边缘通道只是加分项，失败不影响主路径
        logger.debug("Canny 通道不可用，跳过", exc_info=True)

    best_binary, best_shapes, best_score = processed.binary, [], -1
    for binary in candidates:
        shapes = detect_shapes(binary)
        score = sum(1 for shape in shapes if shape.kind != "arrow")
        if score > best_score:
            best_binary, best_shapes, best_score = binary, shapes, score
        if score >= 3:  # 已经够搭一张图，不必再看下一个通道
            break
    return best_binary, best_shapes


def _safe_recognizer() -> TextRecognizer | None:
    """取 OCR 识别器；不可用（没装/模型加载失败）时返回 None，整条链路降级不报错。"""
    try:
        from inputs.text_recognizer import get_recognizer

        recognizer = get_recognizer()
        recognizer._ensure_ocr()
        return recognizer
    except OCRError as exc:
        logger.warning("OCR 不可用（%s），文字降级为空", exc)
        return None


def _to_graph_cv(
    processed: Any, domain: Domain, recognizer: TextRecognizer | None
) -> FlowGraph:
    """CV 通道：预处理产物 → FlowGraph。失败抛 SketchAdapterError，由 to_graph 决定是否兜底。"""
    binary, shapes, used_text_channel = _detect_nodes(processed, recognizer)
    node_shapes = [(idx, s) for idx, s in enumerate(shapes) if s.kind != "arrow"]
    if not node_shapes:
        raise SketchAdapterError("手绘图中未识别到任何节点形状")

    texts = _ocr_texts([s for _, s in node_shapes], processed.corrected, recognizer)

    variables: dict[str, Any] = {}
    nodes: list[dict[str, Any]] = []
    node_ids: dict[int, str] = {}
    last = len(node_shapes) - 1
    for i, ((shape_idx, shape), text) in enumerate(zip(node_shapes, texts, strict=True)):
        role = "first" if i == 0 else ("last" if i == last else "middle")
        node = _build_node(shape, text, i, role, variables)
        nodes.append(node)
        node_ids[shape_idx] = node["id"]

    edges = [
        e.model_dump(by_alias=True, mode="json", exclude_none=True)
        for e in detect_edges(binary, shapes, node_ids, recognizer, processed.corrected)
    ]

    # 识别结果太少时必须报错，不能靠 _repair_structure 补成一张"合法但空洞"的图。
    # 真实样本实测：一张 10 节点的手绘流程图可能只认出一个框、零条连线，
    # 补齐后会变成 START→END 两节点图，看起来能跑，实际什么都没表达。
    if len(node_shapes) < 2:
        raise SketchAdapterError(
            f"只识别出 {len(node_shapes)} 个节点形状（共检出 {len(shapes)} 个形状，"
            f"其中 {len(shapes) - len(node_shapes)} 个被判为箭头），不足以构成流程图。"
            "常见原因：分辨率过低、笔画过细、框图未闭合"
        )

    # 几何通道自检：**文字区域是独立于框线的证据**（不需要 OCR）。
    # 框认全了，文字区域数和节点数应当同量级；差一倍以上说明框大量漏认。
    # 为什么必须拦：这种残图"结构完全合法"（3 个框、2 条边，一切校验都过），
    # CV 直接返回就再也走不到 VLM。实测一张 11 节点的真实手稿被交成 3 个节点，
    # 而同一张图 VLM 读出了全部 11 个节点。缺一半节点的图比报错更糟——
    # 用户会把它当识别结果用。
    # 用原始自适应二值图做聚类，而不是 `binary`：后者可能是 Canny 边缘图，
    # 边缘图里每个字都是双线轮廓，区域数没有可比性。
    hints = _text_hint_boxes(getattr(processed, "binary", None))
    if hints and len(hints) >= 2 * len(node_shapes):
        raise SketchAdapterError(
            f"几何通道只认出 {len(node_shapes)} 个框，但图里找得到 {len(hints)} 处文字区域，"
            "说明框线大量没识别出来（常见原因：断笔、铅笔淡墨、框线不闭合）。"
            "这种残图结构看起来合法、实际缺一大半节点，已拒绝，转用视觉模型读图"
        )
    if not edges:
        raise SketchAdapterError(
            f"识别出 {len(node_shapes)} 个节点，但一条连线都没识别出来，无法确定流程走向。"
            "请确认节点之间有带箭头的连线，且连线两端靠近节点边框"
        )
    # 节点是 OCR 文字块补出来的（没有轮廓证据）时，对拓扑更保守：
    # 边太少意味着连线本身也没认出来，此时 _repair_structure 会按阅读顺序
    # 硬串出一条"看起来能跑"的链——那正是本项目最不该产出的东西。
    if used_text_channel:
        min_edges = max(1, len(node_shapes) // 3)
        if len(edges) < min_edges:
            raise SketchAdapterError(
                f"节点主要靠文字块补出（{len(node_shapes)} 个），但连线只检出 {len(edges)} 条"
                f"（至少需要 {min_edges} 条才敢补拓扑）。"
                "说明这张图的框线与连线都过淡/断续，靠图像处理无法还原流程走向。"
                "建议：提高拍摄分辨率（长边 ≥1200px）、用中性笔重画、避免铅笔淡墨；"
                "若输入无法改善，这类图需要视觉大模型直接读图出结构"
            )

    payload: dict[str, Any] = {
        "schema_version": "1.0",
        "domain": domain.value,
        "name": "手绘识别图",
        "nodes": nodes,
        "edges": edges,
        "variables": variables,
        "provenance": {"source": "sketch", "confidence": 0.5, "needs_review": True},
    }
    _repair_orientation(payload)
    fabricated = _repair_structure(payload)
    # 文字块通道下，节点位置本身就只是"字在哪里"，没有任何轮廓证据。
    # 若拓扑还要靠补齐（按阅读顺序硬串）才成立，那这张图就是编出来的——
    # 宁可报错，也不能给用户一张看起来能跑、实际流程全错的图。
    if used_text_channel and fabricated:
        raise SketchAdapterError(
            f"节点是 OCR 文字块补出的（{len(node_shapes)} 个），但连线只如实认出 "
            f"{len(edges)} 条，还差 {fabricated} 条要靠按阅读顺序硬串才能凑成流程图。"
            "这种图的结构不可信，已拒绝生成。"
            "建议提高输入质量（长边 ≥1200px、中性笔、正面拍摄、框线闭合），"
            "或改用视觉大模型直接读图出结构"
        )
    _converge_fanout(payload)  # 多路分叉 → 二叉判断链（流程图 IR 表达不了 N 叉）
    errors = diagnose_payload(payload)
    if errors:
        raise SketchAdapterError("手绘识别结果无法补齐为合法 IR", errors)
    graph = parse_graph(payload)
    graph.provenance = Provenance(source="sketch", confidence=0.5, needs_review=True)
    return graph


__all__ = ["to_graph", "SketchAdapterError"]


#: VLM 通道最多容忍多少条"补齐"出来的边。
#: VLM 读出来的结构常有收尾级遗漏（漏了 END、某个判断少一条出边、孤立节点没连上），
#: 实测一张 12 节点的手绘图典型要补 4~6 条。这里的态度是**不隐瞒、不静默**：
#: 允许补，但每一条都逐条打 warning 日志，并按下限把 provenance.confidence 降档，
#: UI 上走 needs_review 让人工确认。超过上限说明拓扑压根没读出来，直接拒绝。
_VLM_MAX_FABRICATED = 6


def _fabricate_budget(node_count: int) -> int:
    """按图规模给"允许补齐多少条边"。

    固定 6 太紧：12 节点的真实手绘约 14 条边，实测常补齐 4~5 条，模型少读两条就
    整图拒绝——用户看到的是"识别失败"。但也不能放开：补齐超过七成说明拓扑基本是编的。
    """
    return max(_VLM_MAX_FABRICATED, round(0.7 * node_count))


def _try_vlm(image: Any) -> tuple[Any | None, str]:
    """尝试 VLM 读图，返回 (reading 或 None, 失败原因)。

    不抛异常：VLM 是兜底通道，它失败不该盖掉 CV 通道给出的原始错误。
    网络抖动只重试一次——用户要的是"一定认得出来"，但不能无限等。
    """
    from inputs.vlm_reader import VLMError, VLMNotConfiguredError, read_sketch

    for attempt in range(2):
        try:
            return read_sketch(image), ""
        except VLMNotConfiguredError as exc:
            logger.info("VLM 通道未启用：%s", exc)
            return None, str(exc)
        except VLMError as exc:
            if attempt == 0:
                logger.warning("VLM 读图失败（%s），重试一次", exc)
                continue
            logger.warning("VLM 读图失败：%s", exc)
            return None, str(exc)
    return None, "VLM 未返回结果"


#: 文字明确表示"起点 / 终点"时的认定。只做**整词**匹配（去标点后完全相等），
#: 免得"结束判断"这种标签被误判成终点。
_START_WORDS = frozenset({"开始", "起点", "起始", "start", "begin", "entry"})
_END_WORDS = frozenset({"结束", "终点", "终止", "完成", "end", "finish", "exit", "done"})
_PUNCT = re.compile(r"[\s，。、,.!！?？：:；;（）()\[\]【】]")


def _refine_kind(kind: str, label: str) -> str:
    """按文字纠正节点的起止类型。

    模型的 kind 偶尔和文字对不上：实测一张三处"结束"的手稿里，VLM 只把最后一处
    标成 END，另外两处标成 PROCESS——于是结构补齐给它们各接一条出边，
    长出 `结束 → 结束` 这种边。文字写得清清楚楚，不该让模型的口误带着图走。

    只纠"开始 / 结束"两种，其余一律不动（`CONDITION` / `PROCESS` 的误判没有
    这么强的文字信号，硬改反而更糟）。
    """
    if kind not in ("PROCESS", "START", "END"):
        return kind
    text = _PUNCT.sub("", label or "").lower()
    if text in _END_WORDS:
        return "END"
    if text in _START_WORDS:
        return "START"
    return kind


def _reading_to_payload(reading: Any, positions: list[tuple[int, int, int, int]],
                        domain: Domain) -> dict[str, Any]:
    """VLM 读数 + 已对齐的位置 → IR payload（params 仍由 _build_node 生成）。"""
    kind_map = {
        "START": "rounded_rect",
        "END": "rounded_rect",
        "CONDITION": "diamond",
        "INPUT": "parallelogram",
        "OUTPUT": "parallelogram",
        "PROCESS": "rectangle",
    }
    variables: dict[str, Any] = {}
    nodes: list[dict[str, Any]] = []
    last = len(reading.nodes) - 1
    forced_start = False
    for index, item in enumerate(reading.nodes):
        bbox = positions[index] if index < len(positions) else (0, 0, 80, 24)
        kind = _refine_kind(item.kind, item.label)
        # 文字已经说清是起止，就绕过 role 直接定下来。START 只留第一个：
        # 一张图两个入口会让 start_node 取谁变成运气问题，第二个退回普通流程节点。
        forced = kind if kind in ("START", "END") else None
        if forced == "START":
            if forced_start:
                forced = None
            else:
                forced_start = True
        shape = DetectedShape(
            kind=kind_map.get(kind, "rectangle"),
            bbox=bbox,
            center=(bbox[0] + bbox[2] / 2.0, bbox[1] + bbox[3] / 2.0),
            confidence=item.confidence,
            contour=None,
        )
        role = "first" if index == 0 else ("last" if index == last else "middle")
        nodes.append(_build_node(shape, item.label, index, role, variables, forced))

    edges: list[dict[str, Any]] = []
    kind_of = {n["id"]: n["kind"] for n in nodes}
    dropped: list[str] = []
    for edge in reading.edges:
        if edge.source == edge.target:
            continue
        src, dst = f"n{edge.source}", f"n{edge.target}"
        # 终点没有"下一步"，起点没有"上一步"。模型看图时会把它看到的相邻关系
        # 一路写成边，于是一张图三处「结束」就长出 `结束 → 结束`，最后卡在 E003。
        # 文字已经把这两类节点的性质说死了，这类边一律丢弃，不交给结构补齐去修。
        if kind_of.get(src) == "END" or kind_of.get(dst) == "START":
            dropped.append(f"{src}({kind_of.get(src)})->{dst}({kind_of.get(dst)})")
            continue
        item: dict[str, Any] = {"from": src, "to": dst}
        # IR 只认 True/False；图上的 是/否/Y/N 用既有映射归一化
        label = _LABEL_MAP.get(edge.label.strip().lower()) if edge.label else None
        if label:
            item["label"] = label
            item["type"] = "conditional"
        edges.append(item)

    if dropped:
        logger.warning("丢弃 %d 条与起止节点矛盾的边（模型读数残留）：%s",
                       len(dropped), "、".join(dropped))

    return {
        "schema_version": "1.0",
        "domain": domain.value,
        "name": "手绘识别图（VLM）",
        "nodes": nodes,
        "edges": edges,
        "variables": variables,
        "provenance": {"source": "sketch", "confidence": 0.6, "needs_review": True},
    }


def _to_graph_from_reading(
    reading: Any,
    processed: Any,
    recognizer: TextRecognizer | None,
    domain: Domain,
    report: dict[str, Any] | None = None,
) -> FlowGraph:
    """VLM 通道：读数 → 对齐位置 → IR。结构不合法就报错，不硬凑。"""
    from inputs.vlm_reader import align_positions, best_similarity

    _binary, shapes = _select_binary(processed)
    hints = _text_hint_boxes(getattr(processed, "binary", None))
    # OCR 只是位置参照，而纯 CPU paddle 跑一次整图 OCR 以分钟计：CV 的墨迹证据
    # （真实轮廓 + 文字块）够给节点定位时就不跑它，证据太少才回退整图 OCR。
    free_evidence = [s for s in shapes if getattr(s, "contour", None) is not None]
    regions: list[Any] = []
    if recognizer is not None and len(free_evidence) + len(hints) < max(4, len(reading.nodes) // 2):
        try:
            regions = recognizer.recognize_regions(processed.corrected)
        except OCRError as exc:  # OCR 只是位置参照，失败不影响主流程
            logger.warning("OCR 位置参照不可用：%s", exc)
    else:
        logger.info(
            "位置证据足够（%d 轮廓 + %d 文字块），跳过整图 OCR",
            len(free_evidence), len(hints),
        )

    positions, aligned = align_positions(
        reading,
        regions,
        shapes,
        processed.corrected.shape,
        hints=hints,
    )
    payload = _reading_to_payload(reading, positions, domain)

    # 不做 _repair_orientation：VLM 的边方向来自看图，比墨迹密度可靠，翻它反而会错。
    before = {(e["from"], e["to"]) for e in payload["edges"]}
    fabricated = _repair_structure(payload)
    budget = _fabricate_budget(len(payload["nodes"]))
    if fabricated > budget:
        raise SketchAdapterError(
            f"VLM 读出的结构缺 {fabricated} 条连线（超过可容忍的 {budget} 条），"
            "补齐就成了编造拓扑，已拒绝生成。建议提高拍摄质量后重试，或在人工校正页手工连线"
        )
    labels = {n["id"]: n["label"] for n in payload["nodes"]}
    for edge in payload["edges"]:
        if (edge["from"], edge["to"]) in before:
            continue
        logger.warning(
            "拓扑项为补齐（按阅读顺序推断，图上并无此连线，需人工确认）：%s(%s) -> %s(%s)",
            edge["from"], labels.get(edge["from"], "?"), edge["to"], labels.get(edge["to"], "?"),
        )

    # 多路分叉 → 二叉判断链（流程图 IR 表达不了 N 叉）。放在补齐告警之后，
    # 两者的日志措辞不同：一个是"图里没这条线"，一个是"这里是个分叉点"。
    split_nodes, split_edges = _converge_fanout(payload)

    errors = diagnose_payload(payload)
    if errors:
        raise SketchAdapterError("VLM 读数无法构成合法 IR", errors)

    graph = parse_graph(payload)
    # 补齐的边按风险分档计权：接到 END 的是"这个框确实没画去向，按分支末端收尾"，
    # 比"在两个中间节点之间凭空连一条"稳得多，不该按同一价码扣分。
    end_ids = {n["id"] for n in payload["nodes"] if n["kind"] == "END"}
    tails = sum(
        1
        for e in payload["edges"]
        if (e["from"], e["to"]) not in before and e["to"] in end_ids
    )
    confidence = (
        0.6
        - 0.05 * (fabricated - tails)
        - 0.025 * tails
        - 0.04 * split_nodes
        - (0.05 if not all(aligned) else 0.0)
    )
    graph.provenance = Provenance(
        source="sketch", confidence=max(0.2, round(confidence, 2)), needs_review=True
    )
    logger.info(
        "VLM 通道成图：节点=%d 边=%d 补齐=%d（其中收尾 %d）推断分叉点=%d/%d 位置对齐=%d/%d",
        len(graph.nodes), len(graph.edges), fabricated, tails,
        split_nodes, split_edges, sum(aligned), len(aligned),
    )
    _fill_report(report, reading, regions, fabricated, confidence, best_similarity)
    return graph


#: 模型自评分低于这个值的节点算"这一格没看清"，值得让人核对。
#: 0.7 不是拍出来的：读对的中文标签普遍报 0.85~0.98，读错的报 0.3~0.6；
#: 阈值再高会把正常标签也列进来，清单就没人看了。
_LOW_CONFIDENCE = 0.7

#: 与 OCR 的最佳相似度低于这个值时，认为"两条路读法不一致"。
#: 手写连笔时 OCR 常把整串读花（实测「是否安装校验」→「星否安装控验」，相似度 0.5），
#: 所以这个数只用来**挑可疑格子**，不用来判对错 —— 定论始终是人在校正页下。
_DISAGREE = 0.55


def _fill_report(
    report: dict[str, Any] | None,
    reading: Any,
    regions: list[Any],
    fabricated: int,
    confidence: float,
    best_similarity: Any,
) -> None:
    """把"这次读得有多可靠"写进调用方给的 dict（不传就什么都不做）。

    为什么要这份东西：识别结果本身只有一条 ``needs_review=True``，用户点进校正页
    面对二三十个框，不知道该看哪几格。这里把**最可疑的几格**点名出来 ——
    模型自己没把握的、以及 OCR 与模型读法差得远的 —— 复核就从"全都看一遍"
    变成"看这 3 个"。

    ``report`` 是调用方的可变 dict，不是返回值：这条链路的返回值冻结在
    ``FlowGraph`` 上（A9 契约），多出来的诊断信息只能走侧信道。
    """
    if report is None:
        return

    texts = [str(getattr(region, "text", "")) for region in regions or []]
    low: list[dict[str, Any]] = []
    disagree: list[dict[str, Any]] = []
    for node in reading.nodes:
        label = getattr(node, "label", "")
        if getattr(node, "confidence", 1.0) < _LOW_CONFIDENCE:
            low.append({"label": label, "confidence": round(float(node.confidence), 2)})
        if texts:
            score = best_similarity(label, texts)
            if score < _DISAGREE:
                # 只记相似度最高的那条 OCR 读法，方便人对照"模型说 A、OCR 说 B"
                closest = max(texts, key=lambda t: best_similarity(label, [t]))
                disagree.append({"label": label, "ocr": closest, "score": round(score, 2)})

    report.update(
        {
            "mode": "vlm",
            "nodes": len(reading.nodes),
            "edges": len(reading.edges),
            "fabricated": fabricated,
            "confidence": max(0.2, round(confidence, 2)),
            "low": low,
            "disagree": disagree,
        }
    )



def _relayout(graph: FlowGraph) -> FlowGraph:
    """把识别出的坐标换成"按拓扑排好的"坐标。

    识别给的 ``position`` 是笔迹位置：节点会重叠、会歪、会挤成一团，而用户要的是
    **一张规整的流程图**，不是复刻草稿纸。统一重排同时抹掉了 VLM 的坐标误差与
    各种来源的哨兵值（曾出现 ``y=1e6``）。
    """
    from ir.layout import layered_layout

    positions = layered_layout(graph)
    for node in graph.nodes:
        point = positions.get(node.id)
        if point is not None:
            node.position["x"] = float(point[0])
            node.position["y"] = float(point[1])
    return graph


#: 占位标签：`_build_node` 在"框认出来了、字没读到"时写的 `节点N`。
_PLACEHOLDER_LABEL = re.compile(r"^节点\d+$")


def _labels_are_placeholders(graph: FlowGraph) -> bool:
    """整张图的文字是否全是 `节点N` 编号 —— 即**一个字都没读到**。

    为什么要单独判：这种图"结构完全合法"，边的走向也对，一路校验全过。
    唯一的症状就是标签全是编号，而标签恰恰是用户唯一想从图里拿回来的东西。
    实测一张 22 框的电子流程图（缺 paddleocr）：CV 用 0.2 秒"成功"返回，
    节点全叫 `节点0…节点19`，用户看到的是自己画的流程图被读成一张空表。

    只统计中间节点：起止点的 `开始` / `结束` 是形状推出来的，不是读出来的字。
    """
    labels = [
        node.label.strip()
        for node in graph.nodes
        if node.kind.value not in ("START", "END")
    ]
    return bool(labels) and all(_PLACEHOLDER_LABEL.match(label) for label in labels)


def _retry_with_vlm_when_unlabeled(
    graph: FlowGraph,
    processed: Any,
    recognizer: TextRecognizer | None,
    domain: Domain,
    report: dict[str, Any] | None = None,
) -> FlowGraph:
    """CV 交出"全编号标签"的图时，改用 VLM 重读一遍。

    为什么值得多等几十秒：CV 那条路读不到字时**不会失败**（框和连线都在），
    所以 VLM 永远轮不到。旧行为是直接返回编号图，等于把"我没读到字"说成了
    "你的图就长这样"。宁可慢，也不能把空表当识别结果。

    VLM 不可用 / 也读不出来时**不抛错**：手绘"只画框不写字"是合法输入，
    此时编号标签是如实反映（框在、字没有）。但要把这件事说清——
    置信度压到地板 + 一条 error 日志，别让它看起来像一次成功的识别。
    """
    if not _labels_are_placeholders(graph):
        return graph

    reading, why = _try_vlm(processed.corrected)
    if reading is None:
        logger.error(
            "这张图一个字都没读到：%d 个框的标签全是编号，视觉模型也没接上（%s）。"
            "常见原因：没装 OCR（pip install -r requirements-cv.txt）或图太小；"
            "装上 OCR、或配好 VLM_API_KEY 后重试。",
            len(graph.nodes), why,
        )
        graph.provenance = Provenance(source="sketch", confidence=0.15, needs_review=True)
        return graph

    try:
        vlm_graph = _to_graph_from_reading(reading, processed, recognizer, domain, report)
    except SketchAdapterError as exc:
        logger.error(
            "CV 只认出框、字一个没读到；VLM 读到了 %d 个节点但还原不成合法流程（%s）。"
            "这张图的标签仍是编号，别当成识别结果用。",
            len(reading.nodes), str(exc).splitlines()[0],
        )
        graph.provenance = Provenance(source="sketch", confidence=0.15, needs_review=True)
        return graph

    logger.warning(
        "CV 认出 %d 个框但一个字都没读到（标签全是编号），已改用 VLM 读图：%d 节点 / %d 边",
        len(graph.nodes), len(reading.nodes), len(reading.edges),
    )
    return vlm_graph


def _read_mode() -> str:
    """读图偏好：``fast``（本地 CV+OCR，默认）/ ``accurate``（直接交给 VLM）。

    读不到配置时按 fast 处理——这条链路不该因为配置模块出问题就整条挂掉。
    """
    try:
        from config import get_settings

        return (get_settings().sketch_read_mode or "fast").strip().lower()
    except Exception:  # noqa: BLE001
        return "fast"


def to_graph(
    image_bytes: bytes, domain: Domain, *, report: dict[str, Any] | None = None
) -> FlowGraph:
    """整幅手绘图 → FlowGraph（needs_review=True，走人工校正页）。

    降级链：**先走 CV**（不需要网络、可离线），CV 明确失败且配置了 VLM 时才走 VLM。
    两条都失败时，异常里同时带上两边的失败原因，便于判断是输入质量还是模型能力问题。

    例外：``SKETCH_READ_MODE=accurate``（现在的默认）时**先**试 VLM
    （见下方"为什么不能只复核低分节点"）。

    ``report`` 是可选的**诊断出参**：传一个 dict 进来，会填上这次用哪条通道、
    多少个节点、哪些格子的文字存疑（见 ``_fill_report``）。界面靠它说
    "去看这 3 格"，而不是让人对着三十个框从头核一遍。
    """
    processed = preprocess(image_bytes)
    recognizer = _safe_recognizer()

    # 为什么不是"只把 OCR 读得不确定的节点拿去复核"：试过，判不出来。
    # 同一张 602×911 的图上，读错的「星否安装校验」置信度 0.94，读对的「登录」只有 0.91——
    # 分数高低和读得对不对没有对应关系（OCR 对"像字的错字"一样自信）。
    # 既然分不出哪些可疑，就只能二选一：全用本地 OCR（快），或全用 VLM（准）。
    if _read_mode() == "accurate":
        reading, why = _try_vlm(processed.corrected)
        if reading is None:
            logger.warning("读图偏好=accurate，但 VLM 不可用（%s），退回本地识别", why)
        else:
            try:
                graph = _to_graph_from_reading(
                    reading, processed, recognizer, domain, report
                )
            except SketchAdapterError as exc:
                logger.warning(
                    "读图偏好=accurate，但 VLM 结果还原不成合法流程（%s），退回本地识别",
                    str(exc).splitlines()[0],
                )
            else:
                return _relayout(graph)

    try:
        graph = _to_graph_cv(processed, domain, recognizer)
    except SketchAdapterError as cv_error:
        reading, why = _try_vlm(processed.corrected)
        if reading is None:
            raise
        logger.warning(
            "CV 通道失败（%s），改用 VLM 读图：%d 节点 / %d 边",
            str(cv_error).splitlines()[0], len(reading.nodes), len(reading.edges),
        )
        try:
            graph = _to_graph_from_reading(reading, processed, recognizer, domain, report)
        except SketchAdapterError as vlm_error:
            raise SketchAdapterError(
                "图像处理与 VLM 读图都没能还原这张流程图",
                [f"CV：{cv_error}", f"VLM：{vlm_error}"],
            ) from vlm_error
        return _relayout(graph)

    # CV 没抛错 ≠ 读到了东西：框和连线都在、字一个没读到时它照样"成功"。
    # 这一步把那种图交给 VLM 再读一次（见 _retry_with_vlm_when_unlabeled）。
    graph = _relayout(
        _retry_with_vlm_when_unlabeled(graph, processed, recognizer, domain, report)
    )
    if report is not None and "mode" not in report:
        # 一路走完 CV、也没触发"全编号标签"重读：如实标成 CV 通道。
        report.update(
            {
                "mode": "cv",
                "nodes": len(graph.nodes),
                "edges": len(graph.edges),
                "fabricated": 0,
                "confidence": graph.provenance.confidence,
                "low": [],
                "disagree": [],
            }
        )
    return graph
