"""诊断与报告页（C7）。

三块内容，对应验收里"报告（Issue + 测试）→ 导出代码"这一段：

1. **逻辑诊断**：``SERVICE.validate`` 返回的 ``Issue`` 列表，按严重程度上色，
   每条都带修复建议（建议是后端给的，页面不自己编）。
2. **测试报告**：三张指标卡 + 明细表，``ok=False`` 的行标红，支持导出 CSV。
3. **代码生成**：``SERVICE.generate_code``，可直接看、直接下载 ``.py``。

另外把「推断连线」单独列一张清单 —— 那些边是算法按阅读顺序猜的，
答辩时被问到"这条线凭什么这么连"，能一眼指出来，而不是含糊过去。
"""

from __future__ import annotations

import json

import pandas as pd
import streamlit as st

from interface import components as c
from interface import state
from interface.components import ascii_slug

__all__ = ["render"]


def render() -> None:
    state.ensure()
    svc = state.service()
    graph = state.graph()

    c.hero(
        "诊断与报告",
        "跑得通不等于写得对：这里给出逻辑问题清单、自动测试结果和可导出的 Python 代码。",
        eyebrow="Step 04 · 交付",
        grad="写对",
        badges=[("Issue 来自后端", "info"), ("可导出代码 / CSV / JSON", "mute")],
    )

    if graph is None:
        c.empty_state("还没有图", "先到「上传 / 识别」生成一张图再来")
        if st.button("去上传页 →", type="primary"):
            state.goto("upload")
        return

    tab_diag, tab_test, tab_code, tab_export = st.tabs(["逻辑诊断", "自动测试", "代码生成", "导出"])

    with tab_diag:
        _diagnostics(svc, graph)
    with tab_test:
        _tests(svc, graph)
    with tab_code:
        _code(svc, graph)
    with tab_export:
        _export(graph)


# ---------------------------------------------------------------- 诊断


def _diagnostics(svc, graph) -> None:
    try:
        issues = svc.validate(graph)
    except Exception as exc:  # noqa: BLE001 - 诊断失败不该白屏
        st.error(f"诊断失败：{type(exc).__name__}: {exc}")
        return

    errors = [i for i in issues if getattr(i, "severity", "") == "error"]
    warnings = [i for i in issues if getattr(i, "severity", "") == "warning"]
    guessed = [e for e in graph.edges if getattr(e, "inferred", None)]

    c.metrics(
        [
            {"label": "节点", "value": len(graph.nodes)},
            {"label": "连线", "value": len(graph.edges), "hint": f"{len(guessed)} 条为推断"},
            {"label": "错误", "value": len(errors), "tone": "err" if errors else "ok"},
            {"label": "警告", "value": len(warnings), "tone": "warn" if warnings else "ok"},
        ]
    )

    if not issues:
        st.success("没有发现逻辑问题，这张图可以跑。", icon="✅")
    else:
        rows = []
        for issue in issues:
            tone = "err" if issue.severity == "error" else "warn"
            node = issue.node_id or "图级"
            rows.append(
                f'<div class="s2w-ev {tone}" style="margin-bottom:7px">'
                f'<div class="s2w-ev-head">'
                f'<span class="s2w-ev-step">{c.esc(issue.code)}</span>'
                f'<span class="s2w-ev-node">{c.esc(node)}</span>'
                f'{c.badge("错误" if issue.severity == "error" else "警告", tone)}</div>'
                f'<div class="s2w-ev-msg">{c.esc(issue.message)}</div>'
                + (
                    f'<div class="s2w-ev-msg" style="margin-top:4px">建议：{c.esc(issue.suggestion)}</div>'
                    if issue.suggestion
                    else ""
                )
                + "</div>"
            )
        c.render_html("".join(rows))

    if guessed:
        c.section("推断连线清单", "这些线图上原本没有，是结构补齐按阅读顺序猜的")
        rows = "".join(
            f'<div class="s2w-ev warn" style="margin-bottom:6px">'
            f'<span class="s2w-ev-node">{c.esc(e.from_)}</span>'
            f'<span class="s2w-ev-msg"> → </span>'
            f'<span class="s2w-ev-node">{c.esc(e.to)}</span></div>'
            for e in guessed
        )
        c.render_html(rows)
        st.caption("去「人工校正」把不该存在的连线删掉，或者把缺的连线补上。")


