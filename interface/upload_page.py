"""上传页（C3）。

四条入口都通向同一个出口 —— 拿到一张 ``FlowGraph`` 放进会话：

1. **上传图片**（``st.file_uploader``）
2. **文字描述**（走文本通道）
3. **粘贴代码**（反向：已经有代码，想知道它长成什么图）
4. **手动建图**（识别不稳时的兜底，答辩现场救命用）

> 原先还有一路 ``st.camera_input`` 实时拍照，已按需求移除：内网 http 下浏览器
> 一律禁摄像头（安全策略，不是应用问题），留着只能让人看到一个"点不动的按钮"。
> 手机上拍好再走「上传图片」结果完全一样。

识别结果一律看 ``graph.provenance.needs_review``：为 ``True`` 就把用户往校正页推，
并且明确告诉他"置信度多少、有几条边是猜的"。不提示清楚，用户会把错图当结果用。

**代码转图不降级**：它失败时只说明这段代码里有流程图表达不了的东西，
必须原话展示并带行号；给一张编出来的图，用户会拿去执行、去演示。

**代码通道认十门语言**：Python 走标准库 ``ast``，其余九门走自写子集解析
（C / C++ / Java / Go / 仓颉 / JS / C# / Rust / Kotlin / Swift）。默认自动判断，
判断不准时让用户在下拉里指一下 —— 认错语言报出来的"少了分号"比不报更误导。
"""

from __future__ import annotations

import time

import streamlit as st

from inputs import code_dialects
from interface import code_panel, state
from interface import components as c
from ir.flow_ir import Domain

__all__ = ["render"]

_DOMAIN_LABEL = {"流程图（算法逻辑）": Domain.FLOWCHART, "工作流（任务编排）": Domain.WORKFLOW}

#: 语言下拉：显示名 → 传给后端的 key。顺序 = 「自动」+ Python + 方言表顺序
_LANGUAGES: dict[str, str] = {
    "自动识别": "auto",
    "Python": "python",
    **{dialect.name: dialect.key for dialect in code_dialects.names()},
}


def render() -> None:
    state.ensure()
    svc = state.service()
    degraded = bool(getattr(svc, "degradation_count", 0))

    c.hero(
        "把一张手绘草图，变成能跑的流程",
        "上传流程图或直接用文字描述，自动识别成统一 IR；识别不准也没关系，"
        "下一步可以逐节点人工校正，草稿永远不会丢。",
        eyebrow="Step 01 · 输入",
        grad="能跑的流程",
        badges=[
            ("已降级 · 兜底数据" if degraded else "真实引擎", "warn" if degraded else "ok"),
            ("支持 图片 / 文字 / 代码 / 手动", "mute"),
        ],
    )

    left, right = st.columns([1.12, 1], gap="large")

    with left:
        col_cta, col_hint = st.columns([1, 1.7])
        if col_cta.button("✏️ 手绘画板 →", width="stretch", key="go_board"):
            state.goto("board")
        col_hint.caption("自己画比识别更准：画布上画什么，就生成什么，不靠猜。")

        domain_label = st.radio(
            "输出类型",
            list(_DOMAIN_LABEL),
            horizontal=True,
            help="流程图偏算法逻辑（判断、循环），工作流偏任务编排（工具调用、并行、人工审批）",
        )
        domain = _DOMAIN_LABEL[domain_label]

        tab_img, tab_text, tab_code, tab_manual = st.tabs(
            ["上传图片", "文字描述", "粘贴代码", "手动建图"]
        )

        with tab_img:
            uploaded = st.file_uploader(
                "拖入流程图照片或扫描件",
                type=["png", "jpg", "jpeg", "webp", "bmp"],
                help="支持 PNG / JPG / WEBP / BMP；手绘、白板照片、截图都行",
            )
            if uploaded is not None:
                st.image(uploaded, width="stretch")
                if st.button("开始识别", type="primary", width="stretch", key="go_img"):
                    _from_image(svc, uploaded.getvalue(), domain)
            else:
                c.empty_state("还没有图片", "把手机拍好的照片拖进来，或切到「文字描述」直接写流程")

        with tab_text:
            text = st.text_area(
                "用一句话描述流程，也可以直接写公式",
                placeholder="例如：面积 = 3.14*r*r\n或：输入整数 n，判断它是不是偶数，是就输出「偶数」，否则输出「奇数」",
                height=120,
                help="写了「变量 = 表达式」就按公式生成（输入 → 计算 → 输出）；"
                     "只写文字才去匹配内置样例。全角 ＝ × ÷ 也认。",
            )
            if st.button("生成流程", type="primary", width="stretch", key="go_text"):
                _from_text(svc, text, domain)

        with tab_code:
            code = st.text_area(
                "粘贴一段代码",
                placeholder=(
                    "n = int(input())\n"
                    "total = 0\n"
                    "for i in range(1, n + 1):\n"
                    "    total += i\n"
                    "print(total)"
                ),
                height=190,
                help="支持 Python / C / C++ / Java / Go / 仓颉 / JS / C# / Rust / Kotlin / Swift；"
                     "赋值、if/else、while、计数 for、输入输出、return 都能读；"
                     "break / continue / switch / try / 类 会直接报错并指到行号。",
            )
            lang_label = st.selectbox(
                "语言",
                list(_LANGUAGES),
                help="默认自动判断；判断不准或同一段代码像几门语言时，手动选一下最稳",
            )
            if domain is Domain.WORKFLOW:
                st.caption(
                    "代码转图固定输出「流程图」：工作流是任务编排，"
                    "并行与人工审批在普通代码里推不出来。"
                )
            if st.button("生成流程图", type="primary", width="stretch", key="go_py2flow"):
                _from_code(svc, code, _LANGUAGES[lang_label])

        with tab_manual:
            c.render_html(
                '<div class="s2w-empty" style="text-align:left;padding:18px 20px">'
                '<div class="s2w-empty-title">跳过识别，从头建</div>'
                "识别通道不稳或现场没带图时走这里：直接建一张只有开始/结束的骨架，"
                "到校正页一行行加节点。想边画边看结构，用左边的「手绘画板」更直观。</div>"
            )
            col_a, col_b = st.columns(2)
            if col_a.button("新建空白流程图", width="stretch", key="manual_fc"):
                _from_manual(Domain.FLOWCHART)
            if col_b.button("新建空白工作流", width="stretch", key="manual_wf"):
                _from_manual(Domain.WORKFLOW)

    with right:
        _result_summary()

    # 预览图单独占满整行：放在 490px 的右栏里会被压成一小条，字全糊。
    # 这是排版问题，不是缩放参数能救的。
    _result_preview()

    # 代码紧跟在图下面：图看懂了，下一步就是"它长成什么程序"
    if state.graph() is not None:
        _result_code(svc, state.graph())


