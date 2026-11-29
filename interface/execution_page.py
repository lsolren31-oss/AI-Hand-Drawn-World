"""执行可视化页（C6，演示高光）。

版面是 **"控制条 + 全宽回放"**：顶部一行填参数、点执行；下面整行留给回放，
图、时间线、当前步各占一块。

为什么不做左右两栏：图里有 6~10 个节点，塞进 600px 宽的右栏，
1150 图单位的画布会被压到 0.5 倍，字只剩 6px，投屏上等于没画。

**为什么不用 ``time.sleep`` 做自动播放**：Streamlit 的脚本是单线程的，
``sleep`` 会把整个页面卡住，按钮点不动、进度条也不动，看着像死了。
这里用 ``st.fragment(run_every=...)`` —— 只重跑回放区这一小块，
主线程空着，用户随时能暂停或反向单步。
"""

from __future__ import annotations

from typing import Any

import streamlit as st

from interface import components as c
from interface import ds_view, runner, state
from ir.flow_ir import FlowGraph

__all__ = ["render"]

#: 播放速度 → 刷新间隔（秒）
_SPEEDS = {"慢": 1.2, "中": 0.7, "快": 0.35}


def render() -> None:
    state.ensure()
    svc = state.service()
    graph = state.graph()

    c.hero(
        "执行回放",
        "填好输入点执行，逐步看它怎么走：当前节点在图上高亮，变量是执行后的快照。",
        meta=[("逐步回放", "mute"), ("失败定位到那一步", "mute")],
    )

    if graph is None:
        c.empty_state("还没有可执行的图", "先到「上传 / 识别」生成一张图")
        if st.button("去上传页 →", type="primary"):
            state.goto("upload")
        return

    # 跑完的结果先收进来（在别的页面跑完、刚切回来的情形就走这条）
    _consume()
    # 还在跑就只画进度卡（watch_cards 自带轮询：跑完整页重画去收结果，
    # 卡片不会定格在旧时间）。控制条上的"开始执行"此时点了也不会有第二个进程，
    # 但摆出来会让人以为可以重来一次。
    if runner.watch_cards("exec"):
        return

    _control_bar(svc, graph)
    _playback(graph)


# ---------------------------------------------------------------- 控制条


#: 变量声明的 type → 给人看的中文。原文直接印 "int" 太像日志。
_TYPE_CN = {
    "int": "整数",
    "float": "小数",
    "str": "文本",
    "bool": "是/否",
    "list": "列表",
}


def _one_input(name: str, spec: Any) -> Any:
    """按变量的声明类型生成控件（int → 数字框，str → 文本框）。"""
    spec = spec if isinstance(spec, dict) else {"type": "str", "default": spec}
    kind = str(spec.get("type") or "str").lower()
    default = spec.get("default")
    label = f"{name}（{_TYPE_CN.get(kind, kind)}）"

    if kind == "int":
        # value 与 step 必须是同一类型，否则 Streamlit 直接抛 MixedNumericTypes
        default_int = int(default) if isinstance(default, (int, float)) else 0
        return int(st.number_input(label, value=default_int, step=1, key=f"in_{name}"))
    if kind == "float":
        default_float = float(default) if isinstance(default, (int, float)) else 0.0
        return float(st.number_input(label, value=default_float, step=0.1, key=f"in_{name}"))
    if kind == "bool":
        return st.checkbox(label, value=bool(default), key=f"in_{name}")
    return st.text_input(label, value="" if default is None else str(default), key=f"in_{name}")


def split_variables(graph: FlowGraph) -> tuple[list[str], list[str]]:
    """把变量分成「用户要填的」和「程序自己维护的」。

    判据只有一条：**有没有 INPUT 节点在要它**。

    早期这里是 `list(graph.variables)`，于是判断素数那张图会摆出三个输入框：
    ``n``（该填）、``i``（试除用的计数器）、``is_prime``（中间结论）。
    用户看不懂后两个是干嘛的 —— 因为它们本来就不该问人：
    ``i`` 从 2 开始由循环自己加，``is_prime`` 由第一个节点赋值，执行时引擎会用
    ``variables`` 里的 default 初始化它们。

    例外：图里一个 INPUT 都没有时（纯计算图，变量全靠默认值），退回
    ``code_generator.entry_inputs`` —— 也就是"在任一赋值之前就被读取"的那些。
    手绘图正是这种：判断框写着 `S=0?`，但图上根本没画输入框。
    退回"全部当输入"会连中间结果一起问，和生成的脚本收的参数也对不上。
    """
    from engines.code_generator import entry_inputs

    declared = list(graph.variables)
    asked: list[str] = []
    for node in graph.nodes:
        if getattr(node.kind, "value", "") != "INPUT":
            continue
        var = (node.params or {}).get("var")
        if isinstance(var, str) and var in graph.variables and var not in asked:
            asked.append(var)
    if not asked:
        asked = [name for name in entry_inputs(graph) if name in graph.variables]
        if not asked:
            return declared, []  # 一个都判不出来时宁可全给，也别让用户没得改
    return asked, [name for name in declared if name not in asked]


