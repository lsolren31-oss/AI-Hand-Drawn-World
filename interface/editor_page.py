"""人工校正页（C4，工作量最大的一页）。

**两种编辑方式，同一份数据**：

| 方式 | 给谁用 | 长什么样 |
|---|---|---|
| 简单（默认） | 画了图、想让图变对的人 | 左图右面板：点图上哪个框，右边就改哪个框 |
| 高级 | 写程序的人 | 节点表 / 边表 / 变量表，直接改 `params` JSON 与 `from`/`to` |

简单模式是"把 IR 藏起来"，不是另一套模型：两边读写 `session_state` 里同一批行，
也走同一个 `_payload` → `parse_graph_soft` → 实时校验。否则"简单模式改出来的图"
和"高级模式改出来的图"迟早不一致。

流程图的 IR 里节点、边、变量各是一张表：

| 表 | 作用 |
|---|---|
| 节点表 | id / kind / label / params（JSON 文本） |
| 边表 | from / to / label / type / join_key / 是否为推断 |
| 变量表 | name / type / default —— 执行页据此生成输入控件 |

**两个刻意的设计选择**：

1. **改表不立刻写回会话里的图**。编辑只影响"草稿 payload"，点「应用修改」才写回。
   否则每敲一个字就重建图、重置执行结果，用户会觉得页面在抽搐。
   但校验是**实时**的 —— 每次都拿草稿跑一遍 ``parse_graph_soft``，
   错了立刻在右栏标出来。
2. **草稿永远存得下**。结构不合法时 ``FlowGraph`` 构造不出来，
   这时走 ``project_store.save_payload`` 存原始 JSON，不让用户丢工作。
"""

from __future__ import annotations

import json
from typing import Any

import pandas as pd
import streamlit as st

from interface import components as c
from interface import graph_edit, simple_editor, state
from ir import parse_graph_soft
from ir.flow_ir import Domain, EdgeType
from ir.registry import kinds_for
from storage import project_store as store

__all__ = ["render"]

#: 边表的可选类型
_EDGE_TYPES = [t.value for t in EdgeType]
#: 分支 label 的合法取值（IR 只认这两个）
_BRANCH_LABELS = {"True", "False"}


def render() -> None:
    state.ensure()
    svc = state.service()
    graph = state.graph()

    # 这一页不放徽章：编辑面板要能挤进首屏，比多两枚标签值钱
    c.hero(
        "人工校正",
        "点图上哪个框，下面就改那一步 —— 它是什么、图上的字、它下一步去哪。",
        eyebrow="Step 02 · 校正",
        grad="哪个框",
    )

    if graph is None:
        c.empty_state("还没有可校正的图", "先到「上传 / 识别」生成一张，或在左上示例图里载入一份")
        if st.button("新建空白流程图", type="primary"):
            _blank(Domain.FLOWCHART)
        return

    _ensure_rows(graph)

    domain = graph.domain if isinstance(graph.domain, Domain) else Domain(graph.domain)
    allowed = [k.value for k in kinds_for(domain)]
    epoch = st.session_state.get("_editor_epoch", 0)

    # 项目名和编辑方式挤一行：这一页的主线是"点图 → 改"，别的都该让位给画布
    head_l, head_r = st.columns([1.3, 1], gap="medium", vertical_alignment="center")
    with head_l:
        how = st.radio(
            "编辑方式",
            ["简单（推荐）", "高级（改表）"],
            horizontal=True,
            label_visibility="collapsed",
            help="简单：在图上点着改；高级：直接改 IR 表格与 JSON",
            key="editor_mode",
        )
    with head_r:
        name = st.text_input(
            "项目名",
            value=st.session_state.get("project_name") or graph.name,
            label_visibility="collapsed",
            placeholder="项目名",
        )
    simple = how.startswith("简单")

    if simple:
        # 画布要占满整行：图本来就宽，挤进"左 2/3"里会横向截断，看着像画坏了。
        # 面板放到画布**下面**一整条 —— 一屏之内：上面看图，下面改。
        canvas_slot = st.container()
        node_df, edge_df, var_df = simple_editor.frames()
    else:
        canvas_slot = None
        left, right = st.columns([1.45, 1], gap="large")
        with left:
            node_df, edge_df, var_df = _editors(graph)

    payload, field_errors = _payload(node_df, edge_df, var_df, graph, name)

    # ---- 校验（纯计算，不碰会话里的图）----
    draft, struct_errors = parse_graph_soft(payload)
    errors = field_errors + struct_errors
    issues = svc.validate(draft) if draft is not None else []

    if simple:
        with canvas_slot:
            _clickable_canvas(draft or graph)
        st.session_state["editor_selected"] = simple_editor.inspector(
            selected=st.session_state.get("editor_selected"),
            allowed_kinds=allowed,
            epoch=epoch,
            total=len(node_df) if node_df is not None else 0,
        )
        _metrics(draft or graph, errors, issues)
        _issues(errors, issues)
        _actions(payload, draft, errors, name)
        with st.expander(f"变量（{len(st.session_state['editor_vars'])} 个，一般不用动）"):
            simple_editor.variables(epoch)
        return

    with right:
        _metrics(draft or graph, errors, issues)
        _issues(errors, issues)

    with left:
        _actions(payload, draft, errors, name)

    _preview_canvas(draft or graph, node_df)