# ---------------------------------------------------------------- 结果面板


def _result_summary() -> None:
    """右栏：当前图的体检报告（指标 + 提示）。预览图在下面单独占满一行。"""
    graph = state.graph()
    c.section("识别结果", "左栏任何一条通道完成后，这里会立即刷新")

    if graph is None:
        c.empty_state("等待输入", "生成成功后，这里会显示节点数、置信度和流程图预览")
        return

    guessed = sum(1 for edge in graph.edges if getattr(edge, "inferred", None))
    confidence = graph.provenance.confidence
    tone = "err" if confidence < 0.6 else ("warn" if confidence < 0.85 else "ok")

    c.metrics(
        [
            {"label": "节点", "value": len(graph.nodes), "hint": "个"},
            {"label": "连线", "value": len(graph.edges), "hint": f"其中 {guessed} 条为推断"},
            {
                "label": "置信度",
                "value": f"{confidence:.0%}",
                "tone": tone,
                "hint": "识别通道自评",
            },
            {
                "label": "待校正",
                "value": "是" if graph.provenance.needs_review else "否",
                "tone": "warn" if graph.provenance.needs_review else "ok",
                "hint": "需人工过一遍",
            },
        ]
    )

    chips = [c.badge(f"来源：{graph.provenance.source}", "mute")]
    if graph.provenance.needs_review:
        chips.append(c.badge("必须校正后才能执行", "warn", dot=True))
    if guessed:
        chips.append(c.badge(f"{guessed} 条推断连线", "warn"))
    c.render_html(f'<div style="display:flex;gap:8px;flex-wrap:wrap;margin-bottom:10px">{"".join(chips)}</div>')

    if graph.provenance.needs_review:
        st.warning(
            f"识别置信度只有 {confidence:.0%}，建议先去「人工校正」逐条确认"
            f"（{guessed} 条连线是算法按阅读顺序补的，图上用虚线标出）。",
            icon="⚠️",
        )


def _result_preview() -> None:
    """整行宽的流程图预览 + 下一步。"""
    graph = state.graph()
    if graph is None:
        return

    c.section("流程图", "推断出来的连线是琥珀色虚线，需要对一遍才能当事实用")
    c.graph_canvas(graph)

    col_edit, col_run, _ = st.columns([1, 1, 2])
    if col_edit.button("去人工校正 →", type="primary", width="stretch"):
        state.goto("editor")
    if col_run.button("直接执行 →", width="stretch"):
        state.goto("execution")


def _result_code(svc, graph) -> None:
    """整行：按当前图生成可运行的 Python，就地能看能下载。

    为什么不只放在报告页：代码是这个项目真正的产出，用户拿到图之后第一个问题
    就是"那代码长什么样"。让他再点两层导航才能看到，等于把最想给人看的东西藏起来。
    """
    c.section("Python 代码", "按图结构生成，可直接运行；改完图重新生成一次")
    code_panel.render(svc, graph)


# ---------------------------------------------------------------- 动作


