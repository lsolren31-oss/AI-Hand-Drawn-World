"""人工校正的**简单模式**：卡片 + 下拉，不出现 id / JSON / True-False。

## 为什么需要这一页

原来的校正页把 IR 直接摊开：`params (JSON)`、`from` / `to`、`label` 填 `True`/`False`。
对写程序的人是效率工具，对"画了一张图、想让它是对的"的人是一道墙——
他看到的是一格 `{"assign": "step2 = '得到一个方案'"}`，既不知道该改成什么，
也不知道改错了会怎样。

简单模式只回答用户脑子里的三个问题：

1. **这一步是干什么的**：开始 / 结束 / 判断 / 做一件事 / 输入 / 输出；
2. **具体做什么**：一句人话 + 一个能照抄的示例，写错了当场说"要写成 `变量 = 表达式`"；
3. **它下一步去哪**：下拉选"从哪一步 → 到哪一步"，分叉就选"是 / 否"，不用记 id。

## 实现约定

- 三份行数据仍在 `session_state["editor_nodes"|"editor_edges"|"editor_vars"]` 里，
  和高级模式**同一份**。简单模式只是它们的前端，切过去内容一样。
- 改完照样走 `editor_page._payload` → `parse_graph_soft` → 实时校验，
  两条路的下游完全一致（否则"简单模式改出来的图"和"高级模式改出来的图"会不一致）。
- 所有控件键带 epoch：换图时 `_ensure_rows` 会 +1，避免旧控件的值串到新图上。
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

__all__ = ["frames", "node_options", "render"]

#: 类型 → 人话。**要短**：这栏只有一百多像素，放长句会被截成"开始（流程从…"。
#: 语义交给右边那格（"判断什么？如 S == 0"），类型名只负责认得出是哪种。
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

#: (显示用的字段名, 可照抄的示例)。字段名只在无障碍/测试里出现，视觉上用表头。
_HINTS: dict[str, tuple[str, str]] = {
    "PROCESS": ("这一步做什么（左=被改的值，右=算式）", "方案 = 1    或    总数 = 总数 + n"),
    "CONDITION": ("判断什么（能回答是/否的式子）", "S == 0    或    n % 2 == 0"),
    "WHILE": ("什么时候继续循环", "i < n"),
    "INPUT": ("要问用户哪个值", "n"),
    "OUTPUT": ("给出什么（要给一个值）", "面积    或    '算完了'"),
    "FOR": ("循环遍历什么", "range(n)"),
}

#: 输入框里那句灰字：**问题 + 例子**。因为标签是隐藏的，这行字要一次说清。
#: 空着的时候才看得见 —— 正好是最需要提示的那一刻。
_PLACEHOLDERS: dict[str, str] = {
    "PROCESS": "做什么？如 方案 = 1",
    "CONDITION": "判断什么？如 S == 0",
    "WHILE": "循环到什么时候？如 i < n",
    "INPUT": "问用户哪个值？如 n",
    "OUTPUT": "给出什么？如 面积",
    "FOR": "循环什么？如 range(n)",
}

#: 一行四列：类型 / 图上写的字 / 具体做什么 / 删
_WIDTHS = [1.15, 1.4, 2.0, 0.28]

#: 分支边的人话 → IR 里的 label（IR 只认 True/False，用户只认是/否）
_BRANCH_CN = {"（普通连线）": "", "是": "True", "否": "False"}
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


# ---------------------------------------------------------------- 节点行


def _header() -> None:
    """表头：字段名只说一次，别在每一步的卡片上重复。

    这一行是"精简"的关键 —— 原来每张卡片都要自带三行说明（标签、示例、
    内部编号），11 步的图能拉出三屏。把名字提到表头，一步就只剩一行。
    """
    cols = st.columns(_WIDTHS, vertical_alignment="bottom")
    for col, text in zip(cols, ("类型", "图上写的字", "具体做什么"), strict=False):
        col.caption(text)


def _node_card(row: dict[str, Any], index: int, epoch: int, allowed: list[str]) -> bool:
    """画一个节点的**一行**并写回 row。返回 True 表示用户点了删除。

    只有出错时才多长出一行提示 —— 没问题的步骤占一行，眼睛扫得过去。
    """
    node_id = str(row.get("id") or f"n{index}")
    kind = str(row.get("kind") or "PROCESS")
    if kind not in allowed:
        kind = "PROCESS" if "PROCESS" in allowed else allowed[0]
    key = f"simple_{node_id}_{epoch}"

    problem: tuple[str, str] | None = None  # (语气, 人话)

    with st.container(border=True):
        cols = st.columns(_WIDTHS, vertical_alignment="center")
        chosen = cols[0].selectbox(
            "类型",
            allowed,
            index=allowed.index(kind),
            key=f"{key}_kind",
            format_func=lambda k: _KIND_CN.get(k, k),
            label_visibility="collapsed",
        )
        label = cols[1].text_input(
            "图上写的字",
            value=str(row.get("label") or ""),
            key=f"{key}_label",
            placeholder="照抄框里的字",
            label_visibility="collapsed",
        )
        removed = cols[3].button("✕", key=f"{key}_del", help="删掉这一步和它两头的连线")

        row["label"] = label
        if chosen != kind:
            # 换了类型，原来那格参数的含义也变了（expr ↔ assign），清掉免得串味
            row["kind"] = chosen
            row["params"] = ""
            kind = chosen

        if kind in _HINTS:
            field_key = _PARAM_KEY.get(kind, "")
            current_key, text = _impl_of(row)
            shown = text if current_key == field_key else ""
            value = cols[2].text_input(
                _HINTS[kind][0],
                value=shown,
                key=f"{key}_impl_{field_key}",
                placeholder=_PLACEHOLDERS.get(kind, ""),
                label_visibility="collapsed",
            )
            if value != shown:
                _set_impl(row, kind, value)
            if is_placeholder_assign(value) and kind == "PROCESS":
                problem = ("warn", "还是原文，不是能跑的代码：改成 `方案 = 1` 这种")
            elif value.strip():
                hint = _explain(kind, value)
                problem = ("fix", hint) if hint else None
        elif kind not in _NO_PARAM_KINDS:
            # SUBFLOW / TOOL_CALL 要参数，但没法一句话讲清，得指明去哪填
            cols[2].caption("（这类参数到「高级」里填）")

    if problem:
        st.caption(f"{'⚠' if problem[0] == 'warn' else '✏'} {problem[1]}")

    return bool(removed)


# ---------------------------------------------------------------- 连线


def _edge_editor(node_options: dict[str, str], epoch: int) -> None:
    """连线：两条下拉 + 一个「是/否」，不用记 id。"""
    edges: list[dict[str, Any]] = st.session_state["editor_edges"]
    ids = list(node_options)
    if len(ids) < 2:
        st.caption("至少要有两个步骤才能连线。")
        return
    if not edges:
        st.caption("还没有连线。点下面「加一条连线」，选好从哪一步到哪一步。")

    for i, edge in enumerate(list(edges)):
        cols = st.columns([1.6, 0.25, 1.6, 1.0, 0.35])
        src = cols[0].selectbox(
            f"从{i + 1}", ids,
            index=ids.index(edge["from"]) if edge.get("from") in ids else 0,
            key=f"se_from_{i}_{epoch}",
            format_func=lambda x: node_options.get(x, x),
            label_visibility="collapsed",
        )
        cols[1].markdown(
            "<div style='padding-top:6px;color:var(--text-dim)'>→</div>", unsafe_allow_html=True
        )
        dst = cols[2].selectbox(
            f"到{i + 1}", ids,
            index=ids.index(edge["to"]) if edge.get("to") in ids else 0,
            key=f"se_to_{i}_{epoch}",
            format_func=lambda x: node_options.get(x, x),
            label_visibility="collapsed",
        )
        current_cn = _BRANCH_BACK.get(str(edge.get("label") or ""), "（普通连线）")
        label_cn = cols[3].selectbox(
            f"分支{i + 1}",
            list(_BRANCH_CN),
            index=list(_BRANCH_CN).index(current_cn),
            key=f"se_label_{i}_{epoch}",
            label_visibility="collapsed",
        )
        if cols[4].button("✕", key=f"se_del_{i}_{epoch}", help="删掉这条连线"):
            edges.pop(i)
            st.rerun()

        edge["from"], edge["to"] = src, dst
        edge["label"] = _BRANCH_CN[label_cn]
        # 清成普通连线时 type 也要退回去，否则结构校验会说它标签非法
        edge["type"] = "conditional" if edge["label"] else "data"

    if st.button("＋ 加一条连线", key=f"se_add_edge_{epoch}"):
        edges.append({"from": ids[0], "to": ids[-1], "label": "", "type": "data",
                      "join_key": "", "inferred": False})
        st.rerun()


def _variable_editor(epoch: int) -> None:
    """变量表：名字 / 类型 / 初始值（形状与高级模式一致）。"""
    st.caption("这里列出图里用到的值。类型选错了执行会算错；其余通常不用动。")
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


# ---------------------------------------------------------------- 入口


def render(graph, *, allowed_kinds: list[str]) -> None:
    """简单模式：一行一个步骤 + 连线下拉 + 变量表（写回与高级模式同一份行数据）。"""
    epoch = st.session_state.get("_editor_epoch", 0)
    nodes: list[dict[str, Any]] = st.session_state["editor_nodes"]

    _header()

    removed = False
    for index, row in enumerate(list(nodes)):
        if _node_card(row, index, epoch, allowed_kinds):
            nodes.remove(row)
            removed = True
    if removed:
        st.rerun()

    if st.button("＋ 加一个步骤", key=f"se_add_node_{epoch}"):
        used = {str(r.get("id")) for r in nodes}
        n = 1
        while f"n{n}" in used:
            n += 1
        nodes.append({"id": f"n{n}", "kind": "PROCESS", "label": "", "params": ""})
        st.rerun()

    # 连线识别时已经连好了，多数人不用动；折起来，需要时一点就开
    edges = st.session_state["editor_edges"]
    with st.expander(f"下一步去哪（{len(edges)} 条连线）", expanded=False):
        _edge_editor(node_options(nodes), epoch)

    with st.expander("变量（一般不用动）", expanded=False):
        _variable_editor(epoch)


def frames() -> tuple[pd.DataFrame, pd.DataFrame, pd.DataFrame]:
    """把行数据包成与高级模式同形的 DataFrame，交给 `_payload`。"""
    return (
        pd.DataFrame(st.session_state["editor_nodes"]),
        pd.DataFrame(st.session_state["editor_edges"]),
        pd.DataFrame(st.session_state["editor_vars"]),
    )
