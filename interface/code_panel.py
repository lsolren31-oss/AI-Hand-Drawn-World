"""代码面板（共用）：一张图 → 可运行代码（五种语言），就地能看、能跑、能下载。

上传页和画板页都需要"出图之后立刻看到代码"，所以抽成一份。两处的差别只有
小标题文案和按钮 key，逻辑完全一样 —— 各写一份迟早会跑偏。

三步走，对应界面上的三个按钮：

1. **补全实现**：把框里的文字（「得到一个方案」「S-1」）补成真语句。规则优先，
   认不出的才问模型 —— 所以这一步可能耗时 1~3 分钟，按钮上要写清楚；
2. **生成代码**：按补全后的图产出单文件脚本（命令行传参、能直接下载跑）。
   目标语言在下拉里选：Python / C / C++ / Java / JavaScript —— 只是"外观"不同，
   控制流是同一份展开逻辑（见 ``engines/code_targets.py``）；
3. **跑一次**：填输入就地执行，看它到底算出什么（这一步只对 Python 有效，
   别的语言本机不一定有编译器）。

缓存复用 ``session_state["code"]`` / ``["code_lang"]`` / ``["impl_report"]``：
``state.set_graph`` 换图时会一起清空，所以不会出现"新图配旧代码"。
"""

from __future__ import annotations

import streamlit as st

from engines.code_targets import TARGETS, get_target
from interface import components, run_panel, state
from interface.components import ascii_slug

__all__ = ["language_targets", "render"]

#: 下拉里能选的目标语言（顺序 = 推荐顺序，Python 打头）
_LANGUAGES = [target.name for target in TARGETS.values()]


def language_targets() -> list:
    """目标语言清单（``Target`` 对象，顺序 = 推荐顺序）。

    报告页也要这一份 —— 两处各写一份清单，迟早出现"面板里有 JavaScript、
    报告页里没有"。清单只在这里定义一次，界面层不必再去 import 引擎包。
    """
    return list(TARGETS.values())


def _implement(svc, graph, key: str) -> object:
    """执行补全并把新图写回会话；返回补全后的图。"""
    with components.working(
        "正在把框里的字变成真语句",
        "问了模型就要 1–3 分钟",
        steps=["规则先认", "剩下的问模型", "白名单自检"],
    ):
        try:
            new_graph, report = svc.implement(graph)
        except Exception as exc:  # noqa: BLE001 - 失败要给原因，不是一屏栈
            st.error(f"补全失败：{type(exc).__name__}: {exc}")
            return graph
    origin = state.get("graph_origin") or "manual"
    state.set_graph(new_graph, origin=origin)
    state.set("impl_report", report)
    return new_graph


def _report_block(report) -> None:
    """把补全结果说清楚：补了几个、还剩几个占位、失败原因是什么。"""
    st.success(report.summary())
    if report.error:
        st.warning(f"{report.error}（剩下的节点保留占位赋值，可在校正页手改）")

    rows = [
        {
            "节点": e.node_id,
            "原文": e.label,
            "来源": {"rule": "规则", "model": "模型", "placeholder": "仍是占位"}[e.kind],
            "现在的实现": e.after,
            "说明": e.note,
        }
        for e in report.edits
    ]
    if rows:
        with st.expander(f"逐节点明细（{len(rows)} 条）", expanded=bool(report.placeholders)):
            st.dataframe(rows, width="stretch", hide_index=True)


def render(svc, graph, *, key: str = "go_code") -> None:
    """渲染「补全实现 / 生成代码 / 下载 / 试跑」整块。

    Args:
        svc: 应用门面，需要 ``implement`` / ``generate_code`` / ``execute``。
        graph: 当前图；为 ``None`` 时调用方应自行跳过。
        key: 按钮的 widget key。同一页面只能出现一个，跨页面要区分。
    """
    col_impl, col_code, col_lang, col_hint = st.columns([1.1, 1, 1, 2.2])
    # 语言下拉必须先渲染：它的值要在按钮回调里就能读到，晚一步就会用到上一轮的选择
    chosen = col_lang.selectbox("目标语言", _LANGUAGES, index=0, key=f"{key}_lang")
    target = get_target(chosen)
    if col_impl.button("补全实现", type="primary", width="stretch", key=f"{key}_impl"):
        graph = _implement(svc, graph, key)
    if col_code.button("生成代码", width="stretch", key=key):
        with components.working("正在按图生成脚本", "几秒", steps=["展开分支", "接上参数", "自检"]):
            try:
                st.session_state["code"] = svc.generate_code(graph, target.key)
                st.session_state["code_lang"] = target.key
            except Exception as exc:  # noqa: BLE001 - 失败要给原因，不是一屏栈
                st.error(f"代码生成失败：{type(exc).__name__}: {exc}")
                return

    report = state.get("impl_report")
    if report is not None:
        _report_block(report)

    code = st.session_state.get("code") or ""
    if not code:
        col_hint.caption("先「补全实现」把框里的字变成真语句，再「生成代码」拿到脚本")
        return

    shown = get_target(st.session_state.get("code_lang") or "python")
    col_hint.caption(
        f"{len(code.splitlines())} 行"
        + (" · 语法已校验" if shown.key == "python" else f" · 已按 {shown.name} 语法生成")
    )
    st.code(code, language=shown.highlight)
    st.download_button(
        f"下载 {shown.ext}",
        data=code.encode("utf-8"),
        file_name=f"{ascii_slug(graph.name)}{shown.ext}",
        mime=shown.mime,
    )

    st.divider()
    st.markdown("**甩开页面跑一下**：下面这份是同一张图，填输入直接执行")
    run_panel.render(svc, graph, key=f"{key}_run")
