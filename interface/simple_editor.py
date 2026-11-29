"""人工校正的**简单模式**：在图上点一下，右边改那一步。

## 为什么不再是"一长串表格"

前两版都还是"一串控件"：三张 IR 表 → 一行一个步骤的列表。列表能改，但读的人
得先在脑子里把"第 5 行"和"图上那个框"对上，11 步的图光对齐就要看半天。
用户的原话是"太多了，很多人都不愿意去看了"，并指了一个节点式编辑器的截图 ——
左边画布，点哪个框，右边改哪个框。

所以这一版只剩两半：

| 位置 | 内容 |
|---|---|
| 左（画布） | 可点的流程图，点一下选中，选中的框发光 |
| 右（面板） | 选中那一步的类型 / 图上写的字 / 具体做什么 / 它下一步去哪 |

## 实现约定

- 行数据仍在 `session_state["editor_nodes"|"editor_edges"|"editor_vars"]` 里，
  和高级模式**同一份**，也走同一个 `_payload` → `parse_graph_soft`。
- 选中项存 `session_state["editor_selected"]`：点击回传、删除节点、换图时都要管它。
- 面板只画**一个**节点的控件，所以永远长不过一屏 —— 这是"精简"的来源，
  不是把字变小。
"""

from __future__ import annotations

import json
import re
from typing import Any

import pandas as pd
import streamlit as st

from engines.expression import (
    AssignmentError,
    ExpressionError,
    validate_assignment,
    validate_expression,
)
from engines.statement_parser import is_placeholder_assign
from interface import components as c

__all__ = ["frames", "inspector", "node_options", "variables"]

#: 类型 → 人话。**要短**：面板只有三百来像素，长句会被截成"开始（流程从…"。
#: 语义交给下面那格（"判断什么？如 S == 0"），类型名只负责认得出是哪种。
#: 必须覆盖 ``ir.registry.kinds_for()`` 两个域里的每一种，漏了哪种，那种节点的
#: 下拉里就只剩 ``TOOL_CALL`` 这样的原文（``test_simple_editor`` 有断言锁着）。
_KIND_CN: dict[str, str] = {
    "START": "开始",
    "END": "结束",
    "CONDITION": "判断",
    "PROCESS": "做一件事",
    "INPUT": "要一个值",
    "OUTPUT": "给个结果",
    "WHILE": "循环·看条件",
    "FOR": "循环·数次数",
    # 以下是 workflow 域的节点：校正页对两种域都开放，所以也得给人话
    "SUBFLOW": "子流程",
    "PARALLEL": "同时开始",
    "JOIN": "等齐了再走",
    "TOOL_CALL": "调工具",
    "HUMAN": "等人处理",
    "WAIT": "等一会儿",
    "TRY": "试着做",
    # 旧 payload 里用过 TOOL 这个名字，留着只为显示不露英文
    "TOOL": "调工具",
}

#: 类型 → 参数键。判断用 expr，处理用 assign，输入要变量名，输出要打印什么。
_PARAM_KEY: dict[str, str] = {
    "CONDITION": "expr",
    "WHILE": "cond",
    "PROCESS": "assign",
    "INPUT": "var",
    "OUTPUT": "expr",
    "FOR": "iter",
}

#: 没有"一句实现"可填的类型 —— 它们靠连线和位置表达意思
_NO_PARAM_KINDS = frozenset({"START", "END", "JOIN", "PARALLEL"})

#: 参数键 → (字段名, 可照抄的示例)。字段名只在无障碍/测试里出现，视觉上用灰字。
_HINTS: dict[str, tuple[str, str]] = {
    "PROCESS": ("这一步做什么（左=被改的值，右=算式）", "方案 = 1    或    总数 = 总数 + n"),
    "CONDITION": ("判断什么（能回答是/否的式子）", "S == 0    或    n % 2 == 0"),
    "WHILE": ("什么时候继续循环", "i < n"),
    "INPUT": ("要问用户哪个值", "n"),
    "OUTPUT": ("给出什么（要给一个值）", "面积    或    '算完了'"),
    "FOR": ("循环遍历什么", "range(n)"),
}

