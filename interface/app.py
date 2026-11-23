"""Sketch2World 界面入口（C1）。

启动::

    python main.py ui
    # 等价于：streamlit run interface/app.py

本文件只干四件事：**配置页面 → 注入主题 → 初始化服务与状态 → 挂六页路由**。
业务代码全在各自的页面文件里，这里不写任何识别 / 执行逻辑。

### 默认服务：真实引擎 + 兜底（D9 已切换）

```python
SERVICE = MockAppService()   # 真名：真实 AppService + 失败降级（历史名字没改，见 mock_service 文档）
# SERVICE = AppService()     # 裸门面，调试用：任何异常直接抛到页面，不给兜底
```

页面代码通过 ``state.service()`` 拿实例，**一行都不用动**（验收标准第 3 条）。
侧边栏会显示"真实引擎"；一旦某次调用真的降级成脚本数据，同一位置会标出
「兜底 N 次」与最近一次的原因 —— 静默降级等于骗人。
"""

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
from interface import state, theme  # noqa: E402
from interface.board_page import render as render_board  # noqa: E402
from interface.editor_page import render as render_editor  # noqa: E402
from interface.execution_page import render as render_execution  # noqa: E402
from interface.mock_service import MockAppService  # noqa: E402
from interface.project_io import OpenProjectError, open_project  # noqa: E402
from interface.report_page import render as render_report  # noqa: E402
from interface.upload_page import render as render_upload  # noqa: E402
from interface.workflow_builder import render as render_builder  # noqa: E402
from storage import project_store as store  # noqa: E402

# ---------------------------------------------------------------- 服务选择

SERVICE = MockAppService()   # 真实 AppService + 失败降级（D9 默认）
# SERVICE = AppService()     # 裸门面：调试用，任何异常会直接抛到页面（需同步 import）

# ---------------------------------------------------------------- 初始化

state.ensure()
if st.session_state.get("service") is None:
    st.session_state["service"] = SERVICE

theme.inject(theme.current_mode())

PAGES = [
    ("画板", "board", ":material/draw:", render_board, False),
    ("上传 / 识别", "upload", ":material/upload_file:", render_upload, True),
    ("人工校正", "editor", ":material/edit_note:", render_editor, False),
    ("工作流搭建", "builder", ":material/account_tree:", render_builder, False),
    ("执行回放", "execution", ":material/play_circle:", render_execution, False),
    ("诊断与报告", "report", ":material/description:", render_report, False),
]


# ---------------------------------------------------------------- 侧边栏


def _sidebar_brand() -> None:
    c.render_html(
        '<div class="s2w-brand">'
        '<div class="s2w-mark">S2W</div>'
        '<div><div class="s2w-brand-name">Sketch2World</div>'
        '<div class="s2w-brand-sub">Hand-drawn → Logic</div></div>'
        "</div>"
    )


def _sidebar_status() -> None:
    svc = st.session_state.get("service")
    graph = state.graph()
    settings = get_settings()

    # "真实引擎"是常态（D9 之后默认就走真实现）。会降级的只有"这次调用的数据来源"，
    # 所以命中兜底时**在同一行标出来**，而不是笼统地把服务整块标成"演示数据"。
    degradations = getattr(svc, "degradations", [])
    fallback_count = getattr(svc, "degradation_count", len(degradations))
    service_cell = "<b>真实引擎</b>"
    if fallback_count:
        service_cell += f" · 兜底 {fallback_count} 次"

    rows = [
        f"服务　 {service_cell}",
        f"LLM　 <b>{'已配置' if settings.llm_ready else '未配置'}</b>",
    ]
    if degradations:
        # 只显示最近一次：演示时要能当场说出"刚才那次为什么退回了脚本"
        rows.append(f"最近　 {c.esc(degradations[-1])}")
    if graph is None:
        rows.append("当前图 <b>空</b>")
    else:
        review = " · 待校正" if graph.provenance.needs_review else ""
        rows.append(f"当前图 <b>{c.esc(graph.name)}</b>")
        rows.append(f"规模　 {len(graph.nodes)} 节点 / {len(graph.edges)} 边{review}")
        rows.append(f"置信度 <b>{graph.provenance.confidence:.0%}</b>")
    if st.session_state.get("project_id"):
        rows.append(f"存档　 <b>{c.esc(st.session_state['project_id'])}</b>")

    c.render_html(
        '<div class="s2w-side-label">运行状态</div>'
        f'<div class="s2w-side-card">{"<br>".join(rows)}</div>'
    )


def _sidebar_samples() -> None:
    with st.expander("载入样例", expanded=state.graph() is None):
        samples = {
            "判断奇偶数（有分支）": "odd_even",
            "累加 1 到 n（有循环）": "sum_to_n",
            "判断素数（循环 + 嵌套分支）": "prime",
            "求阶乘（连乘）": "factorial",
            # 这三张专门用来看「数据结构」视图：执行回放时会画出栈 / 堆 / 链表
            "括号匹配（栈 · 看结构）": "stack_bracket",
            "大顶堆插入（堆 · 看结构）": "heap_insert",
            "链表遍历（链表 · 看结构）": "linked_max",
            "并行审批（工作流）": "diamond_parallel",
        }
        choice = st.selectbox("样例图", list(samples), label_visibility="collapsed")
        if st.button("载入这份样例", width="stretch"):
            from interface.mock_service import _load_fixture  # noqa: PLC0415 - 仅演示用

            graph = _load_fixture(samples[choice])
            state.set_graph(graph, origin="project")
            st.toast(f"已载入「{graph.name}」", icon="✅")
            st.rerun()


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
    c.render_html('<div class="s2w-side-label" style="margin-top:14px">快捷操作</div>')
    if st.button("清空当前图", width="stretch"):
        state.clear_graph()
        st.toast("已清空", icon="🧹")
        st.rerun()

    st.caption("演示脚本：上传 → 校正 → 执行回放 → 报告导出")


def build_sidebar() -> None:
    with st.sidebar:
        _sidebar_brand()
        _sidebar_status()
        _sidebar_samples()
        _sidebar_history()
        _sidebar_footer()


# ---------------------------------------------------------------- 路由


def _run() -> None:
    build_sidebar()

    try:
        # st.navigation 让每页有独立 URL，刷新不丢页（1.39+ 才有）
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
        # 页面之间互相跳转要用到 st.Page 对象（例如"识别完直接去校正"），
        # 按 url_path 登记在会话里，state.goto() 按名字取。
        st.session_state["_nav"] = {item[1]: page for item, page in zip(PAGES, pages, strict=True)}
        st.navigation(pages).run()
    except AttributeError:
        # 极端情况：Streamlit 版本过老没有 st.navigation，退回单选路由
        titles = [p[0] for p in PAGES]
        picked = st.sidebar.radio("页面", titles, label_visibility="collapsed")
        dict(zip(titles, PAGES, strict=True))[picked][3]()


_run()
