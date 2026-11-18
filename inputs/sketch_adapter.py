"""手绘 → IR 整合（B12）。

对外契约（冻结）::

    to_graph(image_bytes: bytes, domain: Domain) -> FlowGraph

流水线：预处理（B8）→ 形状检测（B9）→ 节点文字 OCR（B10）→ 边检测（B11）
→ 结构补齐 → diagnose_payload 自检 → parse_graph。
手绘结果允许不完美：``provenance.source="sketch"``、``needs_review=True``，
由 C 的人工校正页兜底。
"""

from __future__ import annotations

import logging
import re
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
                expr = "result"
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
            params = {"code": "pass"}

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

    payload: dict[str, Any] = {
        "schema_version": "1.0",
        "domain": domain.value,
        "name": "手绘识别图",
        "nodes": nodes,
        "edges": edges,
        "variables": variables,
        "provenance": {"source": "sketch", "confidence": 0.5, "needs_review": True},
    }
    _repair_structure(payload)
    errors = diagnose_payload(payload)
    if errors:
        raise SketchAdapterError("手绘识别结果无法补齐为合法 IR", errors)
    graph = parse_graph(payload)
    graph.provenance = Provenance(source="sketch", confidence=0.5, needs_review=True)
    return graph


__all__ = ["to_graph", "SketchAdapterError"]