def _control_bar(svc, graph: FlowGraph) -> None:
    """顶部：参数横排 + 执行按钮 + 结果概览。"""
    inputs, internal = split_variables(graph)

    with st.container(border=True):
        values: dict[str, Any] = {}

        # 输入、按钮、结果挤在同一行：参数通常就 1~3 个，占满一行纯属浪费版面
        head = inputs[:3]
        # 列宽按实际变量个数算：只有一个 n 时不要留三格空白，按钮紧跟着输入框
        cols = st.columns([1.1] * max(len(head), 1) + [1.35, 3.1])
        for col, name in zip(cols, head, strict=False):
            with col:
                values[name] = _one_input(name, graph.variables[name])
        if not inputs:
            with cols[0]:
                st.caption("这张图没有声明变量，直接点执行即可。")

        clicked = cols[len(head) if head else 0].button(
            "▶ 开始执行", type="primary", width="stretch"
        )
        with cols[(len(head) if head else 0) + 1]:
            _result_inline()

        # 超过 3 个变量时余下的换到第二行
        rest = inputs[3:]
        if rest:
            for start in range(0, len(rest), 4):
                row = st.columns(4)
                for col, name in zip(row, rest[start : start + 4], strict=False):
                    with col:
                        values[name] = _one_input(name, graph.variables[name])

        if internal:
            _internal_variables(graph, internal)

    if clicked:
        _execute(svc, graph, values)


def _spec_of(graph: FlowGraph, name: str) -> dict[str, Any]:
    """取变量声明；老图 / 手写图可能直接写值，统一成 ``{"type", "default"}``。"""
    raw = graph.variables.get(name)
    return raw if isinstance(raw, dict) else {"type": "str", "default": raw}


def _internal_variables(graph: FlowGraph, names: list[str]) -> None:
    """内部变量：不让人填，但要说清楚它们存在、初始值是多少。

    藏起来不等于不存在 —— 回放时用户会在变量快照里看到 ``i`` 一路变大，
    所以这里给一句"从几开始"，免得又变成新的疑问。
    """
    preview = "，".join(f"`{name}` = {_spec_of(graph, name).get('default')!r}" for name in names[:6])
    more = f" 等 {len(names)} 个" if len(names) > 6 else ""
    with st.expander(f"另有 {len(names)} 个内部变量，不用填（{preview}{more}）", expanded=False):
        st.caption(
            "这些变量由流程自己赋值和维护：循环计数器、中间结果、累加器都属于这一类。"
            "上面的输入框只列 **INPUT 节点真正要的东西**。"
        )
        st.dataframe(
            [
                {
                    "变量": name,
                    "类型": _TYPE_CN.get(
                        str(_spec_of(graph, name).get("type", "")).lower(),
                        str(_spec_of(graph, name).get("type", "")),
                    ),
                    "初始值": repr(_spec_of(graph, name).get("default")),
                }
                for name in names
            ],
            hide_index=True,
            width="stretch",
        )


def _execute(svc, graph: FlowGraph, values: dict[str, Any]) -> None:
    """真正跑图。有 error 级问题只提示、不硬拦 —— 手绘试错阶段允许硬跑。

    **跑在后台线程里**（``runner``），原因写在那个模块的开头：脚本线程里一阻塞，
    用户一切页就把这次运行打断，表现成"我跑的东西不见了"。
    ``on_event=job.progress`` 让引擎每步推一次进度，侧栏与页内都能显示第几步。
    """
    try:
        issues = svc.validate(graph)
    except Exception:  # noqa: BLE001 - 诊断失败不该挡住执行
        issues = []
    hard = [i for i in issues if getattr(i, "severity", "") == "error"]
    st.session_state["exec_warning"] = f"执行前诊断到 {len(hard)} 个 error 级问题" if hard else ""

    runner.submit(
        "exec",
        runner.KIND_EXECUTE,
        graph.name,
        lambda job: svc.execute(graph, values, on_event=job.progress),
    )
    st.rerun()


