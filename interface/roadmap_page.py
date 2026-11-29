"""技术路线图页（论文插图）。

为什么单独一页，而不是塞进「诊断与报告」：这条链路和流程图是**两条**链路。
流程图回答"程序怎么跑"，路线图回答"这件事分几步、每步谁做什么"——前者是执行语义，
后者是叙述结构。混在一页会让人以为"路线图是流程图的另一种画法"，那是错的
（见 ``docs/已知边界.md`` #94）。

页面上做五件事：选内容、选外观、就地改字、看预览、下载 SVG。改字只动文字，
结构（列数 / 行数 / 外观 / 贴图）由模板钉死 —— 论文插图要能被复现脚本重出，
所以编辑稿从原稿 ``dumps`` 出来、只覆盖文字字段，不引入第二套模型
（见 README「论文插图」一节）。
"""

from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path

import streamlit as st
import streamlit.components.v1 as components

from diagram import LOOKS, dumps, load, svg_document
from diagram.spec import Roadmap, SpecError
from diagram.svg import measure, physical
from diagram.theme import THEMES, style_for
from inputs.roadmap_director import AUTO, generate
from inputs.roadmap_templates import list_templates
from inputs.roadmap_writer import Composed, compose, compose_from_image
from interface import components as c
from interface import runner, state
from interface.components import ascii_slug

__all__ = ["render"]

#: 随仓库一起走的示例（``.roadmap.json``）。名称用中文，选中时能一眼知道是什么图。
_EXAMPLES: dict[str, str] = {
    "实验方法流程图（9 步 · 装置链 · 参数框 · 分叉 · 胶图）": "protocol.roadmap.json",
    "阶段 × 通道矩阵（5 表头 · 3 列 × 4 行）": "sketch2world.roadmap.json",
}

_ROOT = Path(__file__).resolve().parent.parent
_EXAMPLES_DIR = _ROOT / "data" / "examples"

#: 默认档：不改 spec 里写的外观。命令行的出图走的就是这条 —— 预览必须和导出一致。
_SPEC = "按 spec 里写的（与命令行出图一致）"
_AUTO = "auto（忽略 spec，按内容指纹重挑一套）"


def _example_names() -> dict[str, str]:
    """只列仓库里真的存在的示例 —— 文件被删了不该在界面上留一个点不动的选项。"""
    return {name: f for name, f in _EXAMPLES.items() if (_EXAMPLES_DIR / f).exists()}


def _style_options() -> dict[str, object]:
    """下拉里的「标签 → spec 值」。

    四档并列：跟 spec（默认，值为 ``None``）、auto、主题名（取该主题第一套）、全名。
    全部走 ``diagram.theme.resolve``，界面不自己解析字符串。

    为什么第一档不是 auto：spec 里写了 ``"style": "paper-matrix-pill-chip"`` 时，
    传 auto 会把它**盖掉**，于是页面预览和 ``python main.py roadmap`` 出的图不是同一张
    —— 论文里的图和屏幕上看到的对不上，这是最难查的一类不一致。
    """
    options: dict[str, object] = {_SPEC: None, _AUTO: "auto"}
    for theme in THEMES:
        options[f"主题 · {theme}"] = theme
    for look in LOOKS:
        options[f"精确 · {look.name}"] = look.name
    return options


def _fluid(svg: str) -> str:
    """预览用：把物理宽度换成 100%，否则 ``width="17cm"`` 会在窄栏里溢出。"""
    import re

    head = re.search(r"<svg[^>]*>", svg)
    if not head:
        return svg
    tag = head.group(0)
    new_tag = re.sub(r'\s(?:width|height)="[^"]*"', "", tag).replace(
        "<svg", '<svg width="100%" height="auto"', 1
    )
    return svg.replace(tag, new_tag, 1)


def _embed(html: str, height: int) -> None:
    """把一段 HTML 嵌进页面。

    走 iframe 而不是 ``st.markdown``：内联 SVG 里的 ``<image href="data:...">``
    会被 markdown 的 HTML 清洗器摘掉，预览里就少一张胶图（导出仍是完整的）。
    新版 Streamlit 用 ``st.iframe``（``components.html`` 已废弃）；老版本回落，
    因为 ``requirements.txt`` 只要求 ``>=1.39``。
    """
    if hasattr(st, "iframe"):
        st.iframe(html, height=height)
    else:  # pragma: no cover - 只在 Streamlit < 1.50 上走到
        components.html(html, height=height, scrolling=True)


