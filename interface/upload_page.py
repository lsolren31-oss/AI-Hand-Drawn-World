
from __future__ import annotations

import time

import streamlit as st

from inputs import code_dialects
from interface import code_panel, runner, state
from interface import components as c
from interface.editor_page import render as render_editor
from interface.report_page import render as render_report
from ir.flow_ir import Domain

__all__ = ["render"]

_DOMAIN = Domain.FLOWCHART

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
        "上传图片或用文字描述，自动转成统一 IR；识别不准可以逐节点校正，草稿不会丢。",
        meta=[
            ("已降级 · 兜底数据" if degraded else "真实引擎", "warn" if degraded else "ok"),
            ("图片 / 文字 / 代码 / 手动", "mute"),
        ],
    )

    # 后台跑完的结果先收进来（"在识别的时候我切去别的页面了"就走这条）
    _consume_jobs()

    # 任务在跑：卡片画在最上面，但**绝不提前 return**。
    # 为什么：Streamlit 会把"这一帧没渲染的 widget"的状态清掉。以前跑到这儿就
    # return，上传框和文字框整帧不画 → 用户刚敲的那段话、刚选的那张图，等任务
    # 跑完回来就没了，页面变成空白输入框，谁也认不出刚才输的是什么（用户报过）。
    # 所以输入区照常渲染，只是按钮暂时禁用、结果区先不画（那是上一次的图）。
    running = runner.watch_cards("read", "gen")

    # 还没有结果时不摆右栏：早先那里放了一个「等待输入」的虚线空盒子
    # （"生成成功后，这里会显示节点数、置信度和流程图预览"），用户说不要 ——
    # 空白本身就在说"还没结果"，再摆个占位框只是噪音，还白占半屏宽。
    # 有图了再切成两栏，输入区自动收窄。
    has_result = state.graph() is not None
    if has_result:
        left, right = st.columns([1.12, 1], gap="large")
    else:
        left, right = st.container(), None

    with left:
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
                if st.button(
                    "开始识别", type="primary", width="stretch", key="go_img",
                    disabled=running,
                ):
                    _from_image(svc, uploaded.getvalue(), _DOMAIN, uploaded.name)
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
            if st.button(
                "生成流程", type="primary", width="stretch", key="go_text", disabled=running
            ):
                _from_text(svc, text, _DOMAIN)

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
            if st.button(
                "生成流程图", type="primary", width="stretch", key="go_py2flow", disabled=running
            ):
                _from_code(svc, code, _LANGUAGES[lang_label])

        with tab_manual:
            c.render_html(
                '<div class="s2w-empty" style="text-align:left;padding:18px 20px">'
                '<div class="s2w-empty-title">跳过识别，从头建</div>'
                "识别通道不稳或现场没带图时走这里：直接建一张只有开始/结束的骨架，"
                "到校正页一行行加节点。想边画边看结构，侧栏的「画板」页更直观。</div>"
            )
            if st.button("新建空白流程图", width="stretch", key="manual_fc"):
                _from_manual(Domain.FLOWCHART)

    if running or right is None:
        return

    with right:
        _result_summary()

    _result_preview()

    if state.graph() is not None:
        _result_code(svc, state.graph())

        # 校正与诊断不再各占一个导航项：作为同一张图的后续操作内嵌在这里。
        # 默认折叠，避免首屏被两套控件淹没；需要时展开即可。
        with st.expander("人工校正 · 直接改这张图", expanded=False):
            render_editor(embedded=True)
        with st.expander("诊断与报告 · Issue / 测试 / 导出", expanded=False):
            render_report(embedded=True)




