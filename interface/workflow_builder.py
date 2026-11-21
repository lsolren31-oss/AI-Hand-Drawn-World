"""工作流搭建器（C5）。

**没有画布**，就是一张表单：选节点类型 → 填参数 → 选它从谁后面接出来 → 添加。
比拖拽画布土，但答辩现场不会因为拖歪一个节点而耽误时间，也不会因为
浏览器缩放把图拖丢。

domain 固定 ``workflow``：只给工作流节点（没有 WHILE / FOR —— 那两个属于流程图），
``PARALLEL`` 想连几条就几条，汇合要用 ``JOIN`` + 边 ``type="join"`` 且带 ``join_key``，
这些约束在添加时就会校验，不等到最后一刻才报错。
"""

from __future__ import annotations

import json
from typing import Any

import streamlit as st

from interface import components as c
from interface import state
from ir import parse_graph_soft
from ir.flow_ir import Domain, NodeKind
from ir.registry import NODE_META, kinds_for

__all__ = ["render"]

_DOMAIN = Domain.WORKFLOW
#: 添加边时可选的类型（条件边留给校正页，这里不做，否则还要处理 True/False 的成对约束）
_EDGE_TYPES = ["data", "parallel", "join", "error"]

#: 表单里给用户看的中文说明（参数键 → 填写提示）
_PARAM_HINTS = {
    "tool": "工具名，例如 echo / http",
    "url": "接口地址，例如 https://example.com/api",
    "prompt": "给用户看的确认话术",
    "ref": "子流程 id（对应 subflows 字典的键）",
    "seconds": "等待秒数，例如 5",
    "ms": "等待毫秒，例如 800",
    "expr": "表达式，例如 '完成' 或 status",
    "var": "变量名",
    "assign": "赋值语句，例如 total = 1",
    "iter": "可迭代表达式，例如 range(1, 5)",
}


def render() -> None:
    state.ensure()

    c.hero(
        "工作流搭建",
        "表单式拼装：加节点、连边、随时看预览。适合「调用接口 → 人工确认 → 并行分支 → 汇合」"
        "这类任务编排，不用管算法层的循环结构。",
        # 编号说明：序号是"在流程里的位置"，不是"第几个页面"。
        # 两条支线并列 —— 流程图：画板 01 → 校正 02 → 执行 03 → 报告 04；
        # 工作流：上传 01 → 搭建 02 → 执行 03 → 报告 04。同一序号出现两次是刻意为之。
        eyebrow="Step 02 · 搭建",
        grad="随时看预览",
        badges=[("domain = workflow", "info"), ("PARALLEL 可多出口", "mute")],
    )

    _ensure_seed()

    left, right = st.columns([1, 1.15], gap="large")

    with left:
        _add_form()
        _node_list()

    with right:
        _preview_and_apply()


# ---------------------------------------------------------------- 种子


def _ensure_seed() -> None:
    """首次进入时塞一个 START，避免用户面对空表单不知道从哪下手。"""
    if not st.session_state.get("builder_nodes"):
        st.session_state["builder_nodes"] = [
            {"id": "start", "kind": "START", "label": "开始", "params": {}, "position": {"x": 0, "y": 160}}
        ]
        st.session_state["builder_edges"] = []


def _next_id(kind: str) -> str:
    """给新节点起一个短 id（``tool_call_2`` / ``parallel_1``）。"""
    base = kind.lower()
    used = {n["id"] for n in st.session_state["builder_nodes"]}
    idx = 1
    while f"{base}_{idx}" in used:
        idx += 1
    return f"{base}_{idx}"


# ---------------------------------------------------------------- 表单


def _add_form() -> None:
    c.section("添加节点", "参数表来自 IR 契约，填错会在添加前就被挡下")

    kinds = [k.value for k in kinds_for(_DOMAIN)]
    labels = {f"{k} · {NODE_META[NodeKind(k)].name_zh}": k for k in kinds}

    # 刻意**不用 st.form**：表单内的控件只在提交时回传，改「节点类型」后
    # 下面的参数输入框不会跟着变 —— 用户会看到 PROCESS 的节点配上 START 的空参数。
    # 用普通控件的好处就是改一处立刻重跑、参数框跟着换。
    with st.container(border=True):
        picked = st.selectbox("节点类型", list(labels), key="builder_kind")
        kind = labels[picked]
        meta = NODE_META[NodeKind(kind)]
        st.caption(meta.description)

        label = st.text_input("显示文字", value=meta.name_zh, key=f"builder_label_{kind}")

        params: dict[str, Any] = {}
        for group in meta.required_params:
            field = " / ".join(group)
            placeholder = _PARAM_HINTS.get(group[0], "")
            raw = st.text_input(
                f"参数：{field}", placeholder=placeholder, key=f"p_{kind}_{group[0]}"
            )
            if raw.strip():
                params[group[0]] = raw.strip()

        st.divider()
        nodes = st.session_state["builder_nodes"]
        options = ["（作为起点，不连入）", *[f"{n['id']} · {n['label']}" for n in nodes]]
        source_label = st.selectbox("从哪个节点连过来", options, key="builder_source")
        edge_type = st.selectbox("边类型", _EDGE_TYPES, key="builder_edge_type")
        join_key = st.text_input(
            "join_key（汇合边必填）", placeholder="g1", key="builder_join_key"
        )

        submitted = st.button("添加到图", type="primary", width="stretch")

    if not submitted:
        return

    # 参数够不够？先自己拦一道，比让 pydantic 抛一串英文强
    if meta.required_params and any(g[0] not in params for g in meta.required_params):
        st.error("这些参数是必填的：" + "、".join(f"`{'/'.join(g)}`" for g in meta.required_params))
        return

    if edge_type == "join" and not join_key.strip():
        st.error("汇合边必须填 join_key（同一组用同一个值），否则执行时无法判定汇合条件。")
        return

    node = {"id": _next_id(kind), "kind": kind, "label": label or meta.name_zh, "params": params}
    st.session_state["builder_nodes"] = [*nodes, node]

    if not source_label.startswith("（"):
        source_id = source_label.split(" · ")[0]
        edge: dict[str, Any] = {"from": source_id, "to": node["id"]}
        if edge_type != "data":
            edge["type"] = edge_type
        if edge_type == "join":
            edge["join_key"] = join_key.strip()
        st.session_state["builder_edges"] = [*st.session_state["builder_edges"], edge]

    st.toast(f"已添加 {node['id']}", icon="➕")
    st.rerun()


