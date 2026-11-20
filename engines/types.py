"""执行期共享数据类型 —— 引擎与界面之间的数据契约（A 负责，D1 冻结）。

``StepEvent`` 是 C 的可视化页唯一消费的数据源：按 ``step`` 顺序回放，
高亮 ``node_id``，刷新 ``variables`` 表格。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Literal


@dataclass(slots=True)
class StepEvent:
    step: int                    # 第几步（从 1 开始）
    node_id: str                 # 当前节点
    kind: str                    # 节点类型
    action: str                  # 进入 / 执行 / 判断 / 结束
    variables: dict[str, Any] = field(default_factory=dict)  # 执行后变量快照
    result: Any = None           # 节点产出
    next_node: str | None = None  # 下一步去哪
    status: Literal["running", "success", "failed", "skipped"] = "success"
    message: str = ""            # 给用户看的一句话


@dataclass
class ExecutionResult:
    success: bool
    outputs: dict[str, Any] = field(default_factory=dict)
    final_variables: dict[str, Any] = field(default_factory=dict)
    events: list[StepEvent] = field(default_factory=list)
    error: str | None = None
    steps: int = 0
    #: 事件流是否被截断（``events`` 只保留前 ``exec_max_events`` 条）。
    #: ``steps`` 永远是真实步数 —— 长循环跑 15 万步是正常的，但把 15 万个变量快照
    #: 全留下会吃掉几十 MB 并把 GC 拖成 O(n²)（实测 3 万步 1.3s / 15 万步 12.7s）。
    events_truncated: bool = False


@dataclass
class Issue:
    node_id: str | None
    severity: Literal["error", "warning"]
    code: str            # E001 节点断开 / E002 不可达 / E003 判断单出口 …
    message: str
    suggestion: str = ""


@dataclass
class TestCase:
    inputs: dict[str, Any]
    expected: Any
    purpose: str


@dataclass
class TestReport:
    total: int
    passed: int
    failed: int
    details: list[dict[str, Any]]   # 每行：case / actual / ok


__all__ = ["StepEvent", "ExecutionResult", "Issue", "TestCase", "TestReport"]
