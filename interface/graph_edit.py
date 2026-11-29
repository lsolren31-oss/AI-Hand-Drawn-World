"""可点的流程图画布：**自动适应宽度**、可缩放、可拖动。

## 为什么要自己写一层壳

原始实现把 SVG 按 1 图单位 = 1px 画出来（``min-width`` 顶住），再塞进一个固定
高度的组件里。图比容器宽就是双向滚动条，加固定高度裁切 —— 看上去像"渲染坏了"。
这里改成：**默认按容器宽度等比缩放**（图自己变大变小），需要看细节时滚轮放大，
放大后按住空格拖动即可平移到想看的位置。

## 为什么不用原生控件拼

`st.image` 收不到点击，`st.data_editor` 只能改表。想在图上点一下就把那个框
拿出来改，需要一个能"从浏览器回传一个值"的控件 —— Streamlit 1.67 起的
``st.components.v2`` 正好给了：JS 里 ``setTriggerValue("node", id)``，
Python 这边 ``result.node`` 就是那个 id，不用打包前端、不用 React。

## 交互约定

- **默认 = 适应宽度**：容器多宽，图就多宽，高度等比跟上；侧栏收起 / 窗口拉宽
  都会自动重算（ResizeObserver），不需要用户点任何东西。
- 右下角工具条：`−` / `适应` / `+` / `100%`。「适应」回到默认，`100%` 是 1:1。
- **鼠标滚轮直接缩放**（以指针为中心），不要求按 Ctrl —— 走到图上的人就是想看图，
  多一个修饰键等于多一道门槛。
- **平移用空格 + 拖动**（或中键拖动），和 Figma / PS 一致。左键直接拖不搬画布，
  那个手势留给"点选节点"；否则手一抖就从"选中"变成"挪图"。
- 双击在「适应 ↔ 100%」之间切。
- 工具条右侧 `PNG` / `JPG` 直接下载位图（浏览器端把 SVG 画进 canvas，2 倍分辨率，
  自带主题底色）。SVG 走页面上的「下载 SVG」按钮，留给要矢量的人。
- 缩放范围 15%~300%：再小字就看不清了，再大只是把人推出屏幕。

## 约定

- 组件只负责**画、缩放、报点击**，一个字的业务逻辑都不放，方便单独测。
- 图还是 ``components.graph_svg(clickable=True, fluid=True)`` 画的 —— 和只读预览
  同一套布局算法，不会出现"预览一个样、改的时候另一个样"。
- 组件在 AppTest 里渲染成 ``UnknownElement``（不报错、也点不动），所以页面
  测试一律用"预置 ``session_state["editor_selected"]``"来验下半段。
"""

from __future__ import annotations

from typing import Any

import streamlit as st

__all__ = ["canvas", "selected_node", "svg_for_canvas", "viewer"]

#: 工具条压在画布右下角，不占高度；舞台自己撑满，高度由内容决定（"content"）。
_HTML = """
<div id="root">
  <div id="stage"></div>
  <div id="bar" role="toolbar" aria-label="缩放与导出">
    <button type="button" data-act="out" aria-label="缩小">−</button>
    <button type="button" data-act="fit" aria-label="适应宽度">适应</button>
    <button type="button" data-act="in" aria-label="放大">+</button>
    <button type="button" data-act="one" id="pct" aria-label="原始大小">100%</button>
    <span id="sep" aria-hidden="true"></span>
    <button type="button" data-act="png" aria-label="下载 PNG 图片">PNG</button>
    <button type="button" data-act="jpg" aria-label="下载 JPG 图片">JPG</button>
  </div>
</div>
"""