# ---------------------------------------------------------------- 测试


def _tests(svc, graph) -> None:
    c.section("自动生成并运行测试", "覆盖正常路径、边界值和异常输入")

    if st.button("生成测试报告", type="primary"):
        with c.working("正在生成测试用例并逐个跑", "图复杂时要十几秒", steps=["造边界用例", "跑解释器", "与生成代码对撞"]):
            try:
                report = svc.generate_tests(graph)
            except Exception as exc:  # noqa: BLE001
                st.error(f"测试生成失败：{type(exc).__name__}: {exc}")
                return
        st.session_state["test_report"] = report

    report = st.session_state.get("test_report")
    if report is None:
        c.empty_state("还没有测试报告", "点上面的按钮，会按图结构自动造用例并跑一遍")
        return

    c.metrics(
        [
            {"label": "用例总数", "value": getattr(report, "total", 0)},
            {"label": "通过", "value": getattr(report, "passed", 0), "tone": "ok"},
            {
                "label": "失败",
                "value": getattr(report, "failed", 0),
                "tone": "err" if getattr(report, "failed", 0) else "ok",
            },
            {
                "label": "通过率",
                "value": _pass_rate(report),
                "hint": "失败用例优先看异常输入那一类",
            },
        ]
    )

    details = list(getattr(report, "details", []) or [])
    if not details:
        c.empty_state("报告里没有用例明细", "后端返回了空列表，去检查图里是否有可测路径")
        return

    frame = pd.DataFrame(details)
    st.dataframe(
        frame,
        width="stretch",
        column_config={
            "ok": st.column_config.CheckboxColumn("通过", width="small"),
            "case": st.column_config.TextColumn("用例", width="medium"),
            "purpose": st.column_config.TextColumn("目的", width="medium"),
        },
        hide_index=True,
    )

    for row in details:
        if not row.get("ok", True):
            st.error(
                f"失败用例：{row.get('case', '-')} · 期望 {row.get('expected')!r}，"
                f"实际 {row.get('actual')!r}",
                icon="❌",
            )

    st.download_button(
        "导出 CSV",
        data=frame.to_csv(index=False).encode("utf-8-sig"),  # sig：Excel 打开不乱码
        file_name=f"{ascii_slug(graph.name)}-tests.csv",
        mime="text/csv",
    )


def _pass_rate(report) -> str:
    total = getattr(report, "total", 0) or 0
    passed = getattr(report, "passed", 0) or 0
    return f"{passed / total:.0%}" if total else "-"


# ---------------------------------------------------------------- 代码


def _code(svc, graph) -> None:
    c.section("Python 代码", "按图结构生成，可直接下载")

    if st.button("生成代码", type="primary"):
        with c.working("正在生成脚本", "几秒", steps=["展开分支", "接上参数", "编译自检"]):
            try:
                st.session_state["code"] = svc.generate_code(graph)
            except Exception as exc:  # noqa: BLE001
                st.error(f"代码生成失败：{type(exc).__name__}: {exc}")
                return

    code = st.session_state.get("code") or ""
    if not code:
        c.empty_state("还没有代码", "点上面的按钮生成一份")
        return

    st.code(code, language="python")
    st.download_button(
        "下载 .py",
        data=code.encode("utf-8"),
        file_name=f"{ascii_slug(graph.name)}.py",
        mime="text/x-python",
        type="primary",
    )


# ---------------------------------------------------------------- 导出


def _export(graph) -> None:
    c.section("导出 IR", "标准 .flow.json，队友 / 命令行都能直接读")

    st.download_button(
        "下载 .flow.json",
        data=graph.to_json(),
        file_name=f"{ascii_slug(graph.name)}.flow.json",
        mime="application/json",
        type="primary",
    )

    with st.expander("查看 JSON", expanded=True):
        st.code(json.dumps(graph.to_dict(), ensure_ascii=False, indent=2), language="json")

    st.caption(
        "命令行复现：`python main.py run "
        f"{ascii_slug(graph.name)}.flow.json -i n=7`　·　"
        "`python main.py validate <文件>` 只看逻辑问题不执行"
    )
