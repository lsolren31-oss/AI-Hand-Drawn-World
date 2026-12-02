
from __future__ import annotations

import streamlit as st

# set_page_config 必须是第一条 Streamlit 指令，晚一步就会抛异常
st.set_page_config(
    page_title="Sketch2World · 手绘成世界",
    page_icon="✦",
    layout="wide",
    initial_sidebar_state="expanded",
)

from config import get_settings  # noqa: E402
from interface import components as c  # noqa: E402
from interface import runner, state, theme  # noqa: E402
from interface.execution_page import render as render_execution  # noqa: E402
from interface.mock_service import MockAppService  # noqa: E402
from interface.project_io import OpenProjectError, open_project  # noqa: E402
from interface.roadmap_page import render as render_roadmap  # noqa: E402
from interface.settings_page import render as render_settings  # noqa: E402
from interface.upload_page import render as render_upload  # noqa: E402
from storage import project_store as store  # noqa: E402

SERVICE = MockAppService()   # 真实 AppService + 失败降级（D9 默认）


state.ensure()
if st.session_state.get("service") is None:
    st.session_state["service"] = SERVICE

theme.inject(theme.current_mode())

PAGES = [
    # 上传 / 识别排第一、也是默认页：识别结果、人工校正、诊断与报告都内嵌在这一页。
    ("上传 / 识别", "upload", ":material/upload_file:", render_upload, True),
    ("技术路线图", "roadmap", ":material/schema:", render_roadmap, False),
    ("流程展示", "execution", ":material/play_circle:", render_execution, False),
    ("设置", "settings", ":material/settings:", render_settings, False),
]




def _sidebar_brand() -> None:
    c.render_html(
        '<div class="s2w-brand">'
        '<div class="s2w-mark">S2W</div>'
        '<div class="s2w-brand-name">Sketch2World</div>'
        "</div>"
    )


def _sidebar_status() -> None:
    svc = st.session_state.get("service")
    graph = state.graph()
    settings = get_settings()

    degradations = getattr(svc, "degradations", [])
    fallback_count = getattr(svc, "degradation_count", len(degradations))
    service_cell = "<b>真实引擎</b>"
    if fallback_count:
        service_cell += f" · 兜底 {fallback_count} 次"

    rows = [
        f"{service_cell} · LLM {'已配置' if settings.llm_ready else '未配置'}",
    ]
    if graph is None:
        rows.append("当前图　<b>空</b>")
    else:
        review = " · 待校正" if graph.provenance.needs_review else ""
        rows.append(f"<b>{c.esc(graph.name)}</b>{review}")
        rows.append(f"{len(graph.nodes)} 节点 / {len(graph.edges)} 边")
    if st.session_state.get("project_id"):
        rows.append(f"存档　{c.esc(st.session_state['project_id'])}")
    if not settings.llm_ready:
        rows.append('没配 key　→ 左侧「设置」')
    if degradations:
        rows.append(f"最近　{c.esc(degradations[-1])}")

    c.render_html(f'<div class="s2w-side-card">{"<br>".join(rows)}</div>')


def _open_project(project_id: str) -> None:
    """打开存档并接进会话；打不开就把原因摆在侧边栏，不让它变成一屏栈。

    真正"先严格、再草稿"的判定在 ``project_io.open_project`` 里 —— 那边被测到了，
    页面这层只负责展示。
    """
    try:
        graph, origin, note = open_project(state.service(), project_id)
    except OpenProjectError as exc:
        st.error(str(exc))
        return

    state.set_graph(graph, origin=origin)
    st.session_state["project_id"] = project_id
    st.session_state["project_name"] = graph.name
    if note:
        st.warning(note, icon="📝")
    st.toast(f"已打开「{graph.name}」", icon="📂")
    st.rerun()


def _sidebar_history() -> None:
    projects = store.list_projects()
    with st.expander(f"历史项目（{len(projects)}）", expanded=False):
        if not projects:
            st.caption("还没有保存过项目。校正页点「保存为项目」即可留档。")
            return
        labels = {
            f"{row['name']} · {row['updated_at']}": row["id"] for row in projects[:20]
        }
        picked = st.selectbox("选择项目", list(labels))
        col_open, col_del = st.columns(2)
        if col_open.button("打开", width="stretch"):
            _open_project(labels[picked])
        if col_del.button("删除", width="stretch"):
            store.delete(labels[picked])
            st.toast("已删除", icon="🗑️")
            st.rerun()


def _sidebar_footer() -> None:
    if st.button("清空当前图", width="stretch"):
        state.clear_graph()
        st.toast("已清空", icon="🧹")
        st.rerun()


def build_sidebar() -> None:
    with st.sidebar:
        _sidebar_brand()
        _sidebar_status()
        runner.sidebar_status()
        _sidebar_history()
        _sidebar_footer()




def _run() -> None:
    build_sidebar()

    try:
        pages = [
            st.Page(
                func,
                title=title,
                icon=icon,
                url_path=url_path,
                default=is_default,
            )
            for title, url_path, icon, func, is_default in PAGES
        ]
        # 页面之间互相跳转要用到 st.Page 对象（例如"识别完去流程展示"），
        # 按 url_path 登记在会话里，state.goto() 按名字取。
        st.session_state["_nav"] = {item[1]: page for item, page in zip(PAGES, pages, strict=True)}
        st.navigation(pages).run()
    except AttributeError:
        titles = [p[0] for p in PAGES]
        picked = st.sidebar.radio("页面", titles, label_visibility="collapsed")
        dict(zip(titles, PAGES, strict=True))[picked][3]()


_run()