_CSS = """
#root { position: relative; width: 100%; }
#stage {
  width: 100%;
  overflow: auto;
  padding: 6px;
  border: 1px solid rgba(148, 163, 184, 0.16);
  border-radius: 12px;
  background: rgba(255, 255, 255, 0.014);
  cursor: default;
  overscroll-behavior: contain;
  scrollbar-width: thin;
}
/* 抓手只在"按了空格"或"真的在拖"的时候出现 —— 平时显示 grab 会让人误以为
   左键一拖就能搬，而那个手势是留给点选的。 */
#stage.pan-ready { cursor: grab; }
#stage.grabbing { cursor: grabbing; }
#stage svg { display: block; margin: 0 auto; }
/* 拖动时别让浏览器顺手选中文字/图片 */
#stage.grabbing * { user-select: none; }
.s2w-node { cursor: pointer; }
.s2w-node:hover { filter: brightness(1.14) drop-shadow(0 0 5px rgba(110, 168, 255, 0.7)); }

/* 横向滚动条做细做淡：默认那条又粗又灰，压在节点边上很扎眼 */
#stage::-webkit-scrollbar { width: 8px; height: 8px; }
#stage::-webkit-scrollbar-thumb { background: rgba(128, 128, 128, 0.35); border-radius: 4px; }
#stage::-webkit-scrollbar-thumb:hover { background: rgba(128, 128, 128, 0.55); }
#stage::-webkit-scrollbar-track { background: transparent; }

/* 工具条：平时半透明，鼠标移到画布上才完全显形，不抢图的注意力 */
#bar {
  position: absolute;
  right: 10px;
  bottom: 8px;
  display: flex;
  align-items: center;
  gap: 2px;
  padding: 3px;
  border-radius: 999px;
  border: 1px solid rgba(148, 163, 184, 0.24);
  background: rgba(12, 16, 28, 0.82);
  box-shadow: 0 6px 18px rgba(0, 0, 0, 0.28);
  opacity: 0.45;
  transition: opacity 0.16s ease;
  z-index: 3;
}
#root:hover #bar, #bar:focus-within { opacity: 1; }
#bar button {
  min-width: 26px;
  height: 24px;
  padding: 0 6px;
  border: 0;
  border-radius: 999px;
  background: transparent;
  color: #cbd5e1;
  font-size: 12px;
  font-family: inherit;
  line-height: 1;
  cursor: pointer;
}
#bar button:hover { background: rgba(139, 92, 246, 0.28); color: #fff; }
#bar #pct { font-variant-numeric: tabular-nums; min-width: 46px; }
/* 缩放与导出之间的细竖线，两组功能分得开一点 */
#bar #sep {
  width: 1px; height: 14px; margin: 0 2px;
  background: rgba(148, 163, 184, 0.35);
}
"""