# ---------------------------------------------------------------- 表格


def _ensure_rows(graph) -> None:
    """首次进入 / 换图时把图铺进表格。

    只在"图本身变了"时重铺，所以编辑过程中表格不会被覆盖。
    """
    signature = f"{graph.name}|{len(graph.nodes)}|{len(graph.edges)}"
    if st.session_state.get("_editor_signature") == signature and st.session_state.get(
        "editor_nodes"
    ):
        return

    st.session_state["editor_nodes"] = [
        {
            "id": node.id,
            "kind": node.kind.value,
            "label": node.label,
            "params": json.dumps(node.params, ensure_ascii=False) if node.params else "",
        }
        for node in graph.nodes
    ]
    st.session_state["editor_edges"] = [
        {
            "from": edge.from_,
            "to": edge.to,
            "label": edge.label or "",
            "type": edge.type.value,
            "join_key": edge.join_key or "",
            "inferred": bool(getattr(edge, "inferred", None)),
        }
        for edge in graph.edges
    ]
    st.session_state["editor_vars"] = [
        {
            "name": key,
            "type": (spec or {}).get("type", "int") if isinstance(spec, dict) else "int",
            "default": _dump_default((spec or {}).get("default") if isinstance(spec, dict) else spec),
        }
        for key, spec in graph.variables.items()
    ]
    st.session_state["_editor_signature"] = signature
    st.session_state["_editor_epoch"] = st.session_state.get("_editor_epoch", 0) + 1


def _editors(graph) -> tuple[pd.DataFrame, pd.DataFrame, pd.DataFrame]:
    """渲染三张表并返回编辑结果。"""
    epoch = st.session_state.get("_editor_epoch", 0)
    domain = graph.domain if isinstance(graph.domain, Domain) else Domain(graph.domain)

    tab_nodes, tab_edges, tab_vars = st.tabs(["节点表", "边表", "变量表"])

    with tab_nodes:
        st.caption("id 不能含空格；params 是 JSON；判断 / 循环节点必须连两条带 True / False 的出边")
        node_df = st.data_editor(
            pd.DataFrame(st.session_state["editor_nodes"]),
            num_rows="dynamic",
            width="stretch",
            height=316,
            key=f"nodes_editor_{epoch}",
            column_config={
                "id": st.column_config.TextColumn("id", required=True, width="small"),
                "kind": st.column_config.SelectboxColumn(
                    "类型", options=[k.value for k in kinds_for(domain)], required=True
                ),
                "label": st.column_config.TextColumn("显示文字", width="medium"),
                "params": st.column_config.TextColumn(
                    "params (JSON)", width="large", help='例如 {"expr": "n % 2 == 0"}'
                ),
            },
        )

    with tab_edges:
        st.caption("分支边：label 填 True / False，type 自动纠正为 conditional；汇合边必须填 join_key")
        edge_df = st.data_editor(
            pd.DataFrame(st.session_state["editor_edges"]),
            num_rows="dynamic",
            width="stretch",
            height=316,
            key=f"edges_editor_{epoch}",
            column_config={
                "from": st.column_config.TextColumn("from", width="small"),
                "to": st.column_config.TextColumn("to", width="small"),
                "label": st.column_config.TextColumn("label", width="small", help="True / False"),
                "type": st.column_config.SelectboxColumn("type", options=_EDGE_TYPES),
                "join_key": st.column_config.TextColumn("join_key", width="small"),
                "inferred": st.column_config.CheckboxColumn(
                    "推断", help="算法猜出来的边，勾上会在图上用虚线显示"
                ),
            },
        )

    with tab_vars:
        st.caption("声明式变量：执行页会按 type 自动生成输入控件（int → 数字框，str → 文本框）")
        var_df = st.data_editor(
            pd.DataFrame(st.session_state["editor_vars"]),
            num_rows="dynamic",
            width="stretch",
            height=200,
            key=f"vars_editor_{epoch}",
            column_config={
                "name": st.column_config.TextColumn("变量名", width="small"),
                "type": st.column_config.SelectboxColumn(
                    "类型", options=["int", "float", "str", "bool"]
                ),
                "default": st.column_config.TextColumn("默认值", width="small"),
            },
        )

    return node_df, edge_df, var_df


