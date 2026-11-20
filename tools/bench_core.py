"""核心链路压测（D10）—— 大图与长循环的耗时 / 内存 / 事件数。

为什么要有这个脚本：`pytest` 只保证"对不对"，不保证"卡不卡"。D10 之前
「求和 1..1000」会撞 1000 步上限报"疑似死循环"，而 15 万步的图会把
69 MB 事件留在内存里、并把总耗时从 1.8 s 拖到 12.7 s（GC 分代回收被拖垮）。
这些现象在功能测试里全都看不出来。

用法::

    .venv\\Scripts\\python.exe tools\\bench_core.py            # 打印表格
    .venv\\Scripts\\python.exe tools\\bench_core.py --check     # 超阈值时非零退出（可进 CI）
"""

from __future__ import annotations

import argparse
import sys
import time
import tracemalloc
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from engines.code_generator import generate  # noqa: E402
from engines.dispatch import run_graph  # noqa: E402
from engines.execution_engine import ProgramInterpreter  # noqa: E402
from engines.logic_validator import validate_graph  # noqa: E402
from engines.test_generator import run_and_verify  # noqa: E402
from ir.flow_ir import FlowGraph, parse_graph  # noqa: E402

#: 单次执行的时间上限（秒）。机器差异大，留足余量，只抓"数量级退化"。
SLOW_SECONDS = 5.0


def chain_graph(n: int) -> FlowGraph:
    """n 个 PROCESS 节点的线性图：没有分支可提前结束，最坏情况。"""
    nodes = [
        {"id": "s", "kind": "START"},
        {"id": "in", "kind": "INPUT", "params": {"var": "x"}},
    ]
    edges = [{"from": "s", "to": "in"}]
    prev = "in"
    for i in range(n):
        nid = f"p{i}"
        nodes.append({"id": nid, "kind": "PROCESS", "params": {"assign": f"x = x + {i % 7 + 1}"}})
        edges.append({"from": prev, "to": nid})
        prev = nid
    nodes += [
        {"id": "out", "kind": "OUTPUT", "params": {"expr": "x"}},
        {"id": "e", "kind": "END"},
    ]
    edges += [{"from": prev, "to": "out"}, {"from": "out", "to": "e"}]
    return parse_graph(
        {
            "domain": "flowchart",
            "name": f"链式 {n}",
            "nodes": nodes,
            "edges": edges,
            "variables": {"x": {"type": "int", "default": 0}},
            "provenance": {"source": "manual"},
        }
    )


def loop_graph() -> FlowGraph:
    """``while i < n: t += i`` —— 正常但步数随 n 线性增长。"""
    return parse_graph(
        {
            "domain": "flowchart",
            "name": "累加 1 到 n",
            "nodes": [
                {"id": "s", "kind": "START"},
                {"id": "in", "kind": "INPUT", "params": {"var": "n"}},
                {"id": "i0", "kind": "PROCESS", "params": {"assign": "i = 0"}},
                {"id": "t0", "kind": "PROCESS", "params": {"assign": "t = 0"}},
                {"id": "w", "kind": "WHILE", "params": {"expr": "i < n"}},
                {"id": "b", "kind": "PROCESS", "params": {"assign": "t = t + i"}},
                {"id": "i1", "kind": "PROCESS", "params": {"assign": "i = i + 1"}},
                {"id": "o", "kind": "OUTPUT", "params": {"expr": "t"}},
                {"id": "e", "kind": "END"},
            ],
            "edges": [
                {"from": "s", "to": "in"},
                {"from": "in", "to": "i0"},
                {"from": "i0", "to": "t0"},
                {"from": "t0", "to": "w"},
                {"from": "w", "to": "b", "type": "conditional", "label": "True"},
                {"from": "b", "to": "i1"},
                {"from": "i1", "to": "w"},
                {"from": "w", "to": "o", "type": "conditional", "label": "False"},
                {"from": "o", "to": "e"},
            ],
            "variables": {
                "n": {"type": "int", "default": 10},
                "i": {"type": "int", "default": 0},
                "t": {"type": "int", "default": 0},
            },
            "provenance": {"source": "manual"},
        }
    )


class _Executor:
    def run(self, graph: FlowGraph, inputs: dict | None = None):  # noqa: ANN201
        return run_graph(graph, inputs or {})


def _time(fn, *args) -> tuple[float, object]:
    t0 = time.perf_counter()
    out = fn(*args)
    return time.perf_counter() - t0, out


def bench_big_graphs(sizes: list[int]) -> list[tuple[str, float]]:
    rows: list[tuple[str, float]] = []
    for n in sizes:
        graph = chain_graph(n)
        for label, fn in (
            ("validate", lambda g=graph: validate_graph(g)),
            ("execute", lambda g=graph: run_graph(g, {"x": 0})),
            ("generate_code", lambda g=graph: generate(g)),
            ("generate_tests", lambda g=graph: run_and_verify(g, _Executor())),
        ):
            dt, _ = _time(fn)
            rows.append((f"{n:>4} 节点 · {label}", dt))
    return rows


def bench_loops(cases: list[int]) -> list[dict]:
    out: list[dict] = []
    for n in cases:
        graph = loop_graph()
        # 计时与测内存必须分开跑：tracemalloc 会 hook 每一次分配，
        # 开着它计时会把 90k 步从 1s 虚增到 7s（踩过，差点误判成性能没改善）。
        dt, result = _time(lambda g=graph, k=n: ProgramInterpreter(g).run({"n": k}))
        tracemalloc.start()
        ProgramInterpreter(graph).run({"n": n})
        _cur, peak = tracemalloc.get_traced_memory()
        tracemalloc.stop()
        out.append(
            {
                "n": n,
                "steps": result.steps,
                "events": len(result.events),
                "truncated": result.events_truncated,
                "seconds": dt,
                "peak_mb": peak / 1024 / 1024,
                "ok": result.success,
            }
        )
    return out


def main() -> int:
    parser = argparse.ArgumentParser(description="核心链路压测")
    parser.add_argument("--check", action="store_true", help="超过阈值时返回非零退出码")
    args = parser.parse_args()

    print("== 大图四关（节点越多越慢，但应当是线性的）==")
    rows = bench_big_graphs([50, 200, 500])
    slow: list[str] = []
    for label, dt in rows:
        flag = ""
        if dt > SLOW_SECONDS:
            slow.append(f"{label} 用时 {dt:.1f}s")
            flag = "  ← 超阈值"
        print(f"  {label:<28} {dt * 1000:8.1f} ms{flag}")

    print("\n== 长循环（步数 / 事件数 / 内存）==")
    print(f"  {'n':>6}  {'步数':>8}  {'事件':>7}  {'截断':>5}  {'耗时':>7}  {'峰值':>8}")
    for row in bench_loops([1000, 10000, 30000]):
        print(
            f"  {row['n']:>6}  {row['steps']:>8}  {row['events']:>7}  "
            f"{'是' if row['truncated'] else '否':>5}  {row['seconds']:>6.2f}s  "
            f"{row['peak_mb']:>7.1f}MB"
        )
        if not row["ok"]:
            slow.append(f"n={row['n']} 执行失败")
        if row["seconds"] > SLOW_SECONDS:
            slow.append(f"n={row['n']} 用时 {row['seconds']:.1f}s")

    if slow:
        print("\n[不达标]")
        for item in slow:
            print("  -", item)
        return 1 if args.check else 0

    print("\n[达标] 无单项超过 " f"{SLOW_SECONDS:.0f}s")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