def _consume() -> None:
    """把后台跑完的结果收进会话；没跑完就什么都不做。

    这里必须判断``status``：取消和失败都不该把一份旧结果留在页面上，
    否则用户看到的是"上一步的回放 + 这一句报错"，比没有更误导。
    """
    job = runner.take("exec")
    if job is None:
        return

    view = job.snapshot()
    if view.status == "cancelled":
        st.session_state["result"] = None
        st.warning("执行已停止（停在下一个节点前），本次没有结果。", icon="■")
        return
    if view.status == "failed":
        st.session_state["result"] = None
        st.error(f"执行失败：{view.error}", icon="🛑")
        return

    result = job.peek()
    if result is None:
        return
    st.session_state["result"] = result
    st.session_state["playing"] = False
    st.session_state["cursor"] = _initial_cursor(result)
    st.rerun()


def _initial_cursor(result) -> int:
    """定位初始游标：失败就停在最后一条失败事件上，成功就停在第一步。"""
    events = list(getattr(result, "events", []) or [])
    if not events:
        return 0
    if not getattr(result, "success", True):
        for idx in range(len(events) - 1, -1, -1):
            if getattr(events[idx], "status", "") == "failed":
                return idx
        return len(events) - 1
    return 0


def _result_inline() -> None:
    """执行结果的紧凑概览（就一行 badge，不占版面）。"""
    result = st.session_state.get("result")
    if result is None:
        st.caption("填好参数点「开始执行」，下面会逐条回放。")
        return

    steps = getattr(result, "steps", len(getattr(result, "events", []) or []))
    ok = getattr(result, "success", True)
    chips = [
        c.badge(f"{steps} 步", "mute"),
        c.badge("成功" if ok else "失败", "ok" if ok else "err", dot=True),
    ]
    for name, value in list(getattr(result, "outputs", {}).items())[:3]:
        chips.append(c.badge(f"{name} = {value!r}", "info"))
    if getattr(result, "events_truncated", False):
        # 长循环跑几万步是正常的；不解释一句，用户会以为"步数写错了"
        chips.append(c.badge(f"回放只留前 {len(result.events)} 步", "warn"))
    warning = st.session_state.get("exec_warning")
    if warning:
        chips.append(c.badge(warning, "warn"))
    c.render_html(
        f'<div style="display:flex;gap:8px;flex-wrap:wrap;padding-top:6px">{"".join(chips)}</div>'
    )

    if result.error:
        st.error(result.error, icon="🛑")


# ---------------------------------------------------------------- 回放


def _playback(graph: FlowGraph) -> None:
    """回放区整体放进 fragment：自动播放时只重跑这一块，主线程不阻塞。"""
    result = st.session_state.get("result")
    if result is None:
        c.empty_state("还没有执行结果", "在上方填好参数，点「开始执行」")
        return

    playing = bool(st.session_state.get("playing"))
    speed = st.session_state.get("play_speed", "中")
    interval = _SPEEDS.get(speed, 0.7) if isinstance(speed, str) else 0.7

    def body() -> None:
        _playback_body(graph, result)

    if playing:
        try:
            st.fragment(body, run_every=interval)()
            return
        except Exception:  # noqa: BLE001 - 老版本没有 fragment，退回手动单步
            st.session_state["playing"] = False
    body()


