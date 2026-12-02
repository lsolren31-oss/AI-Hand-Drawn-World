
from __future__ import annotations

from typing import Any

import streamlit as st

from interface import components
from interface.execution_page import _one_input, split_variables

__all__ = ["render"]


def render(svc, graph, *, key: str) -> None:
    """渲染输入框 + 「跑一次」+ 结果。

    Args:
        svc: 应用门面，需要 ``execute(graph, inputs)``。
        graph: 当前图。
        key: 按钮 key，跨页面必须区分。
    """
    inputs, _internal = split_variables(graph)
    if not inputs:
        st.caption("这张图没有可填的输入，直接点「跑一次」即可。")

    cols = st.columns([1.1] * max(len(inputs), 1) + [1.2])
    values: dict[str, Any] = {}
    for col, name in zip(cols, inputs, strict=False):
        with col:
            values[name] = _one_input(name, graph.variables.get(name))

    clicked = cols[-1].button("跑一次", type="primary", width="stretch", key=key)
    if not clicked:
        return

    with components.working("正在跑一遍", "通常不到 1 秒", steps=["填参数", "逐节点执行", "收结果"]):
        try:
            result = svc.execute(graph, values)
        except Exception as exc:  # noqa: BLE001 - 调用方用错也要给一句人话
            st.error(f"执行失败：{type(exc).__name__}: {exc}")
            return

    if not result.success:
        st.error(f"跑到第 {result.steps} 步失败：{result.error or '未知错误'}")
        if result.final_variables:
            st.caption("停下来时的变量：" + "、".join(f"{k}={v!r}" for k, v in result.final_variables.items()))
        return

    st.success(f"跑通了，共 {result.steps} 步。")
    if result.outputs:
        for name, value in result.outputs.items():
            st.markdown(f"**{name or '输出'}** = `{value!r}`")
    else:
        st.caption("图里没有输出框，下面是变量终值：")
        st.write({k: v for k, v in result.final_variables.items() if not k.startswith("_")})
