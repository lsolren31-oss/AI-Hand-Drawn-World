"""诊断与报告页（C7）。

五块内容，对应验收里"报告（Issue + 测试）→ 导出代码"这一段：

1. **逻辑诊断**：``SERVICE.validate`` 返回的 ``Issue`` 列表，按严重程度上色，
   每条都带修复建议（建议是后端给的，页面不自己编）。有错误时下面多一个
   「最小复现」开关：``SERVICE.minimize`` 把图缩到"刚好还能复现同一个失败"的形状。
2. **测试报告**：三张指标卡 + 明细表，``ok=False`` 的行标红，支持导出 CSV。
3. **代码生成 + 一致性证明**：``SERVICE.generate_code`` 出五门语言之一，可直接下载；
   下面紧跟一张证明卡——``SERVICE.check_roundtrip`` 把这段代码读回流程图，逐条比对
   控制流骨架与入参。三条结论（通过 / 没验成 / 不一致）都必须原话展示。
4. **出题自测**：``SERVICE.build_quiz`` 从这张图出题，``SERVICE.grade_quiz`` 判分 ——
   填空题是**语义判分**（把学生写的条件塞回图里真跑一遍比输出）。
5. **导出**：IR 落成 ``.flow.json``。

另外把「推断连线」单独列一张清单 —— 那些边是算法按阅读顺序猜的，
答辩时被问到"这条线凭什么这么连"，能一眼指出来，而不是含糊过去。
"""

from __future__ import annotations

import json

import pandas as pd
import streamlit as st

from interface import components as c
from interface import state
from interface.code_panel import language_targets
from interface.components import ascii_slug

__all__ = ["render"]

#: 目标语言（与代码面板同一份清单，见 ``code_panel.language_targets``）
_LANGUAGES = [target.name for target in language_targets()]


def _target_by_key(key: str):
    """把会话里存的 ``code_lang``（如 ``"c"``）还原成 Target；认不出就退回第一门。"""
    options = language_targets()
    return next((t for t in options if t.key == key), options[0])


def render() -> None:
    state.ensure()
    svc = state.service()
    graph = state.graph()

    c.hero(
        "诊断与报告",
        "跑得通不等于写得对：逻辑问题清单、自动测试结果、可导出的 Python 代码。",
        meta=[("Issue 来自后端", "mute"), ("可导出 代码 / CSV / JSON", "mute")],
    )

    if graph is None:
        c.empty_state("还没有图", "先到「上传 / 识别」生成一张图再来")
        if st.button("去上传页 →", type="primary"):
            state.goto("upload")
        return

    tab_diag, tab_test, tab_code, tab_quiz, tab_export = st.tabs(
        ["逻辑诊断", "自动测试", "代码生成", "出题自测", "导出"]
    )

    with tab_diag:
        _diagnostics(svc, graph)
    with tab_test:
        _tests(svc, graph)
    with tab_code:
        _code(svc, graph)
    with tab_quiz:
        _quiz(svc, graph)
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

    _repro(svc, graph, errors)


# ---------------------------------------------------------------- 最小复现