#: 只做四件事：塞 SVG → 算缩放 → 拖动平移 → 报点击。用事件委托，SVG 整块替换
#: 后不需要重新绑。
_JS = """
export default function (component) {
    const { data, setTriggerValue, parentElement } = component;
    const root = parentElement.querySelector("#root");
    if (!root) return;
    const stage = root.querySelector("#stage");
    const bar = root.querySelector("#bar");
    const pct = root.querySelector("#pct");

    stage.innerHTML = (data && data.svg) || "";
    const svg = stage.querySelector("svg");
    if (!svg) return;

    // 去掉服务端写死的 width/min-width，尺寸完全由这里接管（否则缩不下去）
    svg.removeAttribute("width");
    svg.removeAttribute("height");
    svg.style.minWidth = "0";
    svg.style.maxWidth = "none";

    const box = (svg.getAttribute("viewBox") || "0 0 1000 400")
        .trim().split(/[\\s,]+/).map(Number);
    const vw = box[2] || 1000;
    const vh = box[3] || 400;

    const MIN = 0.15;
    const MAX = 3;
    // 外框高度只跟"适应宽度时的图高"有关，缩放**不动它** —— 外框一跳，
    // 下面的编辑面板跟着跳，人眼会以为页面在抽。上下限防止极端图把页面拉走。
    const FRAME_MIN = 200;
    const FRAME_MAX = 460;
    let scale = 1;
    let mode = "fit";          // fit = 跟着容器走；manual = 用户自己定的
    let lastWidth = 0;

    function apply() {
        svg.style.width = (vw * scale) + "px";
        svg.style.height = (vh * scale) + "px";
        pct.textContent = Math.round(scale * 100) + "%";
    }

    function fitScale() {
        const avail = Math.max(160, stage.clientWidth - 12);
        return Math.min(1, Math.max(MIN, avail / vw));
    }

    // 框高 = 适应宽度后的图高（+内边距），只在"适应"和容器宽度变化时定一次。
    // 用固定像素高度写死，组件就不会因为内容变高变矮 —— 外框稳住，图在里面缩放。
    function sizeFrame() {
        const want = Math.round(vh * fitScale()) + 14;
        stage.style.height = Math.max(FRAME_MIN, Math.min(FRAME_MAX, want)) + "px";
    }

    function fit() {
        mode = "fit";
        scale = fitScale();
        apply();
        sizeFrame();
        stage.scrollLeft = 0;
        stage.scrollTop = 0;
    }

    // 以 (ax, ay) 为锚点缩放：锚点下的那块内容保持在原地，不然放大就"跑丢"了
    function zoomTo(next, ax, ay) {
        next = Math.min(MAX, Math.max(MIN, next));
        if (Math.abs(next - scale) < 0.0001) return;
        const prev = scale;
        const atX = ax === undefined ? stage.clientWidth / 2 : ax;
        const atY = ay === undefined ? stage.clientHeight / 2 : ay;
        const cx = stage.scrollLeft + atX;
        const cy = stage.scrollTop + atY;
        scale = next;
        mode = "manual";
        apply();
        stage.scrollLeft = cx * (next / prev) - atX;
        stage.scrollTop = cy * (next / prev) - atY;
    }

    // 容器宽度变了（侧栏收起、窗口拉伸）就重算：这一条就是"自己变大变小"
    const ro = new ResizeObserver(() => {
        const w = stage.clientWidth;
        if (w === lastWidth) return;   // 只认宽度变化，避免"改高度→再触发"的自我循环
        lastWidth = w;
        if (mode === "fit") { scale = fitScale(); apply(); }
        sizeFrame();
    });
    ro.observe(stage);

    // ---- 平移：空格 / 中键 + 拖动 ----
    // 左键直接拖**不搬画布** —— 那是"点选"的手势，一拖就动图等于点不准。
    // 空格当抓手是 Figma / PS 的习惯，中键是 CAD / 浏览器的习惯，两个都认。
    let drag = null;
    let suppressClick = false;
    let spaceHeld = false;
    let overStage = false;

    // 输入框里按空格是打字，不能拦（否则搜索框里打不出空格）
    const typing = (el) => !!el
        && (el.tagName === "INPUT" || el.tagName === "TEXTAREA" || el.isContentEditable);
    const paintCursor = () => {
        stage.classList.toggle("pan-ready", spaceHeld && overStage && !drag);
    };

    stage.addEventListener("pointerenter", () => { overStage = true; paintCursor(); });
    stage.addEventListener("pointerleave", () => { overStage = false; paintCursor(); });

    document.addEventListener("keydown", (e) => {
        if (e.code !== "Space" || !overStage || typing(e.target)) return;
        spaceHeld = true;
        paintCursor();
        e.preventDefault();   // 否则页面会跟着空格往下滚
    }, true);
    document.addEventListener("keyup", (e) => {
        if (e.code !== "Space") return;
        spaceHeld = false;
        paintCursor();
    }, true);
    window.addEventListener("blur", () => { spaceHeld = false; paintCursor(); });

    stage.addEventListener("pointerdown", (e) => {
        // 每次按下都清掉上一轮的"吞点击"标记：万一上一轮松手在画布外（click 没派发），
        // 标记会留着把下一次真正的点选吃掉。
        suppressClick = false;
        const wantPan = e.button === 1 || (e.button === 0 && spaceHeld);
        if (!wantPan) return;
        e.preventDefault();
        drag = { x: e.clientX, y: e.clientY, sl: stage.scrollLeft, st: stage.scrollTop, moved: false };
        stage.classList.add("grabbing");
        paintCursor();
        // 合成的 PointerEvent 没有真实 pointerId，setPointerCapture 会抛；
        // 捕获失败不影响拖动（只是离开元素后可能丢事件），吞掉即可。
        try { if (stage.setPointerCapture) stage.setPointerCapture(e.pointerId); } catch (_) {}
    });

    stage.addEventListener("pointermove", (e) => {
        if (!drag) return;
        const dx = e.clientX - drag.x;
        const dy = e.clientY - drag.y;
        if (Math.abs(dx) + Math.abs(dy) > 3) drag.moved = true;
        stage.scrollLeft = drag.sl - dx;
        stage.scrollTop = drag.st - dy;
    });

    function endDrag() {
        if (!drag) return;
        suppressClick = drag.moved;
        drag = null;
        stage.classList.remove("grabbing");
        paintCursor();
    }
    stage.addEventListener("pointerup", endDrag);
    stage.addEventListener("pointercancel", endDrag);
    stage.addEventListener("pointerleave", endDrag);

    // ---- 点击选节点（拖动过就不算点击）----
    stage.addEventListener("click", (e) => {
        if (suppressClick) { suppressClick = false; return; }
        const el = e.target.closest("[data-node]");
        if (!el) return;
        e.stopPropagation();
        setTriggerValue("node", el.getAttribute("data-node"));
    });

    // ---- 滚轮缩放：指针停在哪就以哪为中心 ----
    // 不去判断 Ctrl：走到图上的人就是想看图，多一个修饰键等于多一道门槛。
    // 代价是滚轮被这里吃掉，所以画布给了自己的滚动条 + 拖动平移，页面还能
    // 用画布外的区域滚 —— 比"滚了半天图纹丝不动"好。
    stage.addEventListener("wheel", (e) => {
        e.preventDefault();
        const rect = stage.getBoundingClientRect();
        const k = e.deltaY < 0 ? 1.12 : 1 / 1.12;
        zoomTo(scale * k, e.clientX - rect.left, e.clientY - rect.top);
    }, { passive: false });

    // ---- 导出 PNG / JPG ----
    // 不在服务端光栅化：浏览器自己就能把 SVG 画进 canvas，图是矢量 + 内联样式，
    // 所以 2 倍图照样清晰，也不用为了出图去装 cairo / Pillow 那一套
    // （那也正是当初只给 SVG 的理由，见 docs/已知边界.md #27）。
    function safeStem() {
        const raw = String((data && data.stem) || "flow").trim() || "flow";
        return raw.replace(/[\\\\/:*?"<>|]+/g, "_").slice(0, 60);
    }

    function exportImage(kind) {
        const bg = (data && data.bg) || "#0B1020";
        const clone = svg.cloneNode(true);
        clone.removeAttribute("style");
        clone.setAttribute("width", vw);
        clone.setAttribute("height", vh);
        // 导出的图要自带底色：深色节点落在透明/白底上会糊成一片
        const rect = document.createElementNS("http://www.w3.org/2000/svg", "rect");
        rect.setAttribute("x", box[0]);
        rect.setAttribute("y", box[1]);
        rect.setAttribute("width", vw);
        rect.setAttribute("height", vh);
        rect.setAttribute("fill", bg);
        clone.insertBefore(rect, clone.firstChild);

        const markup = new XMLSerializer().serializeToString(clone);
        const url = URL.createObjectURL(
            new Blob([markup], { type: "image/svg+xml;charset=utf-8" }));
        const image = new Image();
        image.onload = () => {
            const k = 2;                       // 固定 2 倍：投屏、插文档都够清楚
            const canvas = document.createElement("canvas");
            canvas.width = Math.round(vw * k);
            canvas.height = Math.round(vh * k);
            const ctx = canvas.getContext("2d");
            const jpeg = kind === "jpg";
            if (jpeg) {                        // JPEG 没有透明通道，先铺底色
                ctx.fillStyle = bg;
                ctx.fillRect(0, 0, canvas.width, canvas.height);
            }
            ctx.drawImage(image, 0, 0, canvas.width, canvas.height);
            URL.revokeObjectURL(url);
            canvas.toBlob((blob) => {
                if (!blob) return;
                const link = document.createElement("a");
                link.href = URL.createObjectURL(blob);
                link.download = safeStem() + (jpeg ? ".jpg" : ".png");
                document.body.appendChild(link);
                link.click();
                link.remove();
                setTimeout(() => URL.revokeObjectURL(link.href), 5000);
            }, jpeg ? "image/jpeg" : "image/png", 0.92);
        };
        image.onerror = () => URL.revokeObjectURL(url);
        image.src = url;
    }

    bar.addEventListener("click", (e) => {
        const button = e.target.closest("[data-act]");
        if (!button) return;
        const act = button.getAttribute("data-act");
        if (act === "in") zoomTo(scale * 1.2);
        else if (act === "out") zoomTo(scale / 1.2);
        else if (act === "one") zoomTo(1);
        else if (act === "png" || act === "jpg") exportImage(act);
        else fit();
    });

    // 双击 = 在「适应」和「100%」之间切
    stage.addEventListener("dblclick", () => {
        if (mode === "fit") zoomTo(1);
        else fit();
    });

    fit();
    // 首帧经常量不到真实宽度（组件刚挂上、外层还在排版），补两拍再定一次。
    // 这里只重算"适应"状态，用户已经开始手动缩放就不打扰他。
    requestAnimationFrame(() => {
        if (mode === "fit") fit();
        setTimeout(() => { if (mode === "fit") fit(); }, 120);
    });
}
"""