#: 输入框里那句灰字：**问题 + 例子**。空着时才看得见 —— 正好是最需要提示的那一刻。
_PLACEHOLDERS: dict[str, str] = {
    "PROCESS": "做什么？如 方案 = 1",
    "CONDITION": "判断什么？如 S == 0",
    "WHILE": "循环到什么时候？如 i < n",
    "INPUT": "问用户哪个值？如 n",
    "OUTPUT": "给出什么？如 面积",
    "FOR": "循环什么？如 range(n)",
}

#: 分支边的人话 → IR 里的 label（IR 只认 True/False，用户只认是/否）
_BRANCH_CN = {"（不分支）": "", "是": "True", "否": "False"}
_BRANCH_BACK = {v: k for k, v in _BRANCH_CN.items()}

#: 判断里那个"一个等号"的 `=`（排除 `==`、`<=`、`>=`、`!=`）。
#: 这是不懂编程的人最常犯的错：心里想的是"等于"，手上写的是赋值。
_SINGLE_EQ_RE = re.compile(r"(?<![<>=!])=(?!=)")


# ---------------------------------------------------------------- params ↔ 人话


def _impl_of(row: dict[str, Any]) -> tuple[str, str]:
    """从 params(JSON 字符串) 里取出"实现"那一段，返回 (参数键, 文本)。"""
    raw = row.get("params") or ""
    if isinstance(raw, dict):
        params = raw
    elif isinstance(raw, str) and raw.strip():
        try:
            params = json.loads(raw)
        except ValueError:
            return "", ""
    else:
        return "", ""
    if not isinstance(params, dict):
        return "", ""
    for key in ("assign", "code", "expr", "cond", "var", "iter", "value"):
        if key in params:
            return key, str(params[key])
    return "", ""


def _set_impl(row: dict[str, Any], kind: str, text: str) -> None:
    """把用户填的实现写回 params(JSON)；留空就清掉。"""
    key = _PARAM_KEY.get(kind)
    body = (text or "").strip()
    existing: dict[str, Any] = {}
    raw = row.get("params") or ""
    if isinstance(raw, str) and raw.strip():
        try:
            parsed = json.loads(raw)
            if isinstance(parsed, dict):
                existing = parsed
        except ValueError:
            existing = {}
    if not key or not body:
        row["params"] = ""
        return
    for legacy in ("assign", "code", "expr", "cond", "var", "iter", "value"):
        existing.pop(legacy, None)
    existing[key] = body
    row["params"] = json.dumps(existing, ensure_ascii=False)


def _explain(kind: str, text: str) -> str | None:
    """把技术校验翻成"该怎么写"。合规返回 None。"""
    body = (text or "").strip()
    if kind in ("CONDITION", "WHILE", "FOR", "OUTPUT"):
        if kind in ("CONDITION", "WHILE") and _SINGLE_EQ_RE.search(body):
            # 直接给出改好的写法，别让人自己数等号
            fixed = _SINGLE_EQ_RE.sub("==", body)
            return f"要比大小 / 判断相等得写两个等号：`{fixed}`。一个 `=` 的意思是「把右边装进左边」。"
        try:
            validate_expression(body)
        except ExpressionError:
            return f"这不是一个能算的式子，比如写 `S == 0`；现在是「{body}」。"
        return None
    if kind == "INPUT":
        if not body.replace("_", "").isalnum():
            return f"变量名只能是字母、数字、下划线，「{body}」不行。"
        return None
    if kind == "PROCESS":
        try:
            validate_assignment(body)
        except AssignmentError:
            return f"这行读不懂，要写成「变量 = 算式」，比如 `方案 = 1`；现在是「{body}」。"
        return None
    return None


def node_options(nodes: list[dict[str, Any]]) -> dict[str, str]:
    """下拉里显示的文字：只用节点上写的字，重名的补个序号。

    显示 id（"开始 · start"）等于让人现场记编号 —— 而这张表的读者是
    "画了图、想让图变对的人"，他脑子里只有"第二步""那个输出的框"。
    """
    seen: dict[str, int] = {}
    options: dict[str, str] = {}
    for row in nodes:
        if not row.get("id"):
            continue  # 表里点了"+"还没填 id 的空行
        text = str(row.get("label") or "").strip() or "（没写字）"
        seen[text] = seen.get(text, 0) + 1
        options[str(row["id"])] = text if seen[text] == 1 else f"{text}（第 {seen[text]} 个）"
    return options


