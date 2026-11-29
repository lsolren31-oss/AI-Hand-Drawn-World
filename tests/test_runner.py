"""后台任务运行器（``interface/runner.py``）的单元测试。

这一层解决的是"执行/读图跑在脚本线程里，用户一切页就没了"——
所以这里逐条锁住三个性质：

1. **提交即返回**：``submit`` 不阻塞，重活儿在别的线程；
2. **结果不丢**：跑完挂在 job 上，页面 ``take`` 一次才移除（切页回来还能看）；
3. **失败/取消要落地成状态**，不能让 job 永远停在 running。

线程相关的用例一律用"轮询 + 超时"，不用 ``sleep(固定值)``：慢机器上固定睡眠
会偶发失败，而偶发失败最容易被下一个人 `pytest -k "not runner"` 跳过。
"""

from __future__ import annotations

import threading
import time
from typing import Any

import pytest
import streamlit as st

from interface import runner


@pytest.fixture(autouse=True)
def _fake_session(monkeypatch: pytest.MonkeyPatch) -> None:
    """用普通 dict 顶掉 ``st.session_state``。

    runner 只在**主线程侧**碰 session_state（线程里碰它才是错的），所以替换成
    一个 dict 就能把这一层单独测干净，不必起 AppTest。
    """
    monkeypatch.setattr(st, "session_state", {})
    monkeypatch.setattr(runner, "_JOBS", {})


def _wait(predicate, timeout: float = 5.0) -> bool:
    """等条件成立；超时返回 False，让断言去报错而不是让测试挂死。"""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.01)
    return predicate()


def test_submit_does_not_block_and_delivers_result() -> None:
    """提交立即返回，线程跑完后结果挂在 job 上 —— 这是"切页不打断"的实现基础。"""
    release = threading.Event()

    def work(job: runner.Job) -> str:
        job.note("等一个事件")
        release.wait(timeout=5)
        return "done"

    started = time.monotonic()
    job = runner.submit("exec", runner.KIND_EXECUTE, "示例图", work, label="执行")
    elapsed = time.monotonic() - started

    assert elapsed < 1.0, "submit 不该等活儿干完"
    assert job.snapshot().running is True
    assert job.snapshot().message == "等一个事件"

    release.set()
    assert _wait(lambda: not job.snapshot().running)
    assert job.snapshot().status == "done"
    assert job.snapshot().elapsed >= 0
    assert job.peek() == "done"


def test_take_removes_the_job_so_result_is_consumed_once() -> None:
    """``take`` 拿走一次就摘掉：否则同一份结果会被页面反复当"新结果"贴出来。"""
    job = runner.submit("exec", runner.KIND_EXECUTE, "图", lambda _job: 42)
    assert _wait(lambda: not job.snapshot().running)

    first = runner.take("exec")
    assert first is not None and first.peek() == 42
    assert runner.take("exec") is None
    assert runner.job_of("exec") is None


def test_take_while_running_does_not_remove() -> None:
    """还没跑完时 take 返回 None 且**不摘**：页面据此继续画进度。"""
    release = threading.Event()
    job = runner.submit("read", runner.KIND_READ, "手绘照片", lambda _job: release.wait(1))
    assert runner.take("read") is None
    assert runner.job_of("read") is job
    release.set()
    assert _wait(lambda: not job.snapshot().running)


def test_failed_work_keeps_exception_for_the_page() -> None:
    """异常要落成 failed + 原始异常对象：上传页靠它区分"能力边界"和"真故障"。"""

    def boom(_job: runner.Job) -> Any:
        raise ValueError("这张图读不出来")

    job = runner.submit("read", runner.KIND_READ, "手绘照片", boom)
    assert _wait(lambda: not job.snapshot().running)

    view = job.snapshot()
    assert view.status == "failed"
    assert "ValueError" in view.error
    assert isinstance(view.exc, ValueError), "页面要用原始异常做 isinstance 判断"
    assert job.peek() is None


def test_cancel_stops_at_the_next_event() -> None:
    """取消在下一个 ``progress`` 处生效，状态落成 cancelled（不是 failed）。"""

    def work(job: runner.Job) -> str:
        for _ in range(10_000):
            job.progress()
            time.sleep(0.001)
        return "跑完了"

    job = runner.submit("exec", runner.KIND_EXECUTE, "长循环", work)
    assert _wait(lambda: job.snapshot().steps > 0)
    runner.cancel("exec")

    assert _wait(lambda: not job.snapshot().running)
    view = job.snapshot()
    assert view.status == "cancelled"
    assert view.error == ""
    assert job.peek() is None


def test_submit_twice_while_running_returns_the_same_job() -> None:
    """连点两下"开始执行"只能有一个任务：否则第二遍结果会顶掉第一遍。"""
    release = threading.Event()
    first = runner.submit("exec", runner.KIND_EXECUTE, "图", lambda _job: release.wait(1))
    second = runner.submit("exec", runner.KIND_EXECUTE, "图", lambda _job: "第二个")
    assert second is first
    release.set()
    assert _wait(lambda: not first.snapshot().running)


def test_progress_counts_steps_and_records_message() -> None:
    """``progress`` 记步数、留最近一条说明 —— 侧栏那张卡显示的就是这两样。"""

    class _Event:
        node_id = "n3"
        message = "登录 → 校验"

    job = runner.Job(kind=runner.KIND_EXECUTE, title="图", label="执行")
    job.progress(_Event())
    job.progress(_Event())
    view = job.snapshot()
    assert view.steps == 2
    assert "n3" in view.message and "校验" in view.message
    assert view.kind_cn == "执行"


def test_clear_drops_an_unfinished_job() -> None:
    """换图 / 换输入时 clear 要真的摘掉，否则旧任务的结果会落到新图上。"""
    release = threading.Event()
    runner.submit("exec", runner.KIND_EXECUTE, "图", lambda _job: release.wait(1))
    runner.clear("exec")
    assert runner.job_of("exec") is None
    release.set()