def _from_image(svc, data: bytes, domain: Domain) -> None:
    started = time.monotonic()
    with c.working("正在读这张手绘图", "通常 10–25 秒", steps=["读框线", "认文字", "连拓扑", "自检"]):
        try:
            graph = svc.create_from_image(data, domain)
        except Exception as exc:  # noqa: BLE001 - 识别失败要给用户看得懂的原因
            _explain_failure(exc, "识别")
            return
    _accept(graph, "image", elapsed=time.monotonic() - started)


def _from_text(svc, text: str, domain: Domain) -> None:
    if not (text or "").strip():
        st.warning("先写一句流程描述，例如「输入 n，判断奇偶后输出」")
        return
    started = time.monotonic()
    with c.working("正在把你的描述变成流程图", "通常 10–30 秒", steps=["理解意图", "挑模板", "搭节点", "校验结构"]):
        try:
            graph = svc.create_from_text(text, domain)
        except Exception as exc:  # noqa: BLE001 - 生成失败要给人话，不是栈
            _explain_failure(exc, "生成")
            return
    _accept(graph, "text", elapsed=time.monotonic() - started)


def _from_code(svc, source: str, language: str = "auto") -> None:
    """代码 → 流程图。固定 flowchart 域（见 tab 内的说明）。"""
    if not (source or "").strip():
        st.warning("先粘贴一段代码，例如「读入 n，累加 1 到 n 后输出」。")
        return
    started = time.monotonic()
    with c.working("正在把代码读成流程图", "本地解析，秒出", steps=["认语言", "解析语法", "搭控制流"]):
        try:
            graph = svc.create_from_code(source, Domain.FLOWCHART, language)
        except Exception as exc:  # noqa: BLE001 - 不支持语法要给行号，不是一屏栈
            _explain_code_failure(exc)
            return
    _accept(graph, "code", elapsed=time.monotonic() - started)


def _explain_code_failure(exc: Exception) -> None:
    """代码转图失败只有两种：能力边界（可解释、带行号）或真故障。

    ``CodeReadError`` 不能只说"失败了"：用户手里那份代码是能跑的，
    他会以为是工具的 bug。要说清"哪一行、什么语法、怎么绕过去"。
    """
    from inputs.code_reader import CodeReadError  # noqa: PLC0415 - 避免无谓的顶层依赖

    if isinstance(exc, CodeReadError):
        if exc.line is None:
            # 没有行号 = 这条报错本身就是完整说明（一次列清所有挡路的写法），
            # 再追加一遍通用建议就变成自己跟自己重复了
            st.warning(str(exc))
            return
        st.warning(
            f"**这段代码转不了** —— {exc}\n\n"
            "流程图只表达顺序、判断、循环、输入输出。常见的三条绕法：\n"
            "1. `break` / `continue` 改写成条件判断；\n"
            "2. `switch` / `try` / 类 / 装饰器 留在代码里，别画进流程图；\n"
            "3. 只想看主干，就先删掉那几行再转一次。\n\n"
            "报的是「少了分号 / 语法错误」而代码本身能跑，多半是上面的**语言**选错了。"
        )
        return
    st.error(f"代码转图失败：{type(exc).__name__}: {exc}")


def _explain_failure(exc: Exception, verb: str) -> None:
    """把后端异常翻成"下一步该做什么"。

    ``TextAdapterError`` 是"模型没读懂 + 模板没命中"，属于**可预期的输入问题**，
    不该拿一屏 Python 栈吓人；其余异常才是真故障，照样给出细节方便排查。
    """
    from inputs.text_adapter import TextAdapterError  # noqa: PLC0415 - 避免无谓的顶层依赖

    if isinstance(exc, TextAdapterError):
        st.warning(
            f"{verb}失败：模型没读懂这句话，内置模板也没命中。两条路 ——\n\n"
            "1. **说具体点**：把「输入什么、判断什么、输出什么」写全；"
            "写公式更快，例如 `面积 = 3.14*r*r`。\n"
            "2. **先建骨架再补**：到「人工校正」页手动加节点，不必等模型。"
        )
        if exc.errors:
            with st.expander("模型这次哪里不合规（可反馈给成员 B 调提示词）"):
                for err in exc.errors:
                    st.code(err, language="text")
        return
    st.error(f"{verb}失败：{type(exc).__name__}: {exc}")


def _from_manual(domain: Domain) -> None:
    """建一张只有 START / END 的骨架，让用户自己去校正页加节点。"""
    from ir.flow_ir import parse_graph  # noqa: PLC0415 - 只在手动建图时用到

    payload = {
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
    _accept(parse_graph(payload), "manual")


def _accept(graph, origin: str, *, elapsed: float | None = None) -> None:
    state.set_graph(graph, origin=origin)
    # 把耗时摆出来：10 秒以上基本是走了模型，用户能由此判断"这句是 AI 读的还是规则出的"
    cost = f" · {elapsed:.1f}s" if elapsed is not None else ""
    st.toast(
        f"已生成「{graph.name}」：{len(graph.nodes)} 节点 / {len(graph.edges)} 条边{cost}",
        icon="✨",
    )
    st.rerun()