# ---------------------------------------------------------------- 面板


def _rows() -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    return st.session_state["editor_nodes"], st.session_state["editor_edges"]


def _find(nodes: list[dict[str, Any]], node_id: str | None) -> dict[str, Any] | None:
    if not node_id:
        return None
    return next((row for row in nodes if str(row.get("id")) == node_id), None)


def _drop_node(node_id: str) -> None:
    """删一个步骤：连在它两头的线一起删（留着就是悬空边，结构校验必报）。"""
    nodes, edges = _rows()
    nodes[:] = [row for row in nodes if str(row.get("id")) != node_id]
    edges[:] = [
        edge for edge in edges if node_id not in (str(edge.get("from")), str(edge.get("to")))
    ]
    st.session_state["editor_selected"] = None


def _add_node(allowed: list[str]) -> str:
    """加一个步骤：给个不撞车的 id，直接选中它，光标就能落在面板里。"""
    nodes, _ = _rows()
    used = {str(row.get("id")) for row in nodes}
    n = 1
    while f"n{n}" in used:
        n += 1
    node_id = f"n{n}"
    kind = "PROCESS" if "PROCESS" in allowed else allowed[0]
    nodes.append({"id": node_id, "kind": kind, "label": "", "params": ""})
    st.session_state["editor_selected"] = node_id
    return node_id


def _impl_field(row: dict[str, Any], kind: str, epoch: int, key: str, host) -> None:
    """"具体做什么"那一格 + 当场校验。没毛病时**一个字都不多显示**。"""
    hint, example = _HINTS[kind]
    field_key = _PARAM_KEY.get(kind, "")
    current_key, text = _impl_of(row)
    shown = text if current_key == field_key else ""

    value = host.text_input(
        hint,
        value=shown,
        key=f"{key}_impl_{field_key}",
        placeholder=_PLACEHOLDERS.get(kind, ""),
        label_visibility="collapsed",
    )
    if value != shown:
        _set_impl(row, kind, value)

    if is_placeholder_assign(value) and kind == "PROCESS":
        st.caption("⚠ 还是原文，不是能跑的代码：改成 `方案 = 1` 这种")
    elif value.strip():
        problem = _explain(kind, value)
        if problem:
            st.caption(f"✏ {problem}")
    else:
        st.caption(f"例：{example}")


def _outgoing_edges(node_id: str, options: dict[str, str], epoch: int) -> None:
    """这一步之后去哪：一条出边一行，选目标 + 选是/否。不出现 id。"""
    nodes, edges = _rows()
    mine = [i for i, edge in enumerate(edges) if str(edge.get("from")) == node_id]
    ids = list(options)

    # 表头与边行用同一套列宽，"＋" 跟每行的 ✕ 对齐，不再孤零零浮在中间
    head = st.columns([2.2, 0.9, 0.3], vertical_alignment="center")
    head[0].markdown("**下一步去哪**")
    if head[2].button("＋", key=f"insp_add_edge_{epoch}", help="加一个出口"):
        options_other = [x for x in ids if x != node_id] or ids
        edges.append(
            {
                "from": node_id,
                "to": options_other[0],
                "label": "",
                "type": "data",
                "join_key": "",
                "inferred": False,
            }
        )
        st.rerun()

    if not mine:
        st.caption("还没有出口 —— 流程走到这一步就断了。")

    dropped = None
    for i in mine:
        edge = edges[i]
        cols = st.columns([2.2, 0.9, 0.3], vertical_alignment="center")
        dst = cols[0].selectbox(
            f"去{i}",
            ids,
            index=ids.index(str(edge.get("to"))) if str(edge.get("to")) in ids else 0,
            key=f"insp_to_{i}_{epoch}",
            format_func=lambda x: options.get(x, x),
            label_visibility="collapsed",
        )
        current_cn = _BRANCH_BACK.get(str(edge.get("label") or ""), "（不分支）")
        label_cn = cols[1].selectbox(
            f"分支{i}",
            list(_BRANCH_CN),
            index=list(_BRANCH_CN).index(current_cn),
            key=f"insp_label_{i}_{epoch}",
            label_visibility="collapsed",
        )
        if cols[2].button("✕", key=f"insp_del_{i}_{epoch}", help="删掉这条连线"):
            dropped = i

        edge["to"] = dst
        edge["label"] = _BRANCH_CN[label_cn]
        # 清成不分支时 type 也要退回去，否则结构校验会说它标签非法
        edge["type"] = "conditional" if edge["label"] else "data"

    if dropped is not None:
        edges.pop(dropped)
        st.rerun()