# ---------------------------------------------------------------- 草稿 → payload


def _payload(
    node_df: Any,
    edge_df: Any,
    var_df: Any,
    graph,
    name: str,
) -> tuple[dict[str, Any], list[str]]:
    """把三张表拼回 IR payload，返回 (payload, 字段级错误)。

    位置信息从原图继承（表格里不让人手填坐标），新节点自动排到最右侧，
    这样加节点不会全叠在原点。
    """
    errors: list[str] = []
    positions = {n.id: dict(n.position) for n in graph.nodes}
    max_x = max((p.get("x", 0.0) for p in positions.values()), default=0.0)
    max_y = max((p.get("y", 0.0) for p in positions.values()), default=0.0)

    nodes: list[dict[str, Any]] = []
    seen: set[str] = set()
    for row in c.clean_records(node_df):
        node_id = c.safe_node_id(str(row.get("id", "")), fallback=f"n{len(nodes) + 1}")
        if node_id in seen:
            errors.append(f"[字段] nodes: 节点 id {node_id!r} 重复，已跳过第二条")
            continue
        seen.add(node_id)

        params, param_error = c.parse_json_cell(row.get("params"))
        if param_error:
            errors.append(f"[字段] nodes.{node_id}.params: {param_error}")

        node: dict[str, Any] = {
            "id": node_id,
            "kind": str(row.get("kind") or "PROCESS"),
            "label": str(row.get("label") or ""),
            "params": params,
        }
        if node_id in positions:
            node["position"] = positions[node_id]
        else:
            max_x += 190
            node["position"] = {"x": max_x, "y": max_y / 2 or 140}
        nodes.append(node)

    edges: list[dict[str, Any]] = []
    for row in c.clean_records(edge_df):
        src = c.safe_node_id(str(row.get("from", "")), fallback="")
        dst = c.safe_node_id(str(row.get("to", "")), fallback="")
        if not src or not dst:
            continue  # 空行（用户点了"+"但还没填）
        edge: dict[str, Any] = {"from": src, "to": dst}

        label = str(row.get("label") or "").strip()
        edge_type = str(row.get("type") or "data")
        if label in _BRANCH_LABELS:
            edge["label"] = label
            # 用户填了 True/False 但忘了改 type，是最常见的失误：机械纠正，别让人罚站
            edge_type = "conditional"
        elif label:
            edge["label"] = label
        if edge_type and edge_type != "data":
            edge["type"] = edge_type

        join_key = str(row.get("join_key") or "").strip()
        if join_key:
            edge["join_key"] = join_key
        if row.get("inferred"):
            edge["inferred"] = True
        edges.append(edge)

    variables: dict[str, Any] = {}
    for row in c.clean_records(var_df):
        var_name = str(row.get("name") or "").strip()
        if not var_name:
            continue
        variables[var_name] = {
            "type": str(row.get("type") or "int"),
            "default": _parse_scalar(row.get("default")),
        }

    payload = {
        "schema_version": "1.0",
        "domain": graph.domain.value if isinstance(graph.domain, Domain) else str(graph.domain),
        "name": (name or graph.name).strip() or "untitled",
        "nodes": nodes,
        "edges": edges,
        "variables": variables,
        "provenance": graph.provenance.model_dump(mode="json"),
    }
    return payload, errors


