"""可点的流程图：点哪个框，就选中哪个框（校正页"在图上直接改"的底座）。

## 为什么不用原生控件拼

`st.image` 收不到点击，`st.data_editor` 只能改表。想在图上点一下就把那个框
拿出来改，需要一个能"从浏览器回传一个值"的控件 —— Streamlit 1.67 起的
``st.components.v2`` 正好给了：JS 里 ``setTriggerValue("node", id)``，
Python 这边 ``result.node`` 就是那个 id，不用打包前端、不用 React。

## 约定

- 组件只负责**画**和**报点击**，一个字的业务逻辑都不放，方便单独测。
- 图还是 ``components.graph_svg(clickable=True)`` 画的 —— 和只读预览同一套
  布局算法，不会出现"预览一个样、改的时候另一个样"。
- 组件在 AppTest 里渲染成 ``UnknownElement``（不报错、也点不动），所以页面
  测试一律用"预置 ``session_state["editor_selected"]``"来验下半段。
"""

from __future__ import annotations

from typing import Any

import streamlit as st

__all__ = ["canvas", "selected_node", "svg_for_canvas"]

_HTML = '<div id="root"></div>'

#: 悬停给一点光，让人知道"这个是能点的"。点在服务端重建高亮环，见 ``selected_node``。
_CSS = """
#root { width: 100%; overflow-x: auto; overflow-y: hidden; padding: 6px 16px 4px 4px; }
#root svg { display: block; }
.s2w-node { cursor: pointer; }
.s2w-node:hover { filter: brightness(1.14) drop-shadow(0 0 5px rgba(110, 168, 255, 0.7)); }
/* 横向滚动条做细做淡：默认那条又粗又灰，压在节点边上很扎眼 */
#root::-webkit-scrollbar { height: 8px; }
#root::-webkit-scrollbar-thumb { background: rgba(128, 128, 128, 0.4); border-radius: 4px; }
#root::-webkit-scrollbar-thumb:hover { background: rgba(128, 128, 128, 0.6); }
#root::-webkit-scrollbar-track { background: transparent; }
"""

#: 只做两件事：把 SVG 塞进去、给每个节点绑 click。用事件委托也一样，
#: 但直接绑更省事——SVG 每次重画整块替换，旧监听自然消失。
_JS = """
export default function (component) {
    const { data, setTriggerValue, parentElement } = component;
    const root = parentElement.querySelector("#root");
    if (!root) return;
    root.innerHTML = (data && data.svg) || "";
    root.querySelectorAll("[data-node]").forEach((el) => {
        el.addEventListener("click", (event) => {
            event.stopPropagation();
            setTriggerValue("node", el.getAttribute("data-node"));
        });
    });
}
"""


def _mount() -> Any:
    """注册（并在需要时重新注册）组件，返回可调用的挂载命令。

    放在函数里而不是模块级：``st.components.v2`` 要求"注册时能拿到当前运行时"，
    模块级 import 时可能还没有运行时（AppTest 每次新建一个）。
    """
    return st.components.v2.component("s2w_graph_edit", html=_HTML, css=_CSS, js=_JS)


def canvas(svg: str, *, key: str, height: int | None = None) -> str | None:
    """挂上画布，返回**这一轮**被点中的节点 id（没人点就是 None）。

    ``height`` 由调用方按图的实际高度算（见 ``c.natural_height``）：给死值会让
    小图留一大片空白、大图把下面的编辑面板顶出屏幕。
    """
    if not svg:
        st.caption("这张图还没有节点，先加一个步骤。")
        return None
    result = _mount()(
        data={"svg": svg},
        key=key,
        height=height or "content",
        on_node_change=lambda: None,
    )
    return getattr(result, "node", None)


def svg_for_canvas(graph: Any, selected: str | None) -> str:
    """校正用的 SVG：可点、隐藏内部编号（那行 ``n3`` 是给对照事件流的人看的）。"""
    from interface import components as c  # noqa: PLC0415 - 避免循环导入

    if graph is None or not getattr(graph, "nodes", None):
        return ""
    mode = None
    try:
        from interface import theme  # noqa: PLC0415

        mode = theme.current_mode()
    except Exception:  # noqa: BLE001 - 主题拿不到就用默认配色，不该因此出不了图
        mode = None
    return c.graph_svg(graph, highlight=selected, mode=mode, clickable=True, show_ids=False)


def selected_node(result: str | None, current: str | None, node_ids: set[str]) -> str | None:
    """把"这一轮点到谁"折成新的选中项。

    - 点了一个还在的节点 → 换成它；
    - 图和点对不上（草稿里刚删掉它）→ 保持原样，别让面板突然空掉；
    - 什么都没点 → 保留上一次的选择（重跑别把人正在改的那张卡甩掉）。
    """
    if not result:
        return current
    return result if result in node_ids else current