def inspector(
    *,
    selected: str | None,
    allowed_kinds: list[str],
    epoch: int,
    total: int,
) -> str | None:
    """改选中的那一步。返回（可能被改过的）选中 id。

    一整条横着放：类型 / 图上写的字 / 具体做什么 / 删除，下面一行是"下一步去哪"。
    一屏就能改完，不用滚 —— 这是"精简"的全部意义。
    """
    nodes, _ = _rows()
    row = _find(nodes, selected)

    if row is None:
        c.empty_state("点图上的框", "选中哪一步，这里就出现那一步的设置；改完立刻反映到图上。")
        if st.button("＋ 加一个步骤", key=f"insp_add_node_{epoch}"):
            _add_node(allowed_kinds)
            st.rerun()
        st.session_state["editor_selected"] = None
        return None

    node_id = str(row["id"])
    kind = str(row.get("kind") or "PROCESS")
    if kind not in allowed_kinds:
        kind = "PROCESS" if "PROCESS" in allowed_kinds else allowed_kinds[0]

    index = nodes.index(row) + 1

    with st.container(border=True):
        # 头部一行：第几步 + 删除，和下面控件同一张卡里，别让"删除"单独飘在外面
        head = st.columns([3, 1], vertical_alignment="center")
        head[0].markdown(f"**第 {index} 步 · 共 {total} 步**")
        if head[1].button("删除", key=f"insp_del_node_{epoch}", help="删掉这一步和它两头的连线"):
            _drop_node(node_id)
            st.rerun()

        # 类型窄、实现宽；中间"图上写的字"给足一点，别和类型一样窄
        cols = st.columns([0.85, 1.5, 2.4], vertical_alignment="center")

        chosen = cols[0].selectbox(
            "类型",
            allowed_kinds,
            index=allowed_kinds.index(kind),
            key=f"insp_kind_{node_id}_{epoch}",
            format_func=lambda k: _KIND_CN.get(k, k),
            label_visibility="collapsed",
        )
        label = cols[1].text_input(
            "图上写的字",
            value=str(row.get("label") or ""),
            key=f"insp_label_{node_id}_{epoch}",
            placeholder="照抄框里的字",
            label_visibility="collapsed",
        )
        row["label"] = label

        if chosen != kind:
            # 换了类型，原来那格参数的含义也变了（expr ↔ assign），清掉免得串味
            row["kind"] = chosen
            row["params"] = ""
            kind = chosen
            st.rerun()

        if kind in _HINTS:
            _impl_field(row, kind, epoch, f"insp_{node_id}", cols[2])
        elif kind not in _NO_PARAM_KINDS:
            cols[2].caption("（这类节点在「参数(JSON)」列里填）")

        _outgoing_edges(node_id, node_options(nodes), epoch)

    return node_id


def variables(epoch: int) -> None:
    """变量表：名字 / 类型 / 初始值（折叠起来，一般人不用动）。"""
    st.session_state["editor_vars"] = st.data_editor(
        pd.DataFrame(st.session_state["editor_vars"]),
        num_rows="dynamic",
        width="stretch",
        hide_index=True,
        key=f"simple_vars_{epoch}",
        column_config={
            "name": st.column_config.TextColumn("变量名", width="small"),
            "type": st.column_config.SelectboxColumn("类型", options=["int", "float", "str", "bool"]),
            "default": st.column_config.TextColumn("初始值", width="small"),
        },
    ).to_dict("records")


def frames() -> tuple[pd.DataFrame, pd.DataFrame, pd.DataFrame]:
    """把行数据包成与高级模式同形的 DataFrame，交给 `_payload`。"""
    return (
        pd.DataFrame(st.session_state["editor_nodes"]),
        pd.DataFrame(st.session_state["editor_edges"]),
        pd.DataFrame(st.session_state["editor_vars"]),
    )