def _mount() -> Any:
    """注册（并在需要时重新注册）组件，返回可调用的挂载命令。

    放在函数里而不是模块级：``st.components.v2`` 要求"注册时能拿到当前运行时"，
    模块级 import 时可能还没有运行时（AppTest 每次新建一个）。
    """
    return st.components.v2.component("s2w_graph_canvas", html=_HTML, css=_CSS, js=_JS)


def _bg() -> str:
    """导出 PNG / JPG 时铺的底色：跟当前主题一致。

    不铺的话深色节点落在透明（或 JPEG 的白）底上会糊成一片 —— 那正是
    ``components.svg_document`` 存 SVG 时也要铺底色的原因。
    """
    try:
        from interface import theme  # noqa: PLC0415 - 避免循环导入

        return theme.palette(theme.current_mode())["bg"]
    except Exception:  # noqa: BLE001 - 主题拿不到就用深色默认值，不该因此导不出图
        return "#0B1020"


def canvas(
    svg: str,
    *,
    key: str,
    height: int | str | None = None,
    stem: str = "flow",
) -> str | None:
    """挂上画布，返回**这一轮**被点中的节点 id（没人点就是 None）。

    ``height`` 默认 ``"content"``：框高由组件按「适应宽度后的图高」写死，
    缩放时不再变。传整数则强制固定高度。
    ``stem`` 是导出 PNG / JPG 的文件名主干，用图名比 ``flow.png`` 好认。
    """
    if not svg:
        st.caption("这张图还没有节点，先加一个步骤。")
        return None
    result = _mount()(
        data={"svg": svg, "bg": _bg(), "stem": stem},
        key=key,
        height=height or "content",
        on_node_change=lambda: None,
    )
    return getattr(result, "node", None)