def _result_summary() -> None:
    """右栏：当前图的体检报告（指标 + 提示）。预览图在下面单独占满一行。

    只在有图时才画 —— 没有结果时这块整个不出现（``render`` 会整段跳过）。
    早先这里摆过一个「等待输入」的虚线空盒子，用户明确说不要：空白本身就在
    说"还没结果"，再放个占位框只是噪音。下面那个 ``if`` 只是防御。
    """
    graph = state.graph()
    if graph is None:
        return
    c.section("识别结果", "左栏任何一条通道完成后，这里会立即刷新")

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
    # 不再往这行塞「必须校正后才能执行」：统计条里的「待校正 是」和下面那条
    # 警告已经把同一件事说了三遍。一行只留一个"这是哪来的"。
    if guessed:
        chips.append(c.badge(f"{guessed} 条推断连线", "warn"))
    c.render_html(f'<div style="display:flex;gap:8px;flex-wrap:wrap;margin-bottom:10px">{"".join(chips)}</div>')

    if graph.provenance.needs_review:
        st.warning(
            f"识别置信度只有 {confidence:.0%}，建议在下方「人工校正」里逐条确认"
            f"（{guessed} 条连线是算法按阅读顺序补的，图上用虚线标出）。",
            icon="⚠️",
        )

    _source_note()
    _read_notes()


def _source_note() -> None:
    """结果旁边回显"这张图是按什么生成的"。

    为什么要有：页面生成完会整页重画，用户这时往往已经滚到结果区，甚至中途切过页；
    只写"来源：text"等于没说 —— 他最先要确认的就是"我刚才输的到底是哪句话"。
    文字/代码给原文（折起来，不占地方），图片给文件名，手动建图直接说明。
    """
    item = st.session_state.get("upload_input")
    if not isinstance(item, dict):
        return
    kind = str(item.get("kind") or "")
    value = str(item.get("value") or "")

    if kind == "image":
        st.caption(f"生成依据：照片 **{value or '（未命名）'}**")
        return
    if kind == "manual":
        st.caption("生成依据：手动新建的空白图（节点在下方「人工校正」里加）")
        return
    if not value.strip():
        return

    first = next((line.strip() for line in value.splitlines() if line.strip()), "")
    head = first[:26] + ("…" if len(first) > 26 else "")
    label = "代码" if kind == "code" else "描述"
    with st.expander(f"生成依据 · {label}「{head}」（点开看原文）", expanded=False):
        st.code(value, language="python" if kind == "code" else "text")


def _read_notes() -> None:
    """把"该重点核哪几格"点出来，而不是让人对着二三十个框从头看。

    数据来自 ``svc.last_read_report``（识别时顺手留的诊断，见 ``_fill_report``）：
    - ``low``：模型自己说没把握的格子；
    - ``disagree``：模型与本地 OCR 读法差得远的格子 —— 两条路至少错了一条，
      这正是手写字最容易出错的地方。

    措辞上不写"这几格是错的"：本工具没有标准答案，能给的只是"这里值得你看一眼"。
    """
    report = getattr(state.service(), "last_read_report", None)
    if not report:
        return

    if report.get("mode") == "cv":
        st.caption(
            "这次走的是本地 OCR（没配视觉模型或它没连上）：框和连线是准的，"
            "**标签可能错一两个字**，展开下方「人工校正」时重点看文字。"
        )
        return

    low = list(report.get("low") or [])
    disagree = list(report.get("disagree") or [])
    if not low and not disagree:
        st.caption("视觉模型逐格读过，没有报出低置信的格子。")
        return

    with st.expander(
        f"建议核对这几格（模型存疑 {len(low)} 处 · 与 OCR 不一致 {len(disagree)} 处）",
        expanded=bool(low),
    ):
        st.caption("展开下方「人工校正」后，按下面的标签找到对应框改字即可；改完不用重跑识别。")
        for item in low[:6]:
            st.markdown(f"- **{item['label']}** — 模型自评 {item['confidence']:.2f}")
        for item in disagree[:6]:
            st.markdown(
                f"- **{item['label']}** — 本地 OCR 读成「{item['ocr']}」"
                f"（相似度 {item['score']:.2f}）"
            )
        more = len(low) + len(disagree) - 12
        if more > 0:
            st.caption(f"另有 {more} 处同类情况，展开「人工校正」看全表。")