def _spec_for_upload(raw: bytes, name: str) -> Roadmap:
    """把上传的 JSON 变成 Roadmap。

    贴图路径按**当前工作目录**解析（而不是上传文件"所在目录"——上传的文件没有目录）。
    所以带图的上传稿要么把 ``assets/`` 放在项目根，要么改用示例里那份。
    """
    try:
        data = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise SpecError(f"{name} 不是合法 JSON：{exc}") from None
    roadmap = Roadmap.of(data)
    roadmap.base_dir = ""
    roadmap.validate()
    return roadmap


def _generated() -> Composed | None:
    """当前这张是不是"刚生成"的稿子（是就返回它，界面上要如实标注来源）。"""
    value = st.session_state.get("roadmap_generated")
    return value if isinstance(value, Composed) else None


def _load_current() -> tuple[Roadmap | None, str]:
    """取当前要渲染的 spec，返回 (roadmap, 错误说明)。

    优先级：上传的 spec > 刚生成的稿子 > 示例。上传排第一是因为"用户刚放进来一个
    文件"的意图最明确；生成之后会主动清掉上传口，避免刚生成的图被上一份上传盖住。
    """
    upload = st.session_state.get("roadmap_upload")
    if upload is not None:
        try:
            return _spec_for_upload(upload.getvalue(), upload.name), ""
        except SpecError as exc:
            return None, str(exc)

    made = _generated()
    if made is not None:
        return made.roadmap, ""

    picked = st.session_state.get("roadmap_example")
    examples = _example_names()
    filename = examples.get(picked) or next(iter(examples.values()), "")
    if not filename:
        return None, "仓库里没有示例 spec（data/examples/*.roadmap.json）"
    try:
        return load(_EXAMPLES_DIR / filename), ""
    except SpecError as exc:
        return None, str(exc)


def _stem(upload: object, examples: dict[str, str]) -> str:
    """下载文件名：上传的文件名 > 生成稿的标题 > 示例文件名。

    标题过 ``ascii_slug`` 是项目统一的规矩（中文名在 Windows + 部分浏览器上
    会变成乱码），所以中文标题会回落成 ``route``；要认得出是哪张图，改
    ``file_name`` 里那个 ``roadmap`` 后缀不比乱码强。
    """
    name = getattr(upload, "name", "") if upload is not None else ""
    if name:
        return Path(name).stem.replace(".roadmap", "")
    made = _generated()
    if made is not None:
        return ascii_slug(made.roadmap.title, fallback="route", limit=32)
    picked = examples.get(st.session_state.get("roadmap_example", ""), "route.roadmap.json")
    return Path(picked).stem.replace(".roadmap", "")


# ---------------------------------------------------------------- 从文字 / 草稿生成

#: 后台任务槽位（runner 里要登记过，侧栏才会显示"正在生成"）
_JOB = "roadmap"


@st.fragment(run_every=1.2)
def _watch_job() -> None:
    """任务在跑时每秒看一眼：跑完就把整页重画一次（预览要换掉）。

    为什么单独一个 fragment：整页重跑会把用户正在读的东西冲掉，而"生成"要等
    几十秒 —— 中间这段时间页面必须是活的，又不能每秒抖一下。
    """
    if not runner.live_card(_JOB):
        st.rerun(scope="app")


def _collect_job() -> None:
    """把跑完的任务收进会话（成功存稿，失败存原因），然后重画整页。"""
    done = runner.take(_JOB)
    if done is None:
        return
    view = done.snapshot()
    if view.status == "failed":
        reason = view.error or "生成失败"
        # 把底层异常名去掉一半：终端用户不需要看 ReadTimeout 的类名全称
        st.session_state["roadmap_error"] = reason.split(": ", 1)[-1]
    elif view.status == "cancelled":
        st.session_state["roadmap_error"] = "这次生成被停掉了，没有产出。"
    else:
        st.session_state["roadmap_generated"] = done.result
        st.session_state.pop("roadmap_error", None)
        # 生成稿要盖住之前上传的 spec，否则用户会以为"生成了但图没变"
        st.session_state.pop("roadmap_upload", None)
    st.rerun()