def _repro(svc, graph, errors) -> None:
    """把"30 个框里某处有错"缩成"这 4 个框里某处有错"。

    默认关着、点了才算：缩图要反复试删（每试一次都重新解析、重新诊断），
    对几十个节点的图是几百次校验。打开式折叠（expander）不行 ——
    Streamlit 的折叠块**展开就执行**，等于每次渲染都跑一遍。
    """
    if not errors:
        return

    c.section("最小复现", "把图缩到「刚好还能复现同一个失败」的最小形状，剩下的框才是要改的地方")
    if not st.toggle("缩到最小复现", key="report_repro_toggle"):
        st.caption(
            f"当前 {len(graph.nodes)} 个框、{len(errors)} 条错误。"
            "缩完通常只剩三四个框 —— 一眼就能看出是哪个环节断了。"
        )
        return

    try:
        with c.working(
            "正在逐节点试删",
            "几十次校验，图上节点多时要几秒",
            steps=["删一个框", "重新诊断", "判断还复现吗"],
        ):
            repro = svc.minimize(graph)
    except Exception as exc:  # noqa: BLE001 - 缩图失败不该把整页诊断拖垮
        st.error(f"最小复现没跑成：{type(exc).__name__}: {exc}")
        return

    if repro is None:
        st.info(
            "没缩出最小复现：诊断是干净的，或者失败来自输入而不是图本身"
            "（那种情况要改的是输入，不是图）。"
        )
        return

    c.metrics(
        [
            {"label": "最小复现节点", "value": repro.nodes, "tone": "warn"},
            {"label": "原图节点", "value": repro.original_nodes},
            {"label": "省掉", "value": repro.saved},
            {"label": "试删次数", "value": repro.checks, "hint": "每次都要重新解析 + 重新诊断"},
        ]
    )
    st.caption(repro.summary())
    # 用内联 SVG 而不是可缩放画布：最小复现只有三四个框，一屏放得下；
    # 走画布组件反而要用户先学会缩放手势，还得为每个子图生成一个组件 key。
    c.render_html(c.graph_svg(repro.graph, show_ids=True, max_width=760))
    if repro.removed:
        st.caption("省掉的框：" + "、".join(repro.removed))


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
    c.section("代码 + 一致性证明", "生成可下载的脚本，再把它的算法段读回流程图，验证结构没走样")

    col_lang, col_hint = st.columns([1, 3], vertical_alignment="bottom")
    chosen = col_lang.selectbox("目标语言", _LANGUAGES, key="report_code_lang")
    target = language_targets()[_LANGUAGES.index(chosen)]
    col_hint.caption(
        "五门语言的控制流由同一份展开逻辑产出，差异只在语法（`engines/code_targets.py`）。"
    )

    if st.button("生成代码", type="primary"):
        with c.working("正在生成脚本", "几秒", steps=["展开分支", "接上参数", "编译自检"]):
            try:
                st.session_state["code"] = svc.generate_code(graph, target.key)
                st.session_state["code_lang"] = target.key
            except Exception as exc:  # noqa: BLE001
                st.error(f"代码生成失败：{type(exc).__name__}: {exc}")
                return

    code = st.session_state.get("code") or ""
    if not code:
        c.empty_state("还没有代码", "选好语言，点上面的按钮生成一份")
        return

    # 代码绑在"上一次生成时选的语言"上：只改下拉而不重新生成，展示的仍是旧语言那一版
    shown = _target_by_key(st.session_state.get("code_lang") or "python")
    if shown.key != target.key:
        st.caption(f"下面这份是上次生成的 {shown.name} 版；换语言后请点「生成代码」重新生成。")

    st.code(code, language=shown.highlight)
    st.download_button(
        f"下载 {shown.ext}",
        data=code.encode("utf-8"),
        file_name=f"{ascii_slug(graph.name)}{shown.ext}",
        mime=shown.mime,
        type="primary",
    )

    _consistency(svc, graph, shown)


# ---------------------------------------------------------------- 一致性证明


def _consistency(svc, graph, shown) -> None:
    """把刚生成的代码读回流程图，与当前图逐条比对控制流。

    为什么放在代码下面而不是单独的标签页：它证明的对象就是**上面这段代码**。
    离开这段代码去谈"一致性"，说服力会掉一半。

    比的是"算法段"而不是整份文件：非 Python 目标的文件头、``argv`` 解析、变量声明
    是**包装**，图上根本没有对应节点（已知边界 #47）。基准由同一门语言的发码逻辑现发
    ——同一张图、同一个 Target，算法段与上面展示的逐字相同；换图会清掉 ``code``，
    所以不会出现"拿旧代码配新图"。

    三条结论都不是装饰：
    - **通过**：读回来的骨架与图逐行一致（行数、分支方向、循环嵌套、入参）；
    - **没验成**：两条链路各自的已知边界（C 没有动态容器 / 反解析子集不认三目）。
      页面必须说"没验"，不能混进"通过"——静默跳过等于没有门禁；
    - **不一致**：生成物与图脱钩了，逐条列出行号，这正是这条门禁存在的理由。
    """
    c.section("一致性证明", "图 → 代码 → 图′：把这段代码的算法段读回流程图，比对控制流骨架")
    try:
        result = svc.check_roundtrip(graph, shown.key)
    except Exception as exc:  # noqa: BLE001 - 证明失败不该白屏
        st.warning(f"一致性检查没跑起来：{type(exc).__name__}: {exc}")
        return

    status = getattr(result, "status", "skipped")
    lines = getattr(result, "lines", 0)
    inputs = "、".join(getattr(result, "inputs", ())) or "无"

    if status == "pass":
        st.success(
            f"通过：骨架 {lines} 步逐条一致，入参「{inputs}」也对得上。"
            f"这段 {shown.name} 代码读回来就是当前这张图。",
            icon="✅",
        )
    elif status == "skipped":
        st.info(
            f"没验成：{getattr(result, 'skip_reason', '原因未提供')}\n\n"
            "这不算通过——它说明这条链路读不回来，属于已知能力边界，"
            "不要对外说成「一致性已被证明」。",
            icon="➖",
        )
    else:
        st.error(f"不一致：{len(getattr(result, 'diffs', ()))} 处。代码与图已经脱钩了。", icon="❌")
        for diff in getattr(result, "diffs", ()):
            st.write(f"· {diff.describe()}")

    rows = getattr(result, "skeleton", ())
    if rows:
        with st.expander("看骨架（抹掉语法差异后的控制流，就是比对基准）"):
            st.code("\n".join(rows), language="text")
            st.caption(
                "骨架由生成器同一份遍历产出（`_SkeletonTarget`），不是另写的解析器；"
                "所以它和真代码不会走偏。只比算法段：文件头 / 命令行解析 / 变量声明属于包装"
                "（已知边界 #47）。命令行复现：`python main.py roundtrip`"
            )


