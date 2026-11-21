"""画板页（C）—— 用户亲手画流程图，再生成可执行的 IR。

为什么单独一页而不是塞进「上传 / 识别」的标签页：画布需要整幅宽度。
塞进 490px 的右栏里，一个框只剩不到一个字宽，画图变成拼手速。

和另外三条通道的关系：**殊途同归**。这里产出同样是一张 ``FlowGraph``，
放进 ``state.set_graph`` 之后，校正 / 执行 / 报告三页完全不知道（也不需要知道）
这张图是画出来的还是拍出来的。
"""

from __future__ import annotations

import streamlit as st

from interface import board, code_panel, state
from interface import components as c
from interface.board_graph import graph_from_board

__all__ = ["render"]


def render() -> None:
    state.ensure()
    svc = state.service()
    degraded = bool(getattr(svc, "degradation_count", 0))

    c.hero(
        "直接画，画完就是一张能跑的流程图",
        "选图形 → 在画布上拖一下就放下 → 双击写字 → 用「连线」把框连起来，"
        "点「生成流程图」就得到统一 IR。后面的校正、执行回放、报告导出，"
        "和上传图片识别那条路走的是同一套代码。",
        eyebrow="Step 01 · 画板",
        grad="能跑的流程图",
        badges=[
            ("已降级 · 兜底数据" if degraded else "真实引擎", "warn" if degraded else "ok"),
            ("纯前端绘制 · 不跑 CV", "mute"),
        ],
    )

    _tips()

    payload = board.draw_board(key="board")
    if payload:
        _handle(payload)

    _result()
    _result_code(svc)


def _tips() -> None:
    """三步说明。放在画板上面，而不是折叠面板里 —— 不会画的人第一眼就要看见。"""
    cols = st.columns(3, gap="medium")
    items = [
        ("① 放图形", "工具栏选一个图形，在画布上拖一下"),
        ("② 双击写字", "处理框写 `面积 = 3.14*r*r`，判断框写 `r > 0`"),
        ("③ 连线再生成", "「连线」→ 点起点 → 点终点，再点右下角「生成流程图 →」"),
    ]
    for col, (title, body) in zip(cols, items, strict=False):
        with col:
            c.card(title, body)


def _handle(payload: dict) -> None:
    """画板交回来一张新图 → 转 IR 放进会话。

    用 ``stamp`` 去重：Streamlit 每次 rerun 都会把组件的**上一次返回值**再给一遍，
    不比对的话，用户点一次按钮会触发无数次重建。
    """
    stamp = payload.get("stamp")
    if stamp is None or stamp == state.get("board_stamp"):
        return
    state.set("board_stamp", stamp)

    graph, warnings, errors = graph_from_board(payload)
    if graph is None or errors:
        state.set("board_warnings", [])
        for message in errors or ["画板内容转不成流程图"]:
            st.error(message, icon="🚫")
        return

    state.set("board_warnings", warnings)
    state.set_graph(graph, origin="board")
    st.toast(f"已生成「{graph.name}」：{len(graph.nodes)} 节点 / {len(graph.edges)} 条边", icon="✨")
    st.rerun()


def _result() -> None:
    """右下方：这次的生成结果 + 下一步。"""
    graph = state.graph()
    c.section("生成结果", "画板里点「生成流程图」之后，这里会出现可执行的 IR")

    if graph is None:
        c.empty_state("还没有生成", "在上面画板上画完，点右下角「生成流程图 →」")
        return

    if state.get("graph_origin") == "board":
        for message in state.get("board_warnings") or []:
            st.warning(message, icon="⚠️")

    guessed = sum(1 for edge in graph.edges if getattr(edge, "inferred", None))
    c.metrics(
        [
            {"label": "节点", "value": len(graph.nodes), "hint": "个"},
            {"label": "连线", "value": len(graph.edges), "hint": f"其中 {guessed} 条为自动补齐"},
            {
                "label": "置信度",
                "value": f"{graph.provenance.confidence:.0%}",
                "tone": "ok" if not graph.provenance.needs_review else "warn",
                "hint": "画板是确定输入",
            },
            {
                "label": "待校正",
                "value": "是" if graph.provenance.needs_review else "否",
                "tone": "warn" if graph.provenance.needs_review else "ok",
                "hint": "自动补齐过就要看一眼",
            },
        ]
    )

    c.graph_canvas(graph)

    col_edit, col_run, col_clear, _ = st.columns([1, 1, 1, 2.2])
    if col_edit.button("去人工校正 →", type="primary", width="stretch"):
        state.goto("editor")
    if col_run.button("直接执行 →", width="stretch"):
        state.goto("execution")
    if col_clear.button("清空当前图", width="stretch"):
        state.clear_graph()
        state.set("board_warnings", [])
        st.rerun()


def _result_code(svc) -> None:
    """画完就能拿到代码：画板是"我画的就是事实"，那代码也该当场给出。"""
    graph = state.graph()
    if graph is None:
        return
    c.section("Python 代码", "画成什么样就生成什么样；改了图重新生成一次")
    code_panel.render(svc, graph, key="go_code_board")
