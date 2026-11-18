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

from inputs.edge_detector import detect_edges
from inputs.image_processor import preprocess
from inputs.shape_detector import DetectedShape, detect_shapes
from inputs.text_recognizer import OCRError, TextRecognizer
from ir import Domain, FlowGraph, Provenance, diagnose_payload, parse_graph

logger = logging.getLogger("inputs.sketch_adapter")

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


def _clean_expr(text: str) -> str:
    """把节点文字清理成候选表达式（去掉问号与首尾空白）。"""
    return text.replace("？", "").replace("?", "").strip()


def _build_node(
    shape: DetectedShape, text: str, index: int, role: str, variables: dict[str, Any]
) -> dict[str, Any]:
    """按形状类别 + 文字语义构造节点 payload。role: first/last/middle。"""
    nid = f"n{index}"
    label = text or f"节点{index}"
    params: dict[str, Any] = {}
    kind = "PROCESS"

    if shape.kind == "rounded_rect":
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
            # 读不出赋值语句：给一条合法占位赋值并顺手声明目标变量。
            # 原来的 ``{"code": "pass"}`` 会被 A8 判 E005，生成的代码也跑不起来。
            placeholder = f"step{index}"
            params = {"assign": f"{placeholder} = 0"}
            variables.setdefault(placeholder, {"type": "int", "default": 0})

    return {
        "id": nid,
        "kind": kind,
        "label": label,
        "params": params,
        "position": {"x": float(shape.center[0]), "y": float(shape.center[1])},
    }


def _repair_structure(payload: dict[str, Any]) -> None:
    """结构补齐：保证 START/END、无悬空节点、分支恰好两条 True/False 出边。"""
    nodes: list[dict] = payload["nodes"]
    edges: list[dict] = payload["edges"]
    ids = [n["id"] for n in nodes]
    kinds = {n["id"]: n["kind"] for n in nodes}

    if "START" not in kinds.values():
        nodes.insert(0, {"id": "start_auto", "kind": "START", "label": "开始",
                         "params": {}, "position": {"x": 0.0, "y": -60.0}})
        ids.insert(0, "start_auto")
        kinds["start_auto"] = "START"
    if "END" not in kinds.values():
        nodes.append({"id": "end_auto", "kind": "END", "label": "结束",
                      "params": {}, "position": {"x": 0.0, "y": 1e6}})
        ids.append("end_auto")
        kinds["end_auto"] = "END"

    start_id = next(nid for nid in ids if kinds[nid] == "START")
    end_id = next(nid for nid in ids if kinds[nid] == "END")
    order = [nid for nid in ids if nid not in (start_id, end_id)]

    def outs(nid: str) -> list[dict]:
        """取节点出边。"""
        return [e for e in edges if e["from"] == nid]

    def ins(nid: str) -> list[dict]:
        """取节点入边。"""
        return [e for e in edges if e["to"] == nid]

    def add(frm: str, to: str, **kw: Any) -> None:
        """追加一条去重、无自环的边。"""
        if frm == to:
            return
        if any(e["from"] == frm and e["to"] == to for e in edges):
            return
        edges.append({"from": frm, "to": to, **kw})

    # 非分支节点不得有 conditional 出边
    for edge in edges:
        if edge.get("type") == "conditional" and kinds.get(edge["from"]) != "CONDITION":
            edge.pop("type", None)
            edge.pop("label", None)

    # 悬空节点按阅读顺序串起来
    for pos, nid in enumerate(order):
        if not outs(nid):
            nxt = order[pos + 1] if pos + 1 < len(order) else end_id
            add(nid, nxt)
        if not ins(nid):
            prev = order[pos - 1] if pos > 0 else start_id
            add(prev, nid)
    if not outs(start_id):
        add(start_id, order[0] if order else end_id)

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
            edge = {"from": nid, "to": target}
            edges.append(edge)
            branch_outs.append(edge)
        for edge, label in zip(branch_outs, ("True", "False"), strict=True):
            edge["label"] = label
            edge["type"] = "conditional"

    # 清理指向不存在节点 / 自环的边
    id_set = set(ids)
    payload["edges"] = [
        e for e in edges if e["from"] in id_set and e["to"] in id_set and e["from"] != e["to"]
    ]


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


def to_graph(image_bytes: bytes, domain: Domain) -> FlowGraph:
    """整幅手绘图 → FlowGraph（needs_review=True，走人工校正页）。"""
    processed = preprocess(image_bytes)
    shapes = detect_shapes(processed.binary)
    node_shapes = [(idx, s) for idx, s in enumerate(shapes) if s.kind != "arrow"]
    if not node_shapes:
        raise SketchAdapterError("手绘图中未识别到任何节点形状")

    recognizer: TextRecognizer | None
    try:
        from inputs.text_recognizer import get_recognizer
        recognizer = get_recognizer()
        recognizer._ensure_ocr()
    except OCRError as exc:
        logger.warning("OCR 不可用（%s），文字降级为空", exc)
        recognizer = None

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
        for e in detect_edges(processed.binary, shapes, node_ids, recognizer, processed.corrected)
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
    if not edges:
        raise SketchAdapterError(
            f"识别出 {len(node_shapes)} 个节点，但一条连线都没识别出来，无法确定流程走向。"
            "请确认节点之间有带箭头的连线，且连线两端靠近节点边框"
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
    _repair_structure(payload)
    errors = diagnose_payload(payload)
    if errors:
        raise SketchAdapterError("手绘识别结果无法补齐为合法 IR", errors)
    graph = parse_graph(payload)
    graph.provenance = Provenance(source="sketch", confidence=0.5, needs_review=True)
    return graph


__all__ = ["to_graph", "SketchAdapterError"]