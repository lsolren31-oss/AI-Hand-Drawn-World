"""人工校正页（C4，工作量最大的一页）。

**在图上直接改**：左边是画布，点哪个框，下面那一条就变成那一步的设置
（它是什么 / 图上的字 / 具体做什么 / 下一步去哪）。没有一长串表格，没有 JSON，
一次只出现一个节点的控件。

"把 IR 藏起来"不是另一套模型：面板读写 `session_state` 里同一批行
（``editor_nodes`` / ``editor_edges`` / ``editor_vars``），也走同一个
``_payload`` → ``parse_graph_soft`` → 实时校验。

**两个刻意的设计选择**：

1. **改表不立刻写回会话里的图**。编辑只影响"草稿 payload"，点「应用修改」才写回。
   否则每敲一个字就重建图、重置执行结果，用户会觉得页面在抽搐。
   但校验是**实时**的 —— 每次都拿草稿跑一遍 ``parse_graph_soft``，
   错了立刻标出来。
2. **草稿永远存得下**。结构不合法时 ``FlowGraph`` 构造不出来，
   这时走 ``project_store.save_payload`` 存原始 JSON，不让用户丢工作。
"""

from __future__ import annotations

import json
from typing import Any

import streamlit as st

from interface import components as c
from interface import graph_edit, simple_editor, state
from ir import parse_graph_soft
from ir.flow_ir import Domain
from ir.registry import kinds_for
from storage import project_store as store

__all__ = ["render"]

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

    name = st.text_input(
        "项目名",
        value=st.session_state.get("project_name") or graph.name,
        label_visibility="collapsed",
        placeholder="项目名",
    )

    # 画布占满整行：图本来就宽，挤进左 2/3 里会横向截断，看着像画坏了。
    canvas_slot = st.container()
    node_df, edge_df, var_df = simple_editor.frames()

    payload, field_errors = _payload(node_df, edge_df, var_df, graph, name)

    # ---- 校验（纯计算，不碰会话里的图）----
    draft, struct_errors = parse_graph_soft(payload)
    errors = field_errors + struct_errors
    issues = svc.validate(draft) if draft is not None else []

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


def _metrics(graph, errors: list[str], issues) -> None:
    """那排数字：改一处就重算，扫一眼就知道还剩几处不通。"""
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
