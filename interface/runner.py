"""会话级后台任务（C7）：把"跑一次执行 / 读一张图"从页面脚本里挪到线程。

## 为什么需要这一层

Streamlit 的脚本是**单线程 + 一次交互跑一整遍**的：`svc.execute(...)` 或
`svc.create_from_image(...)` 在脚本线程里阻塞十几秒到一分钟，这段时间里用户
一按侧边栏就触发新的 rerun，当前脚本会被打断（框架在下一个 `st.*` 调用处
抛 ``RerunException``）。表现出来就是"我刚跑的东西不见了"——进度没了、
结果也没了。这不是用户操作错，是阻塞调用被放在了不该放的线程上。

所以这里把阻塞活儿丢进工作线程，页面只做两件事：**提交**和**轮询**。
三个直接后果：

1. **切页不打断**：跑的还是那个线程，用户去看别页、回来还在。
2. **任何页面都看得见**：侧栏那张状态卡由本模块渲染，不依赖当前在哪一页。
3. **进度是真的**：执行链路每步推一次事件（引擎的 ``on_event``，按 50ms
   节流），所以能写"第 42 步：登录 → 校验"，而不是拿假进度条骗人。

## 线程边界（最容易踩的一条）

工作线程里**绝对不许碰 `st.*`**（包括 `st.session_state`）：没有 ScriptRunContext，
轻则写进空气、重则抛 ``NoSessionContext``。约定是：

- 线程只往 ``Job`` 上写（它自带锁），不写会话；
- 页面在主线程读 ``job.snapshot()``，读到的是一份不可变快照；
- 结果由**页面**在轮询时取走、放进 ``session_state``。

## 生命周期

``submit`` 生成 job id 存进 ``session_state[f"job:{key}"]``；页面的 ``job_of(key)``
按这个 id 在注册表里找。job 跑完不会自己消失——它要等页面把结果取走
（``take``），否则用户切页回来就没有东西可看了。注册表在每次提交时顺手清掉
5 分钟前完成的任务，避免长会话里越攒越多。
"""

from __future__ import annotations

import threading
import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

import streamlit as st

from engines.errors import ExecutionCancelled

__all__ = [
    "Cancelled",
    "Job",
    "JobView",
    "cancel",
    "clear",
    "job_of",
    "live_card",
    "running",
    "sidebar_status",
    "submit",
    "take",
    "watch_cards",
]

#: 任务种类 → 中文名。界面上的措辞从这里取，别在三个页面各写一套。
KIND_EXECUTE = "execute"
KIND_READ = "read"
KIND_GENERATE = "generate"
KIND_NAMES = {KIND_EXECUTE: "执行", KIND_READ: "读图", KIND_GENERATE: "生成"}

#: 会话里的任务槽 → 跑完后该去哪一页看结果。
#: 三个槽位是刻意的：执行、读图、文字生成的结果形态不同，各自取各自的，
#: 不要合成一个"最后的结果"——那会让"我刚读的图"被"上一次执行"顶掉。
_SLOTS: tuple[tuple[str, str], ...] = (
    ("exec", "execution"),
    ("read", "upload"),
    ("gen", "upload"),
    ("roadmap", "roadmap"),
)

#: 完成任务在注册表里保留多久（秒）。会话结束前没人来取也总会过期，
#: 否则一个长会话跑几十次就攒几十份事件流（每份可能几 MB）。
_KEEP_FINISHED = 300.0

#: 侧栏轮询间隔（秒）。1 秒够用：进度文案本来就不是毫秒级的，
#: 更密只是让浏览器每秒多画一次。
_POLL = 1.0

_LOCK = threading.Lock()
_JOBS: dict[str, Job] = {}


#: 用户点了「停止」时由 :meth:`Job.progress` 抛出的异常。
#:
#: 直接复用 ``engines.errors.ExecutionCancelled``，不另造一个类型：回调是在引擎
#: 内部被调用的，异常要穿过引擎、门面、``MockAppService`` 的兜底逻辑 ——
#: 门面那层只认得引擎的异常，另造一个就会被 ``except Exception`` 翻译成
#: "执行失败：Cancelled"，用户的主动停止看起来像程序故障。
Cancelled = ExecutionCancelled


