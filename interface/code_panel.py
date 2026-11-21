"""代码面板（共用）：一张图 → 可运行的 Python，就地能看能下载。

上传页和画板页都需要"出图之后立刻看到代码"，所以抽成一份。两处的差别只有
小标题文案和按钮 key，逻辑完全一样 —— 各写一份迟早会跑偏。

缓存复用 ``session_state["code"]``：``state.set_graph`` 换图时会清空它，
所以不会出现"新图配旧代码"；报告页那边看到的也是同一份。
"""

from __future__ import annotations

import streamlit as st

from interface.components import ascii_slug

__all__ = ["render"]


def render(svc, graph, *, key: str = "go_code") -> None:
    """渲染「生成代码」按钮 + 代码块 + 下载按钮。

    Args:
        svc: 应用门面，只需要 ``generate_code(graph) -> str``。
        graph: 当前图；为 ``None`` 时调用方应自行跳过。
        key: 按钮的 widget key。同一页面只能出现一个，跨页面要区分。
    """
    col_btn, col_hint = st.columns([1, 3])
    if col_btn.button("生成代码", type="primary", width="stretch", key=key):
        with st.spinner("生成中…"):
            try:
                st.session_state["code"] = svc.generate_code(graph)
            except Exception as exc:  # noqa: BLE001 - 失败要给原因，不是一屏栈
                st.error(f"代码生成失败：{type(exc).__name__}: {exc}")
                return

    code = st.session_state.get("code") or ""
    if not code:
        col_hint.caption("点左边的按钮，按当前图生成一份 `.py`")
        return

    col_hint.caption(f"{len(code.splitlines())} 行 · 语法已校验")
    st.code(code, language="python")
    st.download_button(
        "下载 .py",
        data=code.encode("utf-8"),
        file_name=f"{ascii_slug(graph.name)}.py",
        mime="text/x-python",
    )