def _draft_title(text: str, image: object) -> str:
    """任务标题（侧栏那张卡上显示的"在生成 xxx"）。"""
    if image is not None:
        return getattr(image, "name", "草稿")
    first = next((line.strip() for line in text.splitlines() if line.strip()), "路线图")
    return first[:16]


def _compose_panel() -> None:
    """输入区：贴一段话 / 传一张草稿 → 后台生成 → 回来当预览稿。"""
    c.section("① 让它替你排", "一个想法、一段流程、一张草稿，都可以直接变成这张图")

    running = False
    if runner.job_of(_JOB) is not None:
        if runner.running(_JOB):
            # 画卡，但**不 return**：这一帧要是把输入框漏掉，Streamlit 会清掉它的
            # widget 状态，生成完回来文字框就空了 —— 用户根本认不出刚才写的是什么。
            _watch_job()
            running = True
        else:
            # 已经跑完但还没被收走：这一次渲染就收掉。
            # 不把"收结果"只挂在那个每秒轮询的 fragment 上 —— 只要页面重跑一次
            # （切页回来、点了别的按钮、侧栏跳转）结果就该落地，不该等定时器。
            _collect_job()
            return

    from inputs.roadmap_templates import load_template  # noqa: PLC0415

    templates = list_templates()
    choices: dict[str, str | None] = {
        "AI 自动做新模板（推荐）": AUTO,
        "不套模板（模型自由排版）": None,
    }
    for item in templates:
        choices[f"{item.name} · {item.category}"] = item.id
    picked = st.selectbox(
        "版式模板",
        list(choices),
        key="roadmap_template",
        help="默认让 AI 分析内容后现场设计一套新模板；也可以自己指定一套，或让模型自由排版。",
    )
    template_id = choices[picked]
    auto = template_id == AUTO
    template = None
    if not auto and template_id:
        try:
            template = load_template(template_id)
        except (ValueError, SpecError) as exc:
            # catalog 里登记了、文件却被人删了：不能让整页崩掉，
            # 如实说清楚并退回"不套模板"继续出图。
            st.error(f"这套模板的文件读不了：{exc}。这次按「不套模板」继续。")
    if template is not None:
        with st.expander("看看这个模板长什么样"):
            st.caption(template.subtitle)
            _embed(
                '<div style="background:#fff;padding:8px;border-radius:8px">'
                + _fluid(svg_document(template))
                + "</div>",
                height=260,
            )

    col_text, col_img = st.columns([1.7, 1], gap="large")
    with col_text:
        text = st.text_area(
            "贴一段想法 / 流程 / 方法描述",
            key="roadmap_text",
            height=150,
            placeholder=(
                "例：\n蛋白表达纯化\n"
                "第一步、过夜培养：菌液 1:100 转接，37℃ 摇培至 OD600 0.6\n"
                "第二步、诱导表达：加 IPTG 至 0.5 mM，16℃ 诱导 16 h"
            ),
            help="按编号写步骤最省事；也可以直接写成一段话，模型会自己分阶段",
        )
    with col_img:
        shot = st.file_uploader(
            "或者传一张草稿照片",
            type=["png", "jpg", "jpeg"],
            key="roadmap_draft",
            help="手写框图 / 白板照片都行。需要配置视觉模型 key",
        )
        st.caption("文字走语言模型，草稿走视觉模型。没配 key 时先排一张「骨架稿」——**顺序对、结构要自己看一眼**。")

    error = st.session_state.get("roadmap_error")
    if error:
        st.error(f"这次没生成出来：{error}")
        if st.button("知道了", key="roadmap_error_ok"):
            st.session_state.pop("roadmap_error", None)
            st.rerun()

    ready = bool(text.strip()) or shot is not None
    if st.button(
        "生成路线图 →", type="primary", disabled=not ready or running, width="stretch"
    ):
        payload_image = shot.getvalue() if shot is not None else None
        payload_name = getattr(shot, "name", "草稿")
        body = text

        def _work(job: runner.Job) -> Composed:
            chosen = template
            if auto:
                job.note("正在按内容设计新模板……")
                image_url = None
                if payload_image is not None:
                    from inputs.vlm_reader import encode_image_file  # noqa: PLC0415

                    image_url = encode_image_file(payload_image, 1800)
                decision = generate(text=body, image_url=image_url)
                chosen = decision.template

            if payload_image is not None:
                job.note("正在按模板填内容……")
                made = compose_from_image(payload_image, payload_name, template=chosen)
            else:
                job.note("正在按模板填内容……")
                made = compose(body, template=chosen)

            if auto:
                return replace(
                    made,
                    template_name=decision.name,
                    template_reason=decision.reason,
                    template_new=decision.created_new,
                )
            return made

        st.session_state.pop("roadmap_error", None)
        runner.clear(_JOB)
        runner.submit(
            _JOB, runner.KIND_GENERATE, title=_draft_title(body, shot), label="生成", work=_work
        )
        st.rerun()