def _dump_default(value: Any) -> str:
    """默认值 → 表格里的展示文本（字符串不加引号，数字原样）。"""
    if value is None:
        return ""
    if isinstance(value, str):
        return value
    return json.dumps(value, ensure_ascii=False)


def _parse_scalar(raw: Any) -> Any:
    """表格里的默认值文本 → Python 值。``5`` → int，``abc`` → "abc"，``true`` → True。"""
    if raw is None:
        return None
    if not isinstance(raw, str):
        return raw
    text = raw.strip()
    if not text:
        return None
    try:
        return json.loads(text)
    except ValueError:
        return text


# ---------------------------------------------------------------- 右栏


def _focus_id(node_df) -> str | None:
    """右栏的"聚焦节点"下拉，返回要高亮的节点 id。

    下拉里显示节点上写的字，不显示 id —— 简单模式已经把所有 id 藏起来了，
    这里露一个 ``n3`` 等于前功尽弃。
    """
    rows_clean = c.clean_records(node_df)
    options = simple_editor.node_options(rows_clean)
    text_to_id = {text: node_id for node_id, text in options.items()}
    focus = st.selectbox("聚焦节点", ["（不聚焦）", *text_to_id], key="editor_focus")
    return None if focus.startswith("（") else text_to_id[focus]


def _metrics(graph, errors: list[str], issues) -> None:
    """右栏最上面那排数字：改一处就重算，扫一眼就知道还剩几处不通。"""
    c.section("体检", "指标实时算")

    error_count = len(errors)
    warn_count = sum(1 for i in issues if i.severity == "warning")
    hard_count = sum(1 for i in issues if i.severity == "error") + error_count

    c.metrics(
        [
            {"label": "节点", "value": len(graph.nodes)},
            {"label": "连线", "value": len(graph.edges)},
            {
                "label": "结构错误",
                "value": error_count,
                "tone": "err" if error_count else "ok",
                "hint": "Sxxx · 保存/执行前必须清零",
            },
            {
                "label": "逻辑问题",
                "value": hard_count + warn_count,
                "tone": "warn" if (hard_count + warn_count) else "ok",
                "hint": "Exxx · 不阻止保存",
            },
        ]
    )


def _issues(errors: list[str], issues) -> None:
    """问题清单：一条都不折叠（折叠起来等于没报）。"""
    if errors:
        _issue_block("结构错误（Sxxx）", errors, "err")
    if issues:
        rows = [
            f"[{i.code}] {i.node_id or '图级'} — {i.message}"
            + (f"　→ {i.suggestion}" if i.suggestion else "")
            for i in issues
        ]
        _issue_block("逻辑诊断（Exxx）", rows, "warn")
    if not errors and not issues:
        st.success("结构合法、逻辑没问题，可以保存或去执行了。", icon="✅")


def _clickable_canvas(graph) -> None:
    """简单模式的画布：点一下选中那一步，选中的框发光。

    点击回传的是节点 id，存在 ``session_state["editor_selected"]``。选中项变了就
    ``st.rerun()`` 一次 —— 图是用"上一轮的选中项"画的，不重跑一次高亮环跟不上手指。
    """
    node_ids = {node.id for node in graph.nodes}
    selected = st.session_state.get("editor_selected")
    if selected not in node_ids:
        selected = None
        st.session_state["editor_selected"] = None

    # 图比容器宽时明说一句：右半截被切掉的样子像"画坏了"，其实是能拖的
    wide = c.natural_width(graph) > 900
    if wide:
        st.caption("↔ 图比较宽，可以左右拖动看完整")

    # 画布最多 300px 高：再高就把下面的编辑面板顶出屏幕，点完还得滚一下才看得见
    height = min(300, max(120, round(c.natural_height(graph))) + (34 if wide else 0))
    picked = graph_edit.canvas(
        graph_edit.svg_for_canvas(graph, selected), key="editor_canvas", height=height
    )
    chosen = graph_edit.selected_node(picked, selected, node_ids)
    if chosen != selected:
        st.session_state["editor_selected"] = chosen
        st.rerun()


