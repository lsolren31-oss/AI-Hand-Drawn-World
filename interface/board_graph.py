
from __future__ import annotations

import keyword
import re
from collections.abc import Mapping
from typing import Any, Final

from interface.text_plan import extract_assignments, referenced_names
from ir.flow_ir import Domain, FlowGraph, parse_graph

__all__ = ["graph_from_board", "node_from_shape"]

_TYPE_TO_KIND: Final[dict[str, str]] = {
    "start": "START",
    "end": "END",
    "process": "PROCESS",
    "decision": "CONDITION",
    "input": "INPUT",
    "output": "OUTPUT",
}

_DEFAULT_TEXT: Final[dict[str, str]] = {
    "start": "开始",
    "end": "结束",
    "process": "处理",
    "decision": "条件 ?",
    "input": "输入",
    "output": "输出",
}

_INPUT_PREFIX: Final[tuple[str, ...]] = ("请输入", "输入参数", "输入", "读入", "读取", "整数", "实数", "浮点数", "字符串")
_OUTPUT_PREFIX: Final[tuple[str, ...]] = ("输出结果", "输出", "打印", "显示", "返回", "得到")

_IDENT: Final[re.Pattern[str]] = re.compile(r"[A-Za-z_\u4e00-\u9fff][\w\u4e00-\u9fff]*")

_SYMBOL: Final[dict[str, str]] = {
    "≥": ">=",
    "≤": "<=",
    "≠": "!=",
    "＝": "=",
    "×": "*",
    "÷": "/",
    "！": "!",
}




def _clean(text: str) -> str:
    return (text or "").strip()


def _derive_name(text: str, prefixes: tuple[str, ...]) -> str | None:
    """从「输入 半径 r」这类文字里揪出变量名；揪不出返回 ``None``。"""
    cleaned = text
    for prefix in prefixes:
        cleaned = cleaned.replace(prefix, " ")
    tokens = _IDENT.findall(cleaned)
    for token in reversed(tokens):
        if token.isidentifier() and not keyword.iskeyword(token):
            return token
    return None


def _cond_expr(text: str) -> tuple[str, bool]:
    """判断框文字 → 表达式。第二个返回值表示"看起来像不像能跑的表达式"。"""
    expr = _clean(text)
    for src, dst in _SYMBOL.items():
        expr = expr.replace(src, dst)
    for filler in ("是否", "如果", "假如", "若", "吗"):
        expr = expr.replace(filler, "")
    expr = expr.strip().rstrip("？?：: ").strip()
    if not expr:
        return "True", False
    looks_ok = any(op in expr for op in ("==", "!=", ">", "<", " and ", " or ", "not ", "%"))
    return expr, looks_ok




def node_from_shape(shape: Mapping[str, Any], node_id: str) -> tuple[dict[str, Any], list[str]]:
    """一个画板图形 → 一个 IR 节点 dict。返回 (节点, 警告列表)。"""
    kind_type = str(shape.get("type") or "process")
    kind = _TYPE_TO_KIND.get(kind_type, "PROCESS")
    text = _clean(str(shape.get("text") or "")) or _DEFAULT_TEXT.get(kind_type, "处理")
    warnings: list[str] = []
    if not _clean(str(shape.get("text") or "")):
        warnings.append(f"有个「{text}」框没写字，先按默认名占位")

    params: dict[str, Any] = {}
    label = text

    if kind == "INPUT":
        var = _derive_name(text, _INPUT_PREFIX) or f"x{node_id}"
        params = {"var": var}
        label = text if text != "输入" else f"输入 {var}"
    elif kind == "OUTPUT":
        var = _derive_name(text, _OUTPUT_PREFIX)
        if var is None:
            var = f"out_{node_id}"
            warnings.append(f"输出框「{text}」没写变量名，暂用占位名 {var}")
        params = {"expr": var}
        label = text if text != "输出" else f"输出 {var}"
    elif kind == "PROCESS":
        assignments = extract_assignments(text)
        if assignments:
            var, expr = assignments[0]
            params = {"assign": f"{var} = {expr}"}
        else:
            # 不是赋值语句。注意：**不能**塞成 {"expr": ...} —— 结构校验允许，
            # 但解释器只认赋值（"PROCESS 节点只执行赋值"），图能过校验却跑不起来。
            # 这里记成一个常量步骤，保证能执行；语义仍然是"这一步就是这句说明"。
            params = {"assign": f"step_{node_id} = {text!r}"}
            warnings.append(
                f"处理框「{text}」不是 `变量 = 表达式`，已按常量步骤 step_{node_id} 记录（不影响执行）；"
                "想让它真参与计算，双击改成 `c = a + b` 这种写法"
            )
    elif kind == "CONDITION":
        expr, looks_ok = _cond_expr(text)
        params = {"expr": expr}
        if not looks_ok:
            warnings.append(f"判断框「{text}」不像可计算的表达式，建议写成 `r > 0` 这种形式")

    return (
        {
            "id": node_id,
            "kind": kind,
            "label": label,
            "params": params,
            "position": {
                "x": float(shape.get("x") or 0.0),
                "y": float(shape.get("y") or 0.0),
            },
        },
        warnings,
    )