def viewer(svg: str, *, key: str, stem: str = "flow") -> None:
    """只读版画布：能缩放、能拖动、能导出 PNG/JPG，点节点不回传（预览卡用）。

    和校正页共用一套渲染与手势 —— 预览里看到的缩放比例、位置，进校正页
    是同一个起点，不会"预览一个样、改的时候另一个样"。
    """
    if not svg:
        return
    _mount()(data={"svg": svg, "bg": _bg(), "stem": stem}, key=key, height="content")


def svg_for_canvas(graph: Any, selected: str | None) -> str:
    """校正用的 SVG：可点、隐藏内部编号（那行 ``n3`` 是给对照事件流的人看的）。

    ``fluid=True`` 让 SVG 不自带像素宽度 —— 否则 JS 里设成 30% 也会被
    ``min-width`` 顶回去，缩放等于没生效。
    """
    from interface import components as c  # noqa: PLC0415 - 避免循环导入

    if graph is None or not getattr(graph, "nodes", None):
        return ""
    mode = None
    try:
        from interface import theme  # noqa: PLC0415

        mode = theme.current_mode()
    except Exception:  # noqa: BLE001 - 主题拿不到就用默认配色，不该因此出不了图
        mode = None
    return c.graph_svg(
        graph, highlight=selected, mode=mode, clickable=True, show_ids=False, fluid=True
    )


def selected_node(result: str | None, current: str | None, node_ids: set[str]) -> str | None:
    """把"这一轮点到谁"折成新的选中项。

    - 点了一个还在的节点 → 换成它；
    - 图和点对不上（草稿里刚删掉它）→ 保持原样，别让面板突然空掉；
    - 什么都没点 → 保留上一次的选择（重跑别把人正在改的那张卡甩掉）。
    """
    if not result:
        return current
    return result if result in node_ids else current