def _preview_canvas(graph, node_df) -> None:
    """整行宽的流程图预览 + 聚焦节点下拉（选中的节点会在图上发光）。"""
    head, pick = st.columns([2.4, 1], gap="large")
    with head:
        c.section("实时预览", "表格每改一处，这张图立刻重画")
    with pick:
        focus = _focus_id(node_df)
    c.graph_canvas(graph, highlight=focus)


def _issue_block(title: str, rows: list[str], tone: str) -> None:
    """问题清单。用 HTML 而不是 st.error，一次能看全，不会被折叠。"""
    items = "".join(
        f'<div class="s2w-ev {"err" if tone == "err" else "warn"}" '
        f'style="margin-bottom:6px">{c.esc(row)}</div>'
        for row in rows
    )
    c.render_html(f'<div class="s2w-section"><span class="s2w-section-title">{c.esc(title)}</span>'
                  f'<span class="s2w-section-desc">{len(rows)} 条</span></div>'
                  f"{items}")


# ---------------------------------------------------------------- 动作


def _actions(payload: dict[str, Any], draft, errors: list[str], name: str) -> None:
    """底部操作条：应用 / 保存 / 导出 / 跳转。"""
    st.divider()
    col_apply, col_save, col_export, col_run = st.columns([1, 1, 1, 1])

    with col_apply:
        if st.button("应用修改", type="primary", width="stretch"):
            if draft is None:
                st.error("还有字段级错误，先按右栏提示改完再应用。")
            else:
                state.set_graph(draft, origin="manual")
                st.session_state["project_name"] = name
                st.toast(f"已应用：{len(draft.nodes)} 节点 / {len(draft.edges)} 边", icon="✅")
                st.rerun()

    with col_save:
        if st.button("保存为项目", width="stretch"):
            # 结构不合法也要能存：走宽松通道，绝不丢用户的工作
            try:
                if draft is not None:
                    project_id = state.service().save_project(draft, name)
                else:
                    project_id = store.save_payload(payload, name)
            except Exception as exc:  # noqa: BLE001 - 存档失败要说清原因
                st.error(f"保存失败：{exc}")
            else:
                st.session_state["project_id"] = project_id
                st.session_state["project_name"] = name
                st.toast(f"已保存，id={project_id}", icon="💾")
                st.rerun()

    with col_export:
        st.download_button(
            "导出 .flow.json",
            data=json.dumps(payload, ensure_ascii=False, indent=2),
            file_name=f"{c.ascii_slug(name)}.flow.json",
            mime="application/json",
            width="stretch",
        )

    with col_run:
        if st.button("去执行 →", width="stretch"):
            if errors:
                st.warning("结构还有错误，执行页会被引擎拒绝。建议先清零。")
            state.goto("execution")

    st.caption(
        f"草稿状态：{len(payload['nodes'])} 节点 / {len(payload['edges'])} 边 · "
        f"{'结构合法' if not errors else f'{len(errors)} 个结构问题'}"
    )


def _blank(domain: Domain) -> None:
    """空图骨架（校正页的兜底入口）。"""
    from ir.flow_ir import parse_graph  # noqa: PLC0415

    state.set_graph(
        parse_graph(
            {
                "schema_version": "1.0",
                "domain": domain.value,
                "name": "空白图",
                "nodes": [
                    {"id": "start", "kind": "START", "label": "开始", "position": {"x": 0, "y": 120}},
                    {"id": "end", "kind": "END", "label": "结束", "position": {"x": 260, "y": 120}},
                ],
                "edges": [],
                "variables": {},
                "provenance": {"source": "manual", "confidence": 1.0, "needs_review": False},
            }
        ),
        origin="manual",
    )
    st.rerun()