@dataclass(frozen=True)
class JobView:
    """某一瞬间的任务快照。**只读**——页面拿到的都是这个，不是 Job 本身。"""

    id: str
    kind: str
    title: str
    label: str           # 界面上"在干什么"，例如「读图」「生成」
    status: str          # running / done / failed / cancelled
    steps: int
    message: str
    elapsed: float
    error: str
    exc: BaseException | None = None

    @property
    def running(self) -> bool:
        return self.status == "running"

    @property
    def kind_cn(self) -> str:
        return self.label or KIND_NAMES.get(self.kind, self.kind)


@dataclass
class Job:
    """一个后台任务。字段读写都在锁内，线程与页面各持一端。"""

    kind: str
    title: str
    label: str = ""
    id: str = field(default_factory=lambda: uuid.uuid4().hex[:12])
    status: str = "running"
    steps: int = 0
    message: str = ""
    error: str = ""
    exc: BaseException | None = None
    started: float = field(default_factory=time.monotonic)
    finished_at: float | None = None
    result: Any = None
    cancelled: bool = False

    _lock: threading.Lock = field(default_factory=threading.Lock, repr=False)

    # ---------------------------------------------------------------- 线程侧

    def progress(self, event: Any = None) -> None:
        """记一步并检查取消。**引擎的 ``on_event`` 直接指向这里**。

        步数用 ``event.step``（引擎给的真实步号）而不是自增计数：收尾那一步会被
        重复推一次（见 ``ProgramInterpreter.run``），自增会把它数成多一步；
        而且节流跳过的事件本来就不该被当成"没走"。

        取消只能在这里发生：它是唯一一个"执行过程中必然会经过"的点。
        读图那条链路没有这种点（HTTP 请求中途停不下来），那边只记计数，
        取消在返回后由 :func:`take` 丢弃结果。
        """
        with self._lock:
            step_no = getattr(event, "step", None)
            if isinstance(step_no, int):
                self.steps = max(self.steps, step_no)
            else:
                self.steps += 1
            if event is not None:
                node = getattr(event, "node_id", "")
                said = getattr(event, "message", "") or getattr(event, "kind", "")
                self.message = f"{node} · {said}" if node and said else (said or self.message)
            stop = self.cancelled
        if stop:
            raise Cancelled("用户已停止")

    def note(self, message: str) -> None:
        """更新一行"现在在干什么"（读图这类没有事件流的任务用）。"""
        with self._lock:
            self.message = message

    def finish(self, result: Any = None, error: str = "", exc: BaseException | None = None) -> None:
        with self._lock:
            self.result = result
            self.error = error
            self.exc = exc
            self.status = "failed" if error else "done"
            self.finished_at = time.monotonic()

    def mark_cancelled(self) -> None:
        with self._lock:
            self.status = "cancelled"
            self.error = ""
            self.result = None
            self.finished_at = time.monotonic()

    def request_cancel(self) -> None:
        with self._lock:
            self.cancelled = True

    # ---------------------------------------------------------------- 页面侧

    def snapshot(self) -> JobView:
        with self._lock:
            end = self.finished_at if self.finished_at is not None else time.monotonic()
            return JobView(
                id=self.id,
                kind=self.kind,
                title=self.title,
                label=self.label,
                status=self.status,
                steps=self.steps,
                message=self.message,
                elapsed=end - self.started,
                error=self.error,
                exc=self.exc,
            )

    def peek(self) -> Any:
        """取结果（不消耗）。``take`` 才会从会话里摘掉。"""
        with self._lock:
            return self.result


# ---------------------------------------------------------------- 注册表


def _prune() -> None:
    """清掉已过期完成的任务（调用方持 ``_LOCK``）。"""
    now = time.monotonic()
    for job_id, job in list(_JOBS.items()):
        with job._lock:
            done_at = job.finished_at
        if done_at is not None and now - done_at > _KEEP_FINISHED:
            _JOBS.pop(job_id, None)