def _result_preview() -> None:
    """整行宽的流程图预览 + 下一步。

    为什么是流程图而不是技术路线图：这张图下面紧接着就是"按它生成 Python"，
    两者必须是同一个对象（IR 自己的节点画布）；换成路线图投影，用户会以为代码
    是按那张插图生成的。论文插图统一去「技术路线图」页（见模块开头）。
    """
    graph = state.graph()
    if graph is None:
        return

    c.section("流程图", "推断出来的连线是琥珀色虚线，需要对一遍才能当事实用")
    c.graph_canvas(graph)

    col_run, _ = st.columns([1, 3])
    if col_run.button("去流程展示 →", type="primary", width="stretch"):
        state.goto("execution")


def _result_code(svc, graph) -> None:
    """整行：按当前图生成可运行的 Python，就地能看能下载。

    为什么不只放在报告页：代码是这个项目真正的产出，用户拿到图之后第一个问题
    就是"那代码长什么样"。让他再点两层导航才能看到，等于把最想给人看的东西藏起来。
    """
    c.section("Python 代码", "按图结构生成，可直接运行；改完图重新生成一次")
    code_panel.render(svc, graph)




def _consume_jobs() -> None:
    """把后台跑完的识别 / 生成结果收进会话。

    两个槽位一起收：用户在两个标签页之间切换时不该有"哪一份才算数"的歧义 ——
    先跑完的先落地，后跑完的覆盖它（``_accept`` 会 toast 出图名与耗时）。
    """
    for key, origin, verb in (("read", "image", "识别"), ("gen", "text", "生成")):
        job = runner.take(key)
        if job is None:
            continue
        view = job.snapshot()
        if view.status == "cancelled":
            st.info(f"{verb}已停止，这次没有结果。", icon="■")
            return
        if view.status == "failed":
            exc = view.exc if isinstance(view.exc, Exception) else RuntimeError(view.error)
            _explain_failure(exc, verb)
            return
        graph = job.peek()
        if graph is None:
            return
        _accept(graph, origin, elapsed=view.elapsed)


def _remember(kind: str, value: str) -> None:
    """记下"这张图是按什么生成的"，供结果区回显。

    为什么单独存一份：生成完页面会重画，用户此刻可能已经滚到下面的结果、
    或者中途切了页；只说"来源：text"等于没说 —— 用户最先问的就是"我刚输的啥"。
    """
    st.session_state["upload_input"] = {"kind": kind, "value": value}


def _from_image(svc, data: bytes, domain: Domain, name: str = "照片") -> None:
    """手绘照片 → 图。**跑在后台线程里**：真走视觉模型时 20~60 秒，
    放在脚本线程里用户一切页这次识别就作废了（见 ``interface/runner.py``）。"""
    _remember("image", name)
    runner.submit(
        "read",
        runner.KIND_READ,
        "手绘照片",
        lambda job: svc.create_from_image(data, domain),
        label="读图",
    )
    st.rerun()


def _from_text(svc, text: str, domain: Domain) -> None:
    if not (text or "").strip():
        st.warning("先写一句流程描述，例如「输入 n，判断奇偶后输出」")
        return
    _remember("text", text)
    runner.submit(
        "gen",
        runner.KIND_GENERATE,
        "文字描述 → 流程图",
        lambda job: svc.create_from_text(text, domain),
        label="生成",
    )
    st.rerun()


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
    _remember("code", source)
    _accept(graph, "code", elapsed=time.monotonic() - started)


def _explain_code_failure(exc: Exception) -> None:
    """代码转图失败只有两种：能力边界（可解释、带行号）或真故障。

    ``CodeReadError`` 不能只说"失败了"：用户手里那份代码是能跑的，
    他会以为是工具的 bug。要说清"哪一行、什么语法、怎么绕过去"。
    """
    from inputs.code_reader import CodeReadError  # noqa: PLC0415 - 避免无谓的顶层依赖

    if isinstance(exc, CodeReadError):
        if exc.line is None:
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
    _remember("manual", "")
    _accept(parse_graph(payload), "manual")


def _accept(graph, origin: str, *, elapsed: float | None = None) -> None:
    state.set_graph(graph, origin=origin)
    cost = f" · {elapsed:.1f}s" if elapsed is not None else ""
    st.toast(
        f"已生成「{graph.name}」：{len(graph.nodes)} 节点 / {len(graph.edges)} 条边{cost}",
        icon="✨",
    )
    st.rerun()