def _playback_body(graph: FlowGraph, result) -> None:
    events = list(getattr(result, "events", []) or [])
    total = len(events)
    if total == 0:
        c.empty_state("执行没有产生任何事件", "检查图里是否有可执行节点，或看看错误信息")
        return

    cursor = int(st.session_state.get("cursor", 0))
    cursor = max(0, min(cursor, total - 1))

    # 自动播放推进：放到这里而不是按钮里，fragment 每次重跑就会前进一步
    if st.session_state.get("playing"):
        if cursor < total - 1:
            cursor += 1
            st.session_state["cursor"] = cursor
        else:
            st.session_state["playing"] = False

    current = events[cursor]

    if getattr(result, "events_truncated", False):
        st.caption(
            f"程序实际走了 {getattr(result, 'steps', total)} 步，"
            f"为控制内存只保留前 {total} 步供回放（调 EXEC_MAX_EVENTS 可放宽）。"
        )

    st.progress((cursor + 1) / total, text=f"第 {cursor + 1} / {total} 步")

    col_prev, col_next, col_play, col_reset, col_speed = st.columns([1, 1, 1.2, 1, 1.6])
    if col_prev.button("← 上一步", width="stretch", disabled=cursor == 0):
        st.session_state["cursor"] = cursor - 1
        st.session_state["playing"] = False
        st.rerun()
    if col_next.button("下一步 →", width="stretch", disabled=cursor >= total - 1):
        st.session_state["cursor"] = cursor + 1
        st.session_state["playing"] = False
        st.rerun()
    if col_play.button(
        "⏸ 暂停" if st.session_state.get("playing") else "▶ 自动播放",
        width="stretch",
        type="secondary" if st.session_state.get("playing") else "primary",
    ):
        st.session_state["playing"] = not st.session_state.get("playing")
        st.rerun()
    if col_reset.button("⟲ 重置", width="stretch"):
        st.session_state["cursor"] = 0
        st.session_state["playing"] = False
        st.rerun()

    with col_speed:
        current_speed = st.session_state.get("play_speed", "中")
        st.session_state["play_speed"] = st.radio(
            "播放速度",
            list(_SPEEDS),
            horizontal=True,
            index=list(_SPEEDS).index(current_speed) if current_speed in _SPEEDS else 1,
            label_visibility="collapsed",
        )

    # 图整行铺开：这是演示时最该看清的东西。这里留着内部 id —— 回放时要和
    # 下面的事件流对着认节点，框底下那行 cond / out_even 就是锚点。
    c.graph_canvas(graph, highlight=getattr(current, "node_id", None), show_ids=True)

    # 栈 / 堆 / 链表也占整行：塞进右栏 1/3 宽会被压成一团方框
    _structures(graph, events, cursor)

    left, right = st.columns([1.15, 1], gap="large")
    with left:
        c.section("事件时间线", "当前步高亮，点上面的按钮逐步前进")
        c.timeline(events, cursor)
    with right:
        c.section("当前步", getattr(current, "message", ""))
        st.json(
            {
                "step": getattr(current, "step", cursor + 1),
                "node_id": getattr(current, "node_id", ""),
                "kind": getattr(current, "kind", ""),
                "action": getattr(current, "action", ""),
                "status": getattr(current, "status", ""),
                "next_node": getattr(current, "next_node", None),
                "result": getattr(current, "result", None),
                "variables": getattr(current, "variables", {}),
            },
            expanded=2,
        )
        with st.expander("终态变量", expanded=False):
            st.json(getattr(result, "final_variables", {}), expanded=True)


#: 结构类型的中文名（caption 里用，不在图上画英文）
_KIND_CN = {"stack": "栈", "queue": "队列", "heap": "堆", "linkedlist": "链表"}


def _structures(graph: FlowGraph, events: list[Any], cursor: int) -> None:
    """把当前步的栈 / 队列 / 堆 / 链表画出来；没有这类变量时整块不出现。

    高亮用**与上一步的差值**（新出现的下标标绿、值变了的标黄），不去猜"刚才 push 了谁"：
    引擎事件里没有这个语义，而差值是从快照本身能拿到的、不会撒谎的证据。

    只画 ``ds_view`` 认得出的结构：把所有 list 都当栈画，这一屏会变成一堆
    意义不明的方框，比原始 JSON 更难读。
    """
    if not events:
        return
    current = events[min(cursor, len(events) - 1)]
    previous = events[cursor - 1] if cursor > 0 else None
    prev_vars = getattr(previous, "variables", {}) or {}
    cur_vars = getattr(current, "variables", {}) or {}

    views: list[ds_view.View] = []
    for name, value in cur_vars.items():
        view = ds_view.detect(name, value, graph.variables.get(name))
        if view is None or view.is_empty:
            continue
        before = (
            ds_view.detect(name, prev_vars[name], graph.variables.get(name))
            if name in prev_vars
            else None
        )
        views.append(ds_view.compare(before, view))
    if not views:
        return

    c.section("数据结构", "随当前步变化：绿色是本步新增，黄色是值变了")
    per_row = 3
    for start in range(0, len(views), per_row):
        cols = st.columns(per_row)
        for col, view in zip(cols, views[start : start + per_row], strict=False):
            with col:
                note = f" · {view.note}" if view.note else ""
                st.caption(f"{view.name} · {_KIND_CN.get(view.kind, view.kind)}{note}")
                c.render_html(ds_view.to_svg(view))