def _key(key: str) -> str:
    return f"job:{key}"


def submit(
    key: str, kind: str, title: str, work: Callable[[Job], Any], *, label: str = ""
) -> Job:
    """提交一个后台任务，返回 job。

    ``work`` 在工作线程里调用，参数是 job 本身（用来 ``progress`` / ``note``）；
    返回值会挂在 job 上，由页面 ``take`` 取走。``work`` 里抛异常不会丢：
    会落到 ``job.error`` / ``job.exc`` 上，页面按"失败"显示原因。

    ``label`` 是给人看的两字说明（「读图」「生成」「执行」）。侧栏那张卡上的
    "在干什么"取它，而不是从 kind 推——同样是 ``read``，读照片和读文字
    对用户是不同的两件事，措辞不该由代码里的枚举决定。

    **同 key 已在跑时不再起第二个**：返回原来的 job。否则连点两下"开始执行"
    会跑两遍，第二遍的结果把第一遍覆盖掉，用户看到的是"点了没反应然后数字跳了一下"。
    """
    existing = job_of(key)
    if existing is not None and existing.snapshot().running:
        return existing

    job = Job(kind=kind, title=title, label=label)
    with _LOCK:
        _prune()
        _JOBS[job.id] = job
    st.session_state[_key(key)] = job.id

    def _target() -> None:
        try:
            result = work(job)
        except Cancelled:
            job.mark_cancelled()
        except BaseException as exc:  # noqa: BLE001 - 线程顶层不能漏，否则状态永远 running
            job.finish(error=f"{type(exc).__name__}: {exc}", exc=exc)
        else:
            job.finish(result=result)

    threading.Thread(target=_target, name=f"s2w-{kind}-{job.id}", daemon=True).start()
    return job


def job_of(key: str) -> Job | None:
    """会话里登记的那个任务；没有则 None。"""
    job_id = st.session_state.get(_key(key))
    if not job_id:
        return None
    with _LOCK:
        return _JOBS.get(job_id)


def running(key: str) -> bool:
    job = job_of(key)
    return job is not None and job.snapshot().running


def take(key: str) -> Job | None:
    """取走一个**已完成**的任务：从会话里摘掉，返回它本身。

    没完成时返回 None 且**不摘**——页面据此决定"继续显示进度"还是"拿结果"。
    """
    job = job_of(key)
    if job is None:
        return None
    if job.snapshot().running:
        return None
    st.session_state.pop(_key(key), None)
    with _LOCK:
        _JOBS.pop(job.id, None)
    return job


def clear(key: str) -> None:
    """丢掉一个任务（结果不要了，例如用户换了图 / 换了输入）。"""
    job = job_of(key)
    st.session_state.pop(_key(key), None)
    if job is not None:
        with _LOCK:
            _JOBS.pop(job.id, None)


def cancel(key: str) -> None:
    job = job_of(key)
    if job is not None:
        job.request_cancel()


# ---------------------------------------------------------------- 渲染


def _seconds(value: float) -> str:
    return f"{value:.0f}s" if value >= 1 else "<1s"


def _strip() -> None:
    """侧栏状态卡的 fragment 本体：只重跑这一小块，主线程不受影响。"""
    from interface import components as c

    parts: list[str] = []
    pending: list[tuple[str, str, JobView]] = []
    for key, page in _SLOTS:
        job = job_of(key)
        if job is None:
            continue
        view = job.snapshot()
        pending.append((page, key, view))
        icon = {"running": "●", "done": "✓", "failed": "✕", "cancelled": "—"}[view.status]
        tone = {"running": "live", "done": "ok", "failed": "err", "cancelled": "mute"}[
            view.status
        ]
        detail = f"{view.steps} 步 · {_seconds(view.elapsed)}" if view.steps else _seconds(view.elapsed)
        line = (
            f'<div class="s2w-side-job {tone}">'
            f'<span class="s2w-side-job-mark">{icon}</span>'
            f'<span class="s2w-side-job-text"><b>{c.esc(view.kind_cn)}</b>'
            f"{c.esc(view.title)}<br>{c.esc(detail)}</span></div>"
        )
        parts.append(line)

    if not parts:
        return

    c.render_html(f'<div class="s2w-side-card">{"".join(parts)}</div>')
    for page, key, view in pending:
        label = "看进度 →" if view.running else "看结果 →"
        # 优先用 page_link：它本质是个链接，在 fragment 里调用没有副作用；
        # st.switch_page 从 fragment 里调属于"未定义行为"（不同版本表现不同），
        # 只在拿不到页面对象时退回按钮。
        target = (st.session_state.get("_nav") or {}).get(page)
        if target is not None:
            st.page_link(target, label=label)
        elif st.button(label, key=f"job_goto_{key}", width="stretch"):
            from interface import state

            state.goto(page)