def _split_lines(text: str) -> list[str]:
    """一段输入 → 逐行条目（空行丢掉）。正文与要点都按一行一条写。"""
    return [line.strip() for line in (text or "").splitlines() if line.strip()]


def _apply_text_edits(roadmap: Roadmap, source_key: str) -> Roadmap:
    """就地改字：结构取当前 roadmap，文字取输入框。

    为什么单独一份编辑稿而不是改 session_state 里的原稿：原稿可能是示例文件
    或刚生成的 ``Composed``，改了它，切页回来就再也回不到原始版本。这里每次
    rerun 都从原稿 ``dumps`` 一份 payload，只覆盖文字字段，再重新构造 —— 结构
    （列数、行数、每行列数、外观、贴图）一律沿用模板，编辑区动不了。

    widget 的 key 带上 ``source_key``：换一份图就是全新的 key，不需要手工重置
    一堆输入框；旧图的值自然消失。
    """
    prefix = f"rme::{source_key}::"
    payload = json.loads(dumps(roadmap))

    with st.expander("✏️ 改文字（逐格编辑，结构不变）", expanded=False):
        st.caption(
            "只改文字：图题、行标题、格内正文 / 要点、参数框。"
            "列数、行数、外观由模板钉死，要换结构请重新生成或换模板。"
        )
        payload["title"] = st.text_input(
            "图题", value=str(roadmap.title), key=prefix + "title"
        )
        payload["subtitle"] = st.text_area(
            "副标题（用 · 分隔）", value=str(roadmap.subtitle), key=prefix + "subtitle", height=68
        )
        payload["footnote"] = st.text_input(
            "收束链（脚注）", value=str(roadmap.footnote), key=prefix + "footnote"
        )

        for i, row in enumerate(roadmap.rows):
            with st.expander(f"第 {i + 1} 行 · {row.title}", expanded=False):
                payload["rows"][i]["title"] = st.text_input(
                    f"第 {i + 1} 行标题", value=row.title, key=prefix + f"r{i}_title"
                )
                for j, cell in enumerate(row.cells):
                    if cell is None:
                        continue
                    column = roadmap.columns[j].title if j < len(roadmap.columns) else f"第 {j + 1} 列"
                    with st.container(border=True):
                        st.caption(f"第 {j + 1} 列 · {column}")
                        cell_data = payload["rows"][i]["cells"][j]
                        cell_data["header"] = st.text_input(
                            f"第 {i + 1} 行·第 {j + 1}列 引导词",
                            value=cell.header, key=prefix + f"r{i}c{j}_header",
                        )
                        cell_data["paragraphs"] = _split_lines(
                            st.text_area(
                                f"第 {i + 1} 行·第 {j + 1}列 正文（一行一段）",
                                value="\n".join(cell.paragraphs),
                                key=prefix + f"r{i}c{j}_paragraphs", height=100,
                            )
                        )
                        cell_data["bullets"] = _split_lines(
                            st.text_area(
                                f"第 {i + 1} 行·第 {j + 1}列 要点（一行一条）",
                                value="\n".join(cell.bullets),
                                key=prefix + f"r{i}c{j}_bullets", height=100,
                            )
                        )
                if row.note is not None:
                    note = payload["rows"][i]["note"]
                    note["title"] = st.text_input(
                        f"第 {i + 1} 行 参数框标题",
                        value=row.note.title, key=prefix + f"r{i}_note_title",
                    )
                    note["items"] = _split_lines(
                        st.text_area(
                            f"第 {i + 1} 行 参数（一行一条）",
                            value="\n".join(row.note.items),
                            key=prefix + f"r{i}_note_items", height=80,
                        )
                    )

    try:
        edited = Roadmap.of(payload)
        # dumps() 不带 base_dir（那是本机文件系统的事，不该写进 JSON）；
        # 重建时必须把原稿的目录带回来，否则带贴图的稿子会在 validate() 里
        # 找不到相对路径的图，整张编辑稿被当成非法丢掉。
        edited.base_dir = roadmap.base_dir
        edited.validate()
    except SpecError as exc:
        # 改空了一整行之类的错误：说清楚，预览继续用原稿，不白屏
        st.error(f"改字后的内容不合法：{exc}。已继续显示改之前的版本。")
        return roadmap
    return edited


