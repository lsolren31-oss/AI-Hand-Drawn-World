"""演示案例的执行内核（D11）—— 一个案例跑完四关，返回结构化结论。

为什么要单独一个模块：``main.py demo`` 只是渲染层，真正的判定逻辑要能被测试直接调用。
演示脚本最大的风险是"彩排时好好的、上台时图被人改了"——所以这里把
「案例清单 → 图 → 预期输出」的比对做成代码，``tests/test_demo_cases.py`` 每次 CI 都跑。

四关的口径与 ``tests/test_service_matrix.py`` 完全一致（诊断 / 执行 / 代码 / 测试），
区别只是这里**按案例清单**跑，并比对人工写在 ``cases.json`` 里的预期输出。
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from engines.errors import GenerationError
from ir.flow_ir import FlowGraph, load_graph
from services import AppService

#: 仓库根（本文件在 tools/ 下）。案例清单里的图路径都相对它。
REPO_ROOT = Path(__file__).resolve().parent.parent

#: 案例清单
CASES_PATH = REPO_ROOT / "assets" / "examples" / "cases.json"

__all__ = [
    "CASES_PATH",
    "REPO_ROOT",
    "CaseResult",
    "CaseError",
    "CheckOutcome",
    "load_cases",
    "run_case",
]


class CaseError(Exception):
    """案例清单本身有问题（文件缺失 / JSON 坏 / 字段不全）。

    与"案例跑挂了"区分开：这是**演示资产坏了**，必须在彩排前就发现，
    所以消息里要直接给出文件路径和缺什么。
    """


@dataclass
class CheckOutcome:
    """一次「给定输入 → 期望输出」的比对结果。"""

    inputs: dict[str, Any]
    note: str
    expected: dict[str, Any]
    actual: dict[str, Any]
    steps: int
    ok: bool
    error: str | None = None


@dataclass
class CaseResult:
    case: dict[str, Any]
    graph: FlowGraph | None
    issues: list[Any] = field(default_factory=list)
    checks: list[CheckOutcome] = field(default_factory=list)
    code: str = ""
    code_compiles: bool = False
    entry: str = ""
    report: Any = None
    tests_unsupported: str | None = None
    timings: dict[str, float] = field(default_factory=dict)
    failure: str | None = None

    @property
    def error_issues(self) -> list[Any]:
        return [issue for issue in self.issues if issue.severity == "error"]

    @property
    def ok(self) -> bool:
        """四关全过才算过。'测试不支持' 不算失败（那是能力边界，页面也如实展示）。"""
        if self.failure or self.graph is None:
            return False
        if self.error_issues:
            return False
        if not all(check.ok for check in self.checks):
            return False
        if not self.code_compiles:
            return False
        if self.report is not None and self.report.failed:
            return False
        return True


def load_cases(path: Path | None = None) -> list[dict[str, Any]]:
    """读案例清单并按 ``order`` 排序。坏数据一律抛 ``CaseError``，不静默跳过。"""
    import json

    target = Path(path) if path is not None else CASES_PATH
    if not target.is_file():
        raise CaseError(f"案例清单不存在：{target}")
    try:
        payload = json.loads(target.read_text(encoding="utf-8"))
    except ValueError as exc:
        raise CaseError(f"案例清单不是合法 JSON：{target}（{exc}）") from exc

    cases = payload.get("cases")
    if not isinstance(cases, list) or not cases:
        raise CaseError(f"案例清单里没有 cases 数组：{target}")

    for case in cases:
        missing = [key for key in ("id", "title", "graph", "checks") if key not in case]
        if missing:
            raise CaseError(f"案例 {case.get('id', '<无 id>')} 缺字段：{'、'.join(missing)}")

    return sorted(cases, key=lambda c: (c.get("order", 999), c["id"]))


def _matches(expected: Any, actual: Any, tolerance: float) -> bool:
    """比对单个输出值。

    布尔要先判：Python 里 ``True == 1``，不单独处理会把 ``is_prime`` 的
    True/1 混为一谈。浮点按容差比（3.14*3*3 是 28.259999999999998）。
    """
    if isinstance(expected, bool) or isinstance(actual, bool):
        return expected is actual
    if isinstance(expected, (int, float)) and isinstance(actual, (int, float)):
        return abs(float(expected) - float(actual)) <= tolerance
    return expected == actual


def _brief(value: Any) -> str:
    """报错里给人看的短值：浮点收尾，布尔写中文。

    ``28.259999999999998`` 打在屏幕上像是算错了，观众第一反应是"这系统不靠谱"。
    """
    if isinstance(value, bool):
        return "是" if value else "否"
    if isinstance(value, float):
        return f"{value:.6g}"
    return repr(value)


def _check(
    service: AppService,
    graph: FlowGraph,
    spec: dict[str, Any],
    tolerance: float,
) -> CheckOutcome:
    inputs = dict(spec.get("inputs") or {})
    expected = dict(spec.get("expect") or {})
    result = service.execute(graph, inputs)

    mismatched = {
        key: result.outputs.get(key)
        for key, want in expected.items()
        if not _matches(want, result.outputs.get(key), tolerance)
    }
    ok = result.success and not mismatched
    error = result.error
    if ok is False and error is None and mismatched:
        error = "输出不符：" + "、".join(
            f"{k} 实际 {_brief(v)}，期望 {_brief(expected[k])}" for k, v in mismatched.items()
        )

    return CheckOutcome(
        inputs=inputs,
        note=str(spec.get("note") or ""),
        expected=expected,
        actual=dict(result.outputs),
        steps=result.steps,
        ok=ok,
        error=error,
    )


def run_case(
    case: dict[str, Any],
    *,
    repo_root: Path | None = None,
    service: AppService | None = None,
) -> CaseResult:
    """跑完一个案例的四关。**永远不抛异常**——失败信息放进 ``CaseResult.failure``。

    为什么不抛：彩排时要"一次看到三个案例各自哪里坏了"，第一个就抛栈会让人
    逐个试错。结构性错误（图读不进来）也只在当前案例失败，不影响后面的。
    """
    root = Path(repo_root) if repo_root is not None else REPO_ROOT
    svc = service or AppService()
    out = CaseResult(case=case, graph=None)
    tolerance = float(case.get("tolerance", 0.0))

    graph_path = root / str(case["graph"])
    if not graph_path.is_file():
        out.failure = f"图文件不存在：{graph_path}"
        return out

    t0 = time.perf_counter()
    try:
        graph = load_graph(graph_path)
    except Exception as exc:  # noqa: BLE001 - 坏图不该让整个演示脚本崩
        out.failure = f"图读不进来：{type(exc).__name__}: {exc}"
        return out
    out.graph = graph

    t1 = time.perf_counter()
    out.issues = svc.validate(graph)
    out.timings["diagnose"] = time.perf_counter() - t1

    t2 = time.perf_counter()
    for spec in case["checks"]:
        out.checks.append(_check(svc, graph, spec, tolerance))
    out.timings["execute"] = time.perf_counter() - t2

    t3 = time.perf_counter()
    try:
        out.code = svc.generate_code(graph)
        compile(out.code, "<demo>", "exec")
        out.code_compiles = True
        out.entry = "solve" if "def solve(" in out.code else "run"
    except Exception as exc:  # noqa: BLE001 - 生成失败要显示原因，不是抛栈
        out.failure = f"代码生成失败：{type(exc).__name__}: {exc}"
    out.timings["code"] = time.perf_counter() - t3

    t4 = time.perf_counter()
    try:
        out.report = svc.generate_tests(graph)
    except GenerationError as exc:
        # 能力边界：workflow 没有逐用例测试。演示时要如实说，不能当失败也不能假装通过
        out.tests_unsupported = str(exc)
    except Exception as exc:  # noqa: BLE001
        out.failure = f"测试生成失败：{type(exc).__name__}: {exc}"
    out.timings["tests"] = time.perf_counter() - t4

    out.timings["total"] = time.perf_counter() - t0
    return out