def sidebar_status() -> None:
    """在侧栏画"正在后台跑什么"。没有任务时**什么都不画**（也不注册 fragment）。

    为什么按需注册：`run_every` 的 fragment 一旦挂上就会一直轮询，
    空转时每秒重跑一遍没有意义，还会让人以为网页在忙。
    """
    if not any(job_of(key) is not None for key, _page in _SLOTS):
        return
    try:
        st.fragment(_strip, run_every=_POLL)()
    except Exception:  # noqa: BLE001 - 老版本没有 fragment：退化成一次性渲染
        _strip()


def live_card(key: str) -> bool:
    """页面内的大进度卡。返回 True 表示"正在跑，本页别画别的"。

    与侧栏那张的分工：侧栏答"还有东西在跑吗"，这张答"跑到哪一步了"，
    所以这里带最近一条事件、步数、以及「停止」按钮。

    **这只是画一帧。** 要它跟着任务走完自己消失，用 :func:`watch_cards`。
    """
    from interface import components as c

    job = job_of(key)
    if job is None:
        return False
    view = job.snapshot()
    if not view.running:
        return False

    steps = [f"已走 {view.steps} 步"] if view.steps else []
    with st.container(border=True):
        c.render_html(
            c.working_markup(
                f"正在{view.kind_cn}「{view.title}」",
                f"已用 {_seconds(view.elapsed)} · 可以切到别的页面，回来还在这儿",
                steps=steps,
            )
        )
        if view.message:
            st.caption(f"最近：{view.message}")
        col_stop, col_hint = st.columns([1, 3], vertical_alignment="center")
        if col_stop.button("■ 停止", key=f"job_stop_{key}", width="stretch"):
            cancel(key)
            st.rerun()
        col_hint.caption("停止会在下一个节点前生效；读图的网络请求要等它返回。")
    return True


def watch_cards(*keys: str) -> bool:
    """画进度卡并**盯着它**：任务在跑时每秒重画，跑完立刻整页重画去收结果。

    返回 True = 还在跑，调用页应当 ``return``（别把上传框 / 控制条也画出来，
    否则用户以为刚才那次没提交成功）。

    为什么单独包一层而不是直接 ``live_card``：``live_card`` 画的是**一帧快照**。
    后台跑 40 秒，主区那张卡就停在"已用 1s"，侧栏（自带 run_every）却已经
    显示 ✓ 40s —— 用户以为卡死，其实结果早出来了。这个坑上传页与执行页
    各踩过一次，所以把「画卡 + 轮询 + 跑完整页重画」收成一个函数，别再各写一套。

    必须在任务**还没跑完**的时候调用（页面判 ``running`` 之后再进来）；如果进来时
    任务刚好已经跑完，这里会直接 ``st.rerun()`` 让页面去 ``take()`` 结果。
    """
    from interface import components as c  # noqa: F401 - 保持与 live_card 一致的依赖

    @st.fragment(run_every=_POLL)
    def _cards() -> bool:
        running = False
        for key in keys:
            if live_card(key):
                running = True
        if not running and any(job_of(key) is not None for key in keys):
            # 跑完了但还没被收走：整页重跑一次，交给调用页的 _consume/_consume_jobs。
            # 判 job_of 非空是防死循环——收走之后这里就什么都不做。
            st.rerun()
        return running

    return bool(_cards())