def _draft_banner() -> None:
    """告诉用户"现在这张是生成的"，以及它是模型排的还是骨架。"""
    made = _generated()
    if made is None:
        return
    if made.template_name:
        st.caption(
            f"AI 做了「{made.template_name}」：{made.template_reason}"
            + ("（这是本次新生成的模板，已存进模板库）" if made.template_new else "")
        )
    if made.source == "llm":
        st.caption(
            f"当前这张是刚生成的草稿（{len(made.roadmap.rows)} 步）。"
            "文字和分栏可以直接改下面的 spec，改完从上传口放回来即可。"
        )
        return
    st.warning(made.warning or "这张是按句子顺序排的骨架稿，结构要自己看一眼。")
    with st.expander("骨架稿是什么"):
        st.markdown(
            "没有模型 key 时，系统会把**句子顺序**当成步骤顺序排一张单列图：\n\n"
            "- 序号 / 短横线开头的行 → 一步；缩进的短句 → 这一步的要点\n"
            "- 括号里的数字（`5000 rpm`、`16 h`）→ 右侧参数框\n"
            "- 它**不会**替你分阶段、也不会提炼——那是模型干的活\n\n"
            "配上 key（设置页）再生成一次，就会识别出通道与阶段，排成矩阵。"
        )


def render() -> None:
    state.ensure()
    examples = _example_names()

    c.hero(
        "技术路线图",
        "贴一段想法、一段流程，或者一张草稿 —— 直接出这张图：装置链、参数框、分叉、真实影像，矢量 SVG。",
        meta=[("矢量输出 · 可直接插 Word / LaTeX", "ok"),
              (f"{len(list_templates())} 套版式模板 · 18 套外观", "mute")],
    )

    if not examples:
        c.empty_state("没有可用的示例", "data/examples/ 下需要有 .roadmap.json")
        return

    _compose_panel()
    _draft_banner()

    c.section("② 也可以直接挑一张 · 或上传自己的 spec", "")
    col_src, col_style, col_size = st.columns([1.4, 1.3, 0.9])
    with col_src:
        st.selectbox(
            "内容",
            list(examples),
            key="roadmap_example",
            help="示例都在 data/examples/；自己写的 spec 用下面的上传口",
        )
        upload = st.file_uploader(
            "或上传 .roadmap.json",
            type=["json"],
            key="roadmap_upload",
            help="贴图路径按项目根目录解析；带图的稿子建议把 assets/ 放在根目录下",
        )

    # 先读 spec，再建另外两个控件：它们要按 spec 里写的外观和印刷宽度来初始化。
    # 列容器是上面一次 st.columns 建好的，所以"晚一点往里填"不会改变布局顺序。
    roadmap, error = _load_current()
    if error:
        st.error(f"这份 spec 有问题：{error}")
        return
    assert roadmap is not None
    if upload is not None:
        st.caption(f"当前用的是上传的 **{upload.name}**（清空上传框可切回示例）")
    pinned = str(getattr(roadmap, "style", "") or "auto")
    if pinned != "auto":
        st.caption(f"spec 里钉了外观 `{pinned}`；改上面「外观」会盖掉它，只是看效果")

    with col_style:
        options = _style_options()
        labels = list(options)
        current = st.session_state.get("roadmap_style_label")
        picked = st.selectbox(
            "外观",
            labels,
            index=labels.index(current) if current in labels else 0,
            key="roadmap_style_label",
            help="默认跟 spec 走（和命令行出图一致）；想试别的样子再选下面几档",
        )
        style_value = options[picked]

    # 印刷宽度跟着 spec 走：换了一份 spec 就重置成它写的 print_cm。
    # 不重置的话，页面会用上一份图的 17cm 去印一份 24cm 的稿子 —— 命令行和界面对不上。
    made = _generated()
    source_key = "|".join(
        [
            upload.name if upload else "",
            f"gen{id(made):x}" if made is not None else "",
            str(st.session_state.get("roadmap_example", "")),
        ]
    )
    if st.session_state.get("roadmap_cm_src") != source_key:
        st.session_state["roadmap_cm"] = float(roadmap.print_cm or 17.0)
        st.session_state["roadmap_cm_src"] = source_key
    with col_size:
        st.number_input(
            "印刷宽度 (cm)",
            min_value=5.0,
            max_value=60.0,
            step=0.5,
            key="roadmap_cm",
            help="只影响印出来多大，不影响画布坐标系；默认取 spec 里的 print_cm",
        )

    try:
        style = style_for(roadmap, style_value)
    except ValueError as exc:
        st.error(f"外观不合法：{exc}")
        return
    roadmap.print_cm = float(st.session_state.get("roadmap_cm") or 0)

    # 就地改字：只换文字，结构仍来自原稿；改后的稿子直接用于预览和导出
    roadmap = _apply_text_edits(roadmap, source_key)
    roadmap.print_cm = float(st.session_state.get("roadmap_cm") or 0)

    try:
        svg = svg_document(roadmap, style)
        info = physical(roadmap, style=style)
        doc_w, doc_h = measure(roadmap, style)
    except SpecError as exc:
        st.error(f"渲染失败：{exc}")
        return

    c.metrics([
        {"label": "版式", "value": style.layout, "hint": style.name},
        {"label": "内容", "value": f"{len(roadmap.columns)} 列 × {len(roadmap.rows)} 行",
         "hint": f"{len(roadmap.panels)} 张表头"},
        {"label": "画布", "value": f"{doc_w:.0f} × {doc_h:.0f}", "hint": "设计单位"},
        {"label": "印刷", "value": f"{info['width_cm']:.1f} × {info['height_cm']:.1f} cm",
         "hint": f"正文约 {info['body_pt']:.1f}pt"},
    ])

    if info["body_pt"] < 6.0:
        st.warning(
            f"正文只有 {info['body_pt']:.1f}pt，印出来看不清。把「印刷宽度」调大，"
            "或者减一列 / 减一行 —— 改画布宽度没用，版式内部是等比的。"
        )
    if info["height_cm"] > 24.0:
        st.warning(
            f"整图高 {info['height_cm']:.1f}cm，A4 竖排一页放不下（可用约 24cm）："
            "要么拆成两张图，要么按横排 / 单页大图整幅缩印（字也会跟着小）。"
        )

    c.section("预览", f"{style.name} · {style.layout}")
    view_h = max(420, min(980, int(1000 * doc_h / max(doc_w, 1))))
    _embed(
        '<div style="background:#fff;padding:10px;border-radius:10px">' + _fluid(svg) + "</div>",
        height=view_h,
    )

    c.section("导出", "SVG 可直接插 Word / LaTeX；JSON 是你手改内容的入口")
    payload = dumps(roadmap)
    stem = _stem(upload, examples)
    col_svg, col_json = st.columns(2)
    with col_svg:
        st.download_button(
            "下载 SVG",
            data=svg.encode("utf-8"),
            file_name=f"{stem}.svg",
            mime="image/svg+xml",
            type="primary",
            width="stretch",
        )
    with col_json:
        st.download_button(
            "下载 spec（改文字用）",
            data=payload.encode("utf-8"),
            file_name=f"{stem}.roadmap.json",
            mime="application/json",
            width="stretch",
            help="改完再从上面的上传口放回来，外观指纹会跟着内容一起变",
        )

    with st.expander("这份 spec 的 JSON"):
        st.code(payload, language="json")