def missing_variables(nodes: list[dict[str, Any]]) -> list[str]:
    """节点里用到、但既没画「输入」框、也没被赋过值的名字。

    这些名字必须补进 ``variables``：否则解释器执行到 ``输出 n`` 会 NameError，
    生成的代码也少一个参数（B5 只把 INPUT 节点当形参，其余靠 variables 初始化）。
    """
    declared = {n["params"].get("var") for n in nodes if n["kind"] == "INPUT"}
    assigned: set[str] = set()
    expressions: list[str] = []
    for node in nodes:
        params = node.get("params") or {}
        if node["kind"] == "PROCESS" and "assign" in params:
            target, _, rhs = str(params["assign"]).partition("=")
            assigned.add(target.strip())
            expressions.append(rhs)
        elif node["kind"] in {"CONDITION", "WHILE", "FOR"} and params.get("expr"):
            expressions.append(str(params["expr"]))
        elif node["kind"] == "OUTPUT" and params.get("expr"):
            expressions.append(str(params["expr"]))

    missing: list[str] = []
    for expr in expressions:
        for name in referenced_names(expr):
            if name in declared or name in assigned or name in missing:
                continue
            missing.append(name)
    return missing


def graph_from_board(
    payload: Mapping[str, Any] | None,
) -> tuple[FlowGraph | None, list[str], list[str]]:
    """画板 payload → ``(图, 警告, 错误)``。``图`` 为 ``None`` 时看 ``错误``。"""
    if not payload:
        return None, [], ["画板还是空的：先在上面拖出几个框，再用箭头连起来"]

    raw_shapes = [s for s in (payload.get("shapes") or []) if isinstance(s, Mapping) and s.get("id")]
    if not raw_shapes:
        return None, [], ["画板还是空的：先在上面拖出几个框，再用箭头连起来"]

    warnings: list[str] = []
    nodes: list[dict[str, Any]] = []
    shape_to_node: dict[str, str] = {}
    kind_of: dict[str, str] = {}

    for idx, shape in enumerate(raw_shapes, start=1):
        node_id = f"b{idx}"
        node, warns = node_from_shape(shape, node_id)
        nodes.append(node)
        shape_to_node[str(shape["id"])] = node_id
        kind_of[node_id] = node["kind"]
        warnings.extend(warns)

    starts = [nid for nid, kind in kind_of.items() if kind == "START"]
    if len(starts) > 1:
        return None, warnings, ["画板上有多个「开始」框，只能留一个（其余可改成处理框）"]

    edges: list[dict[str, Any]] = []
    seen: set[tuple[str, str]] = set()
    for link in payload.get("links") or []:
        if not isinstance(link, Mapping):
            continue
        src = shape_to_node.get(str(link.get("from")))
        dst = shape_to_node.get(str(link.get("to")))
        if not src or not dst or src == dst:
            continue
        if (src, dst) in seen:
            continue
        seen.add((src, dst))
        edges.append({"from": src, "to": dst})

    ends = [nid for nid, kind in kind_of.items() if kind == "END"]
    if not ends:
        end_id = "end"
        nodes.append(
            {
                "id": end_id,
                "kind": "END",
                "label": "结束",
                "params": {},
                "position": {
                    "x": max(float(n["position"]["x"]) for n in nodes) + 200.0,
                    "y": float(nodes[0]["position"]["y"]),
                },
            }
        )
        kind_of[end_id] = "END"
        ends = [end_id]
        has_out = {e["from"] for e in edges}
        exits = [n["id"] for n in nodes if n["id"] not in has_out and n["id"] != end_id]
        if not exits:
            exits = [n["id"] for n in nodes if n["id"] != end_id][-1:]
        for nid in exits:
            edges.append({"from": nid, "to": end_id, "inferred": True})
        warnings.append("画板上没有「结束」框，已自动补一个并用虚线接住出口")

    if not starts:
        start_id = "start"
        nodes.insert(
            0,
            {
                "id": start_id,
                "kind": "START",
                "label": "开始",
                "params": {},
                "position": {
                    "x": min(float(n["position"]["x"]) for n in nodes) - 200.0,
                    "y": float(nodes[0]["position"]["y"]),
                },
            },
        )
        kind_of[start_id] = "START"
        has_in = {e["to"] for e in edges}
        body = [n["id"] for n in nodes if n["kind"] not in {"START", "END"}]
        entrances = [nid for nid in body if nid not in has_in] or body[:1] or ends[:1]
        for nid in entrances:
            edges.append({"from": start_id, "to": nid, "inferred": True})
        starts = [start_id]
        warnings.append("画板上没有「开始」框，已自动补一个并用虚线连到入口节点")

    inferred_branch = False
    for node in nodes:
        nid = node["id"]
        if node["kind"] not in {"CONDITION", "WHILE", "FOR"}:
            continue
        outs = [e for e in edges if e["from"] == nid]
        if len(outs) > 2:
            warnings.append(f"判断框「{node['label']}」连了 {len(outs)} 条出边，只保留前两条")
            dropped = {id(e) for e in outs[2:]}
            edges[:] = [e for e in edges if id(e) not in dropped]
            outs = outs[:2]
        for idx, edge in enumerate(outs):
            edge["type"] = "conditional"
            edge["label"] = "True" if idx == 0 else "False"
        if len(outs) < 2:
            for idx in range(len(outs), 2):
                edges.append(
                    {
                        "from": nid,
                        "to": ends[0],
                        "type": "conditional",
                        "label": "True" if idx == 0 else "False",
                        "inferred": True,
                    }
                )
            inferred_branch = True
    if inferred_branch:
        warnings.append("有判断框只画了一条分支：缺的那条已补到「结束」，图上用虚线标出，请确认")

    # 非分支节点的出边一律当数据流（label/type 清掉，否则触发 S010）
    for node in nodes:
        if node["kind"] in {"CONDITION", "WHILE", "FOR"}:
            continue
        for edge in edges:
            if edge["from"] == node["id"]:
                edge.pop("label", None)
                edge.pop("type", None)

    has_inferred = any(e.get("inferred") for e in edges)
    title = _clean(str(payload.get("title") or "")) or "手绘流程图"

    variables = {
        n["params"]["var"]: {"type": "float", "default": 3.0}
        for n in nodes
        if n["kind"] == "INPUT" and n.get("params", {}).get("var")
    }
    missing = missing_variables(nodes)
    for name in missing:
        variables[name] = {"type": "float", "default": 1.0}
    if missing:
        warnings.append(
            f"「{'、'.join(missing)}」没有画「输入」框，已按变量声明（默认 1.0）——"
            "执行页会出现对应的输入项，也可以在画板上补一个「输入」框"
        )

    graph_payload: dict[str, Any] = {
        "schema_version": "1.0",
        "domain": Domain.FLOWCHART.value,
        "name": title[:32],
        "nodes": nodes,
        "edges": edges,
        "variables": variables,
        "provenance": {
            "source": "canvas",
            "confidence": 0.82 if (has_inferred or warnings) else 1.0,
            "needs_review": bool(has_inferred or warnings),
        },
    }

    try:
        graph = parse_graph(graph_payload)
    except Exception as exc:  # noqa: BLE001 - 结构不符要给人话，不是栈
        return None, warnings, [f"这张图还不能转成可执行流程：{exc}"]
    return graph, warnings, []