def _node_list() -> None:
    nodes = st.session_state["builder_nodes"]
    edges = st.session_state["builder_edges"]

    c.section("当前结构", f"{len(nodes)} 节点 / {len(edges)} 条边")

    lines = [
        f'<div class="s2w-ev ok" style="margin-bottom:5px">'
        f'<span class="s2w-ev-node">{c.esc(n["id"])}</span> '
        f'<span class="s2w-ev-msg">{c.esc(n["label"])} · {c.esc(n["kind"])}</span></div>'
        for n in nodes
    ]
    c.render_html("".join(lines))

    with st.expander("连线明细", expanded=False):
        if not edges:
            st.caption("还没有连线。每个节点都要能从上一步走到，否则执行时会停在孤立节点。")
        else:
            for edge in edges:
                extra = ""
                if edge.get("type"):
                    extra += f" · {edge['type']}"
                if edge.get("join_key"):
                    extra += f" · key={edge['join_key']}"
                st.markdown(f"`{edge['from']}` → `{edge['to']}`{extra}")

    col_undo, col_clear = st.columns(2)
    if col_undo.button("删掉最后一个节点", width="stretch", disabled=len(nodes) <= 1):
        last = nodes[-1]["id"]
        st.session_state["builder_nodes"] = nodes[:-1]
        st.session_state["builder_edges"] = [e for e in edges if e["from"] != last and e["to"] != last]
        st.rerun()
    if col_clear.button("清空重来", width="stretch"):
        st.session_state["builder_nodes"] = []
        st.session_state["builder_edges"] = []
        st.rerun()


# ---------------------------------------------------------------- 预览 / 产出


def _payload() -> dict[str, Any]:
    """把 builder 的节点表拼成 IR payload（位置按顺序自动排，省得用户填坐标）。"""
    nodes = st.session_state["builder_nodes"]
    edges = st.session_state["builder_edges"]

    # 简单分层：没有入边的当第 0 层，其余按"最长前驱路径"推到右边
    depth = {node["id"]: 0 for node in nodes}
    for _ in range(len(nodes)):
        for edge in edges:
            src, dst = edge["from"], edge["to"]
            if src in depth and dst in depth:
                depth[dst] = max(depth[dst], depth[src] + 1)

    buckets: dict[int, int] = {}
    positioned = []
    for node in nodes:
        level = depth.get(node["id"], 0)
        row = buckets.get(level, 0)
        buckets[level] = row + 1
        positioned.append(
            {**node, "position": {"x": level * 240, "y": 100 + row * 120}}
        )

    return {
        "schema_version": "1.0",
        "domain": _DOMAIN.value,
        "name": st.session_state.get("builder_name") or "工作流草稿",
        "nodes": positioned,
        "edges": edges,
        "variables": {},
        "provenance": {"source": "manual", "confidence": 1.0, "needs_review": False},
    }


def _preview_and_apply() -> None:
    payload = _payload()
    name = st.text_input("工作流名称", value=st.session_state.get("builder_name") or "工作流草稿")
    st.session_state["builder_name"] = name
    payload["name"] = name

    draft, errors = parse_graph_soft(payload)

    c.section("预览", "边是算法补的会自动标虚线，这里全是手工连的")
    if draft is not None:
        c.graph_canvas(draft)
    else:
        c.empty_state("暂时画不出来", "结构还有问题，先按下面的提示补完")

    if errors:
        items = "".join(
            f'<div class="s2w-ev err" style="margin-bottom:6px">{c.esc(e)}</div>' for e in errors
        )
        c.render_html(
            '<div class="s2w-section"><span class="s2w-section-title">结构问题</span>'
            f'<span class="s2w-section-desc">{len(errors)} 条</span></div>{items}'
        )
    else:
        st.success("结构合法，可以应用后去执行。", icon="✅")

    col_apply, col_editor = st.columns(2)
    if col_apply.button("应用到项目并去执行 →", type="primary", width="stretch"):
        if draft is None:
            st.error("结构还有错误，先按提示修完。")
        else:
            state.set_graph(draft, origin="builder")
            st.toast("已应用，去执行页看它跑起来", icon="✅")
            state.goto("execution")
    if col_editor.button("转到校正页微调", width="stretch"):
        if draft is None:
            st.error("先让结构合法，才能进校正页。")
        else:
            state.set_graph(draft, origin="builder")
            state.goto("editor")

    with st.expander("查看 JSON", expanded=False):
        st.code(json.dumps(payload, ensure_ascii=False, indent=2), language="json")

