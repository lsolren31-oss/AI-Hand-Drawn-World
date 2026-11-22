"""会话状态中心（C）。

Streamlit 每次交互都会**把整个脚本从头跑一遍**，任何存在局部变量里的东西
（当前图、执行结果、回放游标）下一次点击就没了。所以状态必须统一放
``st.session_state``，而且**键名集中在这里**，别散落在五个页面里靠字符串对齐。

顺带把 ``service`` 也收在这里：``app.py`` 只负责决定"用哪个实现"，
页面通过 ``state.service()`` 拿，D9 切真实服务时页面一行都不用改。
"""

from __future__ import annotations

from typing import Any

import streamlit as st

from ir.flow_ir import FlowGraph

__all__ = [
    "DEFAULTS",
    "clear_graph",
    "ensure",
    "get",
    "goto",
    "graph",
    "service",
    "set",
    "set_graph",
]

#: 所有会话键的初始值。新增键请加在这里，别在页面里 ``if "x" not in st.session_state``。
DEFAULTS: dict[str, Any] = {
    "ui_mode": "dark",          # 配色：dark / light
    "service": None,            # 默认 MockAppService（= 真实门面 + 兜底），由 app.py 注入
    "graph": None,              # 当前编辑/预览的 FlowGraph
    "graph_origin": "empty",    # text / image / code / manual / project / draft / builder
    "issues": None,             # list[Issue]，None 表示还没校验过
    "result": None,             # ExecutionResult
    "cursor": 0,                # 回放游标（0 基）
    "playing": False,           # 自动播放开关
    "project_id": "",           # 当前项目存档 id
    "project_name": "",         # 当前项目名
    "editor_nodes": [],         # 校正页节点表的原始数据
    "editor_edges": [],         # 校正页边表的原始数据
    "editor_dirty": False,      # 表格改过但还没重建图
    "builder_nodes": [],        # 搭建器累积的节点 dict
    "builder_edges": [],        # 搭建器累积的边 dict
    "builder_name": "",         # 搭建器里的工作流名
    "play_speed": "中",         # 回放速度：慢 / 中 / 快
    "test_report": None,        # TestReport（报告页生成后缓存）
    "code": "",                 # 生成的 Python 代码
    "impl_report": None,        # 补全实现的报告（engines.implementer.ImplementReport）
    "flash": "",                # 一次性提示（页面切换后展示）
    "board_stamp": 0,           # 画板最近一次「生成」的时间戳（用于去重）
    "board_warnings": [],       # 画板转 IR 时的自动补齐说明
}


def ensure() -> None:
    """补齐所有键。幂等，每页开头都调一次也无所谓。"""
    for key, value in DEFAULTS.items():
        if key not in st.session_state:
            st.session_state[key] = value


def get(key: str, default: Any = None) -> Any:
    return st.session_state.get(key, default if key not in DEFAULTS else DEFAULTS[key])


def set(key: str, value: Any) -> None:  # noqa: A001 - 名字短才好用，作用域仅本模块
    st.session_state[key] = value


def service() -> Any:
    """当前服务实例。没经过 ``app.py`` 初始化时给出明确提示，而不是 KeyError。"""
    svc = st.session_state.get("service")
    if svc is None:
        st.error("服务未初始化：请通过 `python main.py ui` 启动界面，不要单独打开某个页面文件。")
        st.stop()
    return svc


def graph() -> FlowGraph | None:
    return st.session_state.get("graph")


def set_graph(graph_obj: FlowGraph | None, *, origin: str = "manual") -> None:
    """换图时**连带清空**下游状态。

    这是很容易忘的一步：换了图却留着旧的执行结果，执行页会用旧事件流去高亮
    新图的节点 id，出现"高亮到一个不存在的节点"这种灵异现象。
    """
    st.session_state["graph"] = graph_obj
    st.session_state["graph_origin"] = origin
    st.session_state["issues"] = None
    st.session_state["result"] = None
    st.session_state["cursor"] = 0
    st.session_state["playing"] = False
    st.session_state["editor_dirty"] = False
    # 生成的代码 / 测试报告同样绑在"这张图"上：换图不清理，报告页会拿旧图的结果冒充新图
    st.session_state["code"] = ""
    st.session_state["test_report"] = None
    st.session_state["impl_report"] = None
    if graph_obj is None:
        st.session_state["project_id"] = ""
        st.session_state["project_name"] = ""


def clear_graph() -> None:
    set_graph(None, origin="empty")
    st.session_state["editor_nodes"] = []
    st.session_state["editor_edges"] = []
    st.session_state["builder_nodes"] = []
    st.session_state["builder_edges"] = []


def goto(url_path: str) -> None:
    """跳到另一页（``app.py`` 会把 ``st.Page`` 对象登记在 ``_nav`` 里）。

    拿不到页面对象时降级成一句提示，**不抛异常** —— 跳转失败不该中断当前流程，
    用户手动点侧边栏一样能过去。
    """
    page = (st.session_state.get("_nav") or {}).get(url_path)
    if page is None:
        st.toast("请从左侧导航切换到目标页面", icon="➡️")
        return
    try:
        st.switch_page(page)
    except Exception:  # noqa: BLE001 - 老版本 Streamlit 不支持按对象跳转
        st.toast("请从左侧导航切换到目标页面", icon="➡️")