# ---------------------------------------------------------------- 出题自测


def _quiz(svc, graph) -> None:
    """题从这张图长出来，答案由执行引擎算出来，判分把答案塞回图里真跑。

    这是全项目唯一"学生"视角的页面：前面所有页面都在问"图对不对"，
    这里问的是"**你**知不知道这张图在干什么"。价值在于它不需要题库 ——
    用户每改一次图，题和答案同时变，不存在"题库过期"。
    """
    from engines.errors import GenerationError  # 只取异常基类，import 很轻

    c.section("出题自测", "题从这张图自动长出来，答案是执行引擎跑出来的 —— 不是人编的题库")

    if st.button("出 3 道题", type="primary"):
        try:
            st.session_state["quiz"] = svc.build_quiz(graph)
            st.session_state["quiz_answers"] = {}
        except GenerationError as exc:
            st.info(f"出不了题：{exc}", icon="➖")
            st.caption("这是能力边界（不是故障）：题要靠把图真跑一遍才有答案。")
            return

    quiz = st.session_state.get("quiz")
    if quiz is None:
        c.empty_state("还没有卷子", "点上面的按钮，按这张图出读结果 / 数次数 / 补条件三类题")
        return

    st.caption(getattr(quiz, "note", "") or "")

    for index, question in enumerate(quiz.questions):
        st.markdown(f"**{index + 1}. 〔{question.kind_label}〕{question.prompt}**")
        st.text_input(
            "你的答案",
            key=f"quiz_ans_{question.qid}",
            label_visibility="collapsed",
            placeholder="填条件时直接写表达式，比如 i <= n",
        )

    if st.button("判分"):
        answers = {
            q.qid: st.session_state.get(f"quiz_ans_{q.qid}", "") for q in quiz.questions
        }
        wrong = 0
        for index, question in enumerate(quiz.questions):
            verdict = svc.grade_quiz(graph, question, answers[question.qid])
            head = f"{index + 1}. 〔{question.kind_label}〕"
            if verdict.ok:
                st.success(f"{head} {verdict.detail}", icon="✅")
            else:
                wrong += 1
                st.error(f"{head} {verdict.detail}", icon="❌")
        st.caption(
            f"{len(quiz.questions) - wrong} / {len(quiz.questions)} 对。"
            "补条件那题比的是**跑出来的输出**，不是字符串 —— 换个等价说法一样算对。"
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

    # 这两张图是最容易被问混的一对：这里的流程图是"程序怎么跑"，路线图是"这件事分几步"。
    # 出口放在导出页，因为"要往论文里放一张图"的念头正是在这里起来的。
    c.section("要一张论文里放的技术路线图？", "那是另一页：阶段 × 通道矩阵，或九步实验流程")
    if st.button("去「技术路线图」→", width="stretch"):
        state.goto("roadmap")
