"""项目启动入口（A1）。

用法::

    python main.py            # 环境自检（默认）
    python main.py check      # 同上，显式
    python main.py ui         # 启动 Streamlit 界面（需 C 的 interface/app.py 就绪）
    python main.py kinds      # 列出节点类型、必填参数与 handler 注册状态
    python main.py run x.flow.json -i n=7   # 执行图（flowchart/workflow 自动分派）并打印事件流
    python main.py validate x.flow.json     # 逻辑诊断（A8）：只看得出 Exxx 问题，不执行
    python main.py version    # 打印关键依赖版本
    python main.py roadmap x.roadmap.json   # 渲染论文用矢量技术路线图（SVG）

说明：``main.py`` 在任何人合并到 main 前都必须能跑起来（协作规范第 7 节）。
因此本文件对缺失的模块做降级提示，而不是抛栈。
"""

from __future__ import annotations

import argparse
import subprocess
import sys
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent

# Windows 控制台默认 GBK，中文输出会抛 UnicodeEncodeError；统一转 UTF-8
if hasattr(sys.stdout, "reconfigure"):
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    except Exception:  # noqa: BLE001 - 某些宿主不支持 reconfigure
        pass

CHECKS = [
    "config",
    "ir.flow_ir",
    "engines.types",
    "engines.expression",
    "engines.context",
    "engines.execution_engine",
    "engines.workflow_scheduler",
    "engines.dispatch",
    "engines.logic_validator",
    "services",
    "diagram",
]


def _check_imports() -> tuple[bool, list[str]]:
    """逐个 import 关键模块，返回 (是否全通过, 报告行)。"""
    import importlib

    lines: list[str] = []
    ok = True
    for mod in CHECKS:
        try:
            importlib.import_module(mod)
            lines.append(f"  [OK]   {mod}")
        except Exception as exc:  # noqa: BLE001 - 自检要展示任意异常
            ok = False
            lines.append(f"  [FAIL] {mod}: {type(exc).__name__}: {exc}")
    return ok, lines


def _check_versions() -> list[str]:
    """打印关键依赖版本，方便群里对齐环境。"""
    from importlib import metadata

    lines: list[str] = [f"  python      {sys.version.split()[0]}  ({sys.executable})"]
    for dist in ("pydantic", "networkx", "streamlit", "pandas", "python-dotenv"):
        try:
            version = metadata.version(dist)
        except metadata.PackageNotFoundError:
            version = "(未安装)"
        lines.append(f"  {dist:<12} {version}")
    return lines


def cmd_check(_: argparse.Namespace) -> int:
    from config import get_settings

    settings = get_settings()
    print("== Sketch2World 环境自检 ==")
    print("\n[依赖版本]")
    print("\n".join(_check_versions()))

    print("\n[模块导入]")
    ok, lines = _check_imports()
    print("\n".join(lines))

    print("\n[配置]")
    print(f"  base_dir      {settings.base_dir}")
    print(f"  storage_dir   {settings.storage_dir}")
    print(f"  exec_max_steps {settings.exec_max_steps}")
    # 别写成"无 key 就不可用"：没 key 时文字通道照样能跑，只是退化成模板 + 关键词，
    # 覆盖的说法有限。这里说清楚差别，免得有人以为断了 key 界面就废了。
    llm_note = "走模型：任意描述可生成" if settings.llm_ready else "走模板+关键词：覆盖说法有限，能跑"
    print(f"  llm_ready     {settings.llm_ready}（{llm_note}）")

    print("\n[结论]", "全部通过" if ok else "存在失败项")
    return 0 if ok else 1


def cmd_ui(_: argparse.Namespace) -> int:
    app = BASE_DIR / "interface" / "app.py"
    if not app.exists():
        print("界面尚未就绪：interface/app.py 不存在。")
        print("这是成员 C 的任务（C1）。当前可用 python main.py check 做环境自检。")
        return 2
    return subprocess.call(
        [sys.executable, "-m", "streamlit", "run", str(app), "--server.headless=true"]
    )


def cmd_version(_: argparse.Namespace) -> int:
    print("\n".join(_check_versions()))
    return 0


def _display_width(text: str) -> int:
    """按终端显示宽度计算（中文占 2 列），用于对齐表格。"""
    import unicodedata

    return sum(2 if unicodedata.east_asian_width(ch) in "WF" else 1 for ch in text)


def _pad(text: str, width: int) -> str:
    """按显示宽度左对齐补空格。"""
    return text + " " * max(0, width - _display_width(text))


def cmd_kinds(args: argparse.Namespace) -> int:
    """打印节点类型 / 元数据 / 必填参数 / handler 注册状态。"""
    from engines.handlers import load_default_handlers
    from ir.registry import describe_kinds

    load_default_handlers()

    domain = None
    if args.domain:
        from ir.flow_ir import Domain

        domain = Domain(args.domain)

    rows = describe_kinds(domain)
    headers = ("kind", "中文名", "分类", "domain", "必填参数", "handler")
    widths = (12, 10, 8, 18, 24, 0)

    print(f"节点类型共 {len(rows)} 种" + (f"（domain={args.domain}）" if args.domain else ""))
    print("-" * 110)
    print("  ".join(_pad(h, w) for h, w in zip(headers, widths, strict=True)))
    print("-" * 110)
    for row in rows:
        cells = (
            row["kind"],
            row["name_zh"],
            row["category"],
            row["domains"],
            row["params"],
            "已注册" if row["registered"] else "未注册",
        )
        print("  ".join(_pad(c, w) for c, w in zip(cells, widths, strict=True)).rstrip())
    print("-" * 110)
    missing = [r["kind"] for r in rows if not r["registered"]]
    print("未注册 handler：", ", ".join(missing) if missing else "无")
    return 0


def _parse_inputs(pairs: list[str] | None) -> dict:
    """把 ``-i n=7 -i name=abc`` 解析成 ``{"n": 7, "name": "abc"}``。

    值一律先按 JSON 解析（``7`` / ``3.5`` / ``true`` / ``"文本"`` / ``[1,2]`` 都支持），
    解析失败则当普通字符串——所以中文输入不加引号也能用。
    """
    import json

    result: dict = {}
    for pair in pairs or []:
        if "=" not in pair:
            raise SystemExit(f"--input 需要 键=值 形式，收到 {pair!r}")
        key, raw = pair.split("=", 1)
        key = key.strip()
        if not key:
            raise SystemExit(f"--input 的键不能为空：{pair!r}")
        text = raw.strip()
        try:
            result[key] = json.loads(text)
        except json.JSONDecodeError:
            result[key] = text
    return result


def _parse_case(text: str) -> dict:
    """把 ``user=alice,pwd=abc|登录成功`` 解析成一条用例。

    竖线左边是输入（与 ``-i`` 同一套写法，逗号分隔），右边是期望输出。
    没有竖线就只算"跑这组输入"，期望留空 —— 那不会被当成"验过了"。
    """
    head, _, tail = text.partition("|")
    pairs = [part.strip() for part in head.split(",") if part.strip()]
    return {"inputs": _parse_inputs(pairs), "expect": tail.strip()}


def cmd_run(args: argparse.Namespace) -> int:
    """执行一个 .flow.json，打印逐步事件流与最终输出（演示 / 自测用）。"""
    import json
    from dataclasses import asdict

    from pydantic import ValidationError

    from engines.dispatch import run_graph
    from engines.errors import EngineError
    from ir.flow_ir import load_graph

    try:
        graph = load_graph(args.file)
    except (ValidationError, OSError, ValueError) as exc:
        # 存档坏了（结构不合规 / 文件不存在 / JSON 语法错）不该抛栈给用户看
        print(f"无法读取 {args.file}：{type(exc).__name__}: {exc}")
        return 2

    inputs = _parse_inputs(args.input)

    try:
        result = run_graph(graph, inputs, max_steps=args.max_steps)
    except EngineError as exc:
        print(f"执行失败（结构性错误，图本身有问题）：{exc}")
        return 2

    if args.json:
        print(json.dumps(asdict(result), ensure_ascii=False, indent=2, default=str))
        return 0 if result.success else 1

    print(f"图 {graph.name!r}（{graph.domain.value}）· {len(graph.nodes)} 节点 · 输入 {inputs or '{}'}")
    print("-" * 108)
    print("  ".join(_pad(h, w) for h, w in zip(("步", "节点", "动作", "状态"), (4, 16, 8, 8), strict=True))
          + "  说明")
    print("-" * 108)
    for event in result.events:
        cells = (
            str(event.step),
            event.node_id,
            event.action,
            "失败" if event.status == "failed" else "成功",
        )
        prefix = "  ".join(_pad(c, w) for c, w in zip(cells, (4, 16, 8, 8), strict=True))
        print(f"{prefix}  {event.message}")
    print("-" * 108)

    print(f"步数 {result.steps} · 结果 {'成功' if result.success else '失败'}")
    if result.outputs:
        print("输出：")
        for name, value in result.outputs.items():
            print(f"  {name} = {value!r}")
    print(f"最终变量：{result.final_variables}")
    if result.error:
        print(f"错误：{result.error}")
    return 0 if result.success else 1


def cmd_validate(args: argparse.Namespace) -> int:
    """逻辑诊断（A8）：打印 Exxx 问题，**不执行图**。

    返回码：0 = 无 error（可能有 warning）/ 1 = 有 error / 2 = 图读不进来。
    """
    import json
    from dataclasses import asdict

    from pydantic import ValidationError

    from engines.logic_validator import has_errors, summarize, validate_graph
    from ir.flow_ir import load_graph

    try:
        graph = load_graph(args.file)
    except (ValidationError, OSError, ValueError) as exc:
        print(f"无法读取 {args.file}：{type(exc).__name__}: {exc}")
        return 2

    issues = validate_graph(graph)

    if args.json:
        print(json.dumps([asdict(i) for i in issues], ensure_ascii=False, indent=2))
        return 1 if has_errors(issues) else 0

    print(f"图 {graph.name!r}（{graph.domain.value}）· {len(graph.nodes)} 节点 · {len(graph.edges)} 条边")
    print("-" * 108)
    if not issues:
        print("未发现逻辑问题。")
        return 0

    for issue in issues:
        severity = "错误" if issue.severity == "error" else "警告"
        prefix = "  ".join(
            _pad(c, w)
            for c, w in zip((severity, issue.code, issue.node_id or "-"), (6, 6, 14), strict=True)
        )
        print(f"{prefix}  {issue.message}")
        if issue.suggestion:
            print(" " * 28 + f"建议：{issue.suggestion}")
    print("-" * 108)
    print(f"结论：{summarize(issues)}")
    return 1 if has_errors(issues) else 0


def _fmt_ms(seconds: float) -> str:
    """耗时：小于 1 秒给毫秒，否则给秒（彩排时一眼看出哪关慢）。"""
    return f"{seconds * 1000:.1f}ms" if seconds < 1 else f"{seconds:.2f}s"


def _fmt_value(value: object) -> str:
    """把输出值显示成人能读的样子：字符串不加引号，布尔写中文，浮点不留尾巴。

    浮点必须收：``3.14*3*3`` 出来是 28.259999999999998，直接打在屏幕上
    像是算错了，观众第一反应会是"这系统不靠谱"。
    """
    if isinstance(value, bool):
        return "是" if value else "否"
    if isinstance(value, str):
        return f"「{value}」"
    if isinstance(value, float):
        return f"{value:.6g}"
    return repr(value)


def cmd_demo(args: argparse.Namespace) -> int:
    """演示案例一键彩排（D11）—— **不联网、不调模型**。

    为什么要有这条命令：彩排和上台之间最容易出的事不是代码坏了，而是
    「图被人改了 / 预期输出记错了 / 哪一关其实早就红了却没人发现」。
    这里按 ``assets/examples/cases.json`` 把三个案例的四关全跑一遍并比对预期输出，
    断网也能跑 —— 现场最坏情况下的兜底路线，正是这条。
    """
    from tools.demo_cases import CASES_PATH, CaseError, load_cases, run_case

    try:
        cases = load_cases()
    except CaseError as exc:
        print(f"演示资产有问题：{exc}")
        print(f"清单位置：{CASES_PATH}")
        return 2

    if args.list:
        print(f"演示案例共 {len(cases)} 个（清单：{CASES_PATH}）")
        print("-" * 96)
        for case in cases:
            print(f"{_pad(case['id'], 16)}{_pad(case['title'], 20)}{case.get('story', '')}")
        print("-" * 96)
        print("用法：python main.py demo           全跑并打印四关")
        print("      python main.py demo --check   精简输出，失败非零退出（彩排门禁）")
        return 0

    if args.case and args.case != "all":
        cases = [case for case in cases if case["id"] == args.case]
        if not cases:
            print(f"没有 id 为 {args.case!r} 的案例。")
            return 2

    results = [run_case(case) for case in cases]
    failures: list[str] = []

    for index, result in enumerate(results, start=1):
        case = result.case
        if args.check:
            mark = "通过" if result.ok else "失败"
            detail = ""
            if result.failure:
                detail = result.failure
            elif not result.ok:
                detail = "；".join(
                    check.error or "输出不符" for check in result.checks if not check.ok
                ) or "见完整输出"
            print(
                f"[{'✓' if result.ok else '✗'}] {_pad(case['id'], 16)}{_pad(case['title'], 20)}"
                f"{mark}  {_fmt_ms(result.timings.get('total', 0.0))}  {detail}"
            )
            if not result.ok:
                failures.append(case["id"])
            continue

        graph = result.graph
        head = f"{_pad(case['id'], 16)}{case['title']}"
        scale = f"  {graph.domain.value} · {len(graph.nodes)} 节点 · {len(graph.edges)} 条边" if graph else ""
        print(f"[{index}/{len(results)}] {head}{scale}")
        print(f"      故事  {case.get('story', '')}")

        if result.failure:
            print(f"      ✗ 失败  {result.failure}")
            failures.append(case["id"])
            continue

        # 诊断
        if result.error_issues:
            print(f"      诊断  ✗ {len(result.error_issues)} 个 error：" + "、".join(i.code for i in result.error_issues))
        else:
            warn = len(result.issues)
            print(f"      诊断  ✓ 无问题{'（' + str(warn) + ' 条提醒）' if warn else ''}")

        # 执行（每个 check 一行）
        for check in result.checks:
            args_text = "、".join(f"{k}={v!r}" for k, v in check.inputs.items()) or "无输入"
            outs = "、".join(f"{k} = {_fmt_value(v)}" for k, v in check.actual.items())
            mark = "✓" if check.ok else "✗"
            note = f"（{check.note}）" if check.note else ""
            print(f"      执行  {mark} {args_text} → {outs} · {check.steps} 步{note}")
            if not check.ok and check.error:
                print(f"             {check.error}")

        # 代码
        if result.code_compiles:
            lines = len(result.code.splitlines())
            print(f"      代码  ✓ {lines} 行，编译通过，入口 {result.entry}()")
        else:
            print("      代码  ✗ 生成失败或编译不通过")

        # 测试
        if result.tests_unsupported:
            print(f"      测试  ⏭ 不适用（{result.tests_unsupported}）")
        elif result.report is not None:
            report = result.report
            mark = "✓" if report.failed == 0 else "✗"
            print(f"      测试  {mark} {report.passed}/{report.total} 全绿")
        else:
            print("      测试  ✗ 未生成")

        print("      讲点  · " + "\n            · ".join(case.get("demo_points") or ["—"]))
        if case.get("fallback"):
            print(f"      弃案  {case['fallback']}")
        timings = result.timings
        print(
            "      用时  "
            f"诊断 {_fmt_ms(timings.get('diagnose', 0))} · "
            f"执行 {_fmt_ms(timings.get('execute', 0))} · "
            f"代码 {_fmt_ms(timings.get('code', 0))} · "
            f"测试 {_fmt_ms(timings.get('tests', 0))}"
        )
        if not result.ok:
            failures.append(case["id"])
        print()

    total = len(results)
    if failures:
        print("-" * 96)
        print(f"结论：{total - len(failures)}/{total} 通过；失败：{'、'.join(failures)}")
        return 1

    if not args.check:
        print("-" * 96)
        print(f"结论：{total}/{total} 全部通过（诊断 / 执行 / 代码 / 测试四关）")
        print("现场提示")
        print("  · 断网 / 没配 key：以上链路照跑（用的是预生成 IR，不调模型）")
        print("  · 想看「文字 → IR」：需要 LLM key，或 data/llm_cache 里有缓存")
        print("  · 哪一步颜色不对：先跑 python main.py check")
    return 0


def cmd_roundtrip(args: argparse.Namespace) -> int:
    """往返一致性门禁：图 → 代码 → 图'，比控制流骨架与入参契约。

    不给 ``file`` 就把内置样例全跑一遍（流程图都跑，workflow 自动略过）。
    返回码：0 = 无不一致（跳过会单独统计）/ 1 = 有不一致 / 2 = 图读不进来。

    为什么单独做成一条命令：这条门禁的价值全在"**跑得够勤**"。挂在 `pytest` 里只有
    提交时才动；做成命令行，改完 ``code_generator`` 或 ``code_reader`` 随时能敲一下。
    """
    import json as _json
    from dataclasses import asdict
    from pathlib import Path

    from pydantic import ValidationError

    from engines.roundtrip import LANGUAGES, check_roundtrip
    from ir.flow_ir import load_graph

    langs = tuple(s.strip() for s in (args.lang or "").split(",") if s.strip()) or LANGUAGES
    unknown = [lang for lang in langs if lang not in LANGUAGES]
    if unknown:
        print(f"不支持的语言 {'、'.join(unknown)}；可选：{'、'.join(LANGUAGES)}")
        return 2

    if args.file:
        targets = [Path(args.file)]
    else:
        root = Path(__file__).resolve().parent / "tests" / "fixtures" / "ir"
        targets = sorted(root.glob("*.flow.json"))
        if not targets:
            print(f"找不到内置样例：{root}")
            return 2

    rows: list[tuple[str, object]] = []
    skipped = 0
    failed = 0
    for path in targets:
        try:
            graph = load_graph(path)
        except (ValidationError, OSError, ValueError) as exc:
            print(f"无法读取 {path.name}：{type(exc).__name__}: {exc}")
            return 2
        if graph.domain.value != "flowchart":
            continue
        stem = path.name.removesuffix(".flow.json")
        for lang in langs:
            result = check_roundtrip(graph, lang)
            rows.append((stem, result))
            skipped += 1 if result.status == "skipped" else 0
            failed += 1 if result.status == "fail" else 0

    if args.json:
        print(
            _json.dumps(
                [{"graph": stem, **asdict(result)} for stem, result in rows],
                ensure_ascii=False,
                indent=2,
            )
        )
        return 1 if failed else 0

    print(f"往返一致性门禁：{len({s for s, _ in rows})} 张图 × {len(langs)} 门语言")
    print("-" * 100)
    for stem, result in rows:
        label = {"pass": "通过", "fail": "不一致", "skipped": "跳过"}[result.status]
        head = "  ".join(
            _pad(text, width)
            for text, width in zip((stem, result.language, label), (18, 11, 6), strict=True)
        )
        print(f"{head}  {result.detail}")
        for diff in result.diffs:
            print(" " * 37 + f"· {diff.describe()}")

    print("-" * 100)
    reasons: dict[str, list[str]] = {}
    for stem, result in rows:
        if result.status == "skipped":
            key = result.skip_label
            reasons.setdefault(key, []).append(f"{stem}/{result.language}")
    if reasons:
        print("跳过（不是通过：两条链路各自的已知边界，逐条写明原因）")
        for reason, where in reasons.items():
            print(f"  · {len(where):2d} 例  {reason}")
            print(f"          {'、'.join(where[:6])}{' …' if len(where) > 6 else ''}")

    passed = len(rows) - skipped - failed
    print(f"结论：{passed} 通过 / {skipped} 跳过 / {failed} 不一致")
    if failed:
        print("不一致意味着「图生成出来的代码，读回来已经不是同一张图」——先看上面的行号。")
        return 1
    if skipped:
        print("跳过必须能被解释；如果某条原因已经修好，把对应白名单删掉（见 tests/test_roundtrip.py）。")
    return 0


def cmd_minimize(args: argparse.Namespace) -> int:
    """最小复现：把图缩到"刚好还能复现同一个失败"的最小形状。

    回答的是用户看到 E004 之后的那句"所以呢"：30 个框里，到底是哪个环出不去。
    返回码：0 = 缩出来了（或本来就是最小的）/ 1 = 这张图没有可复现的失败 / 2 = 图读不进来。
    """
    import json as _json
    from pathlib import Path

    from pydantic import ValidationError

    from engines.minimize import minimize
    from ir.flow_ir import load_graph

    try:
        graph = load_graph(Path(args.file))
    except (ValidationError, OSError, ValueError) as exc:
        print(f"无法读取 {args.file}：{type(exc).__name__}: {exc}")
        return 2

    repro = minimize(graph, _parse_inputs(args.input))
    if repro is None:
        print(f"{graph.name}：没有可复现的失败（诊断干净，也没有跑挂的输入）")
        return 1

    if args.json:
        print(
            _json.dumps(
                {
                    "signal": repro.signal,
                    "nodes": repro.nodes,
                    "original_nodes": repro.original_nodes,
                    "removed": list(repro.removed),
                    "checks": repro.checks,
                    "graph": repro.graph.to_dict(),
                },
                ensure_ascii=False,
                indent=2,
            )
        )
        return 0

    print(f"{graph.name}：{repro.summary()}")
    print(f"复现的失败：{repro.signal}")
    print(f"剩下的框：{'、'.join(node.id for node in repro.graph.nodes)}")
    if repro.removed:
        print(f"省掉的框：{'、'.join(repro.removed)}")
    print(f"试删次数：{repro.checks}（每次都要重新解析 + 重新诊断）")
    if args.out:
        Path(args.out).write_text(repro.graph.to_json(), encoding="utf-8")
        print(f"最小复现已写出：{args.out}")
    return 0


def cmd_quiz(args: argparse.Namespace) -> int:
    """从这张图出题（读结果 / 数次数 / 补条件），答案由执行引擎算出来。

    ``--show-answers`` 才打印答案：给学生看的时候不该把答案一起发过去。
    返回码：0 = 出了题 / 1 = 出不了（能力边界，原因会打印）/ 2 = 图读不进来。
    """
    from pathlib import Path

    from pydantic import ValidationError

    from engines.errors import GenerationError
    from engines.quiz import build_quiz
    from ir.flow_ir import load_graph

    try:
        graph = load_graph(Path(args.file))
    except (ValidationError, OSError, ValueError) as exc:
        print(f"无法读取 {args.file}：{type(exc).__name__}: {exc}")
        return 2

    try:
        quiz = build_quiz(graph, count=args.count)
    except GenerationError as exc:
        print(f"出不了题：{exc}")
        return 1

    print(f"{graph.name}：{len(quiz)} 道题（答案由执行引擎跑出来，不是人编的）")
    print("-" * 80)
    for index, question in enumerate(quiz.questions, start=1):
        print(f"{index}. 〔{question.kind_label}〕{question.prompt}")
        if args.show_answers:
            print(f"   答案：{question.answer}")
        if question.hint:
            print(f"   提示：{question.hint}")
    print("-" * 80)
    print(quiz.note)
    return 0


def _print_coverage(coverage) -> None:
    """打印分支覆盖。**没走到的分支必须点名**，只报一个百分比等于没说。

    有分支是靠补出来的用例走到的时候，多打一行"来源"：`4/4 走到` 和
    "4 条都是我自己想的"不是一回事，混在一行里说等于替用户把话吞了。
    """
    if coverage is None or not coverage.branches:
        if coverage is not None and coverage.never_visited:
            print(f"  覆盖：{coverage.summary}")
            print(f"    {coverage.advice}")
        return
    print(f"  覆盖：{coverage.summary}")
    board = coverage.dashboard
    print(
        f"    来源：自己写的 {board['mine']} 条 / 靠补的 {board['borrowed']} 条"
        f" / 只有试跑 {board['trial_only']} 条 / 没人走过 {board['missing']} 条"
    )
    for item in coverage.branches:
        mark = "✅" if item.taken else "❌"
        who = coverage.who_of(item) or "没人走过"
        print(f"    {mark} {item.name}（{who}）")
    if coverage.truncated:
        print("    注意：事件流被截断过（长循环），覆盖只统计留在事件流里的那部分。")
    if not coverage.complete:
        print(f"    {coverage.advice}")


def cmd_prove(args: argparse.Namespace) -> int:
    """可实现性验证：把人话功能图展开成流程，按用例跑一遍。

    回答的是"我这个想法能不能变成一个跑得起来的程序"，结论分五段
    （可实现 / 部分可实现 / 不可实现 / 已验证 / 部分验证通过）。
    返回码：0 = 可实现或已验证 / 1 = 其余 / 2 = 图或用例文件读不进来。
    """
    import json as _json
    from pathlib import Path

    from pydantic import ValidationError

    from engines.blueprint import prove
    from ir.flow_ir import load_graph
    from services import AppService
    from storage.case_store import CaseFileError

    # 两种给法别有歧义：用例（自带输入+期望）与 -i/--expect（单条简写）不混用
    if (args.case or args.cases_file) and (args.input or args.expect):
        print(
            "--case / --cases-file 和 -i / --expect 别混用：前两者自带输入和期望，"
            "写法是 -c \"user=alice,pwd=abc|登录成功\"（可重复）或一个 .cases.json"
        )
        return 2

    try:
        graph = load_graph(Path(args.file))
    except (ValidationError, OSError, ValueError) as exc:
        print(f"无法读取 {args.file}：{type(exc).__name__}: {exc}")
        return 2

    cases: list = []
    if args.cases_file:
        try:
            cases = list(AppService().load_cases(args.cases_file))
        except CaseFileError as exc:
            print(f"用例文件读不懂（{args.cases_file}）：{exc}")
            return 2
        except OSError as exc:
            print(f"打不开用例文件 {args.cases_file}：{exc}")
            return 2
        print(f"从 {args.cases_file} 读到 {len(cases)} 条用例")
    cases += [_parse_case(text) for text in (args.case or [])]

    proof = prove(graph, _parse_inputs(args.input), args.expect, cases=cases or None)
    if args.out and proof.realized.functions:
        Path(args.out).write_text(proof.realized.graph.to_json(), encoding="utf-8")

    saved_note = ""
    if args.save_cases and proof.cases:
        try:
            saved = AppService().save_cases(
                args.save_cases,
                [item.case for item in proof.cases],
                graph_name=graph.name,
            )
        except (CaseFileError, OSError) as exc:
            print(f"用例没能存下来：{exc}")
            return 2
        saved_note = f"{len(proof.cases)} 条用例已存到：{saved}"

    if args.json:
        print(
            _json.dumps(
                {
                    "verdict": proof.verdict,
                    "ok": proof.ok,
                    "expected": proof.expected,
                    "detail": proof.detail,
                    "inputs": proof.inputs,
                    "outputs": proof.outputs,
                    "steps": proof.steps,
                    "saved_cases": saved_note,
                    "coverage": {
                        "total": proof.coverage.total,
                        "covered": proof.coverage.covered,
                        "percent": proof.coverage.percent,
                        "complete": proof.coverage.complete,
                        "truncated": proof.coverage.truncated,
                        "advice": proof.coverage.advice,
                        "attribution": proof.coverage.dashboard,
                        "borrowed": [item.name for item in proof.coverage.borrowed],
                        "never_visited": list(proof.coverage.never_visited),
                        "branches": [
                            {
                                "name": item.name,
                                "taken": item.taken,
                                "who": proof.coverage.who_of(item),
                                "origins": sorted(
                                    {
                                        proof.coverage.origin_of(index)
                                        for index in item.taken_by
                                    }
                                ),
                            }
                            for item in proof.coverage.branches
                        ],
                    },
                    "cases": [
                        {
                            "index": item.index,
                            "inputs": item.inputs,
                            "expect": item.case.expect,
                            "status": item.status,
                            "hit": item.hit,
                            "actual": item.actual,
                            "steps": item.steps,
                            "detail": item.detail,
                        }
                        for item in proof.cases
                    ],
                    "functions": [
                        {
                            "name": f.name,
                            "origin": f.origin,
                            "asks": list(f.asks),
                            "frames": len(f.produced),
                            "detail": f.detail,
                        }
                        for f in proof.realized.functions
                    ],
                },
                ensure_ascii=False,
                indent=2,
            )
        )
        return 0 if proof.verdict in ("可实现", "已验证") else 1

    print(f"{graph.name}：{proof.verdict}")
    print(f"  {proof.detail}")
    if proof.realized.functions:
        print(f"  展开：{proof.realized.summary}")
        short = {"user": "已写", "rule": "规则", "placeholder": "占位"}
        for item in proof.realized.functions:
            asks = "、".join(item.asks) or "复用已有输入"
            origin = short.get(item.origin, item.origin)
            print(f"    · {_pad(item.name, 12)}{_pad(origin, 8)}{len(item.produced)} 框  输入：{asks}")
    if proof.cases:
        print(f"  验收用例（{proof.case_summary}）：")
        marks = {"通过": "通过", "不符": "不符", "跑通": "只跑通", "跑不通": "跑不通"}
        for item in proof.cases:
            mark = marks.get(item.status, item.status)
            print(f"    {item.index}. 〔{mark}〕{item.case.title}")
            print(f"       输入 {'、'.join(f'{k}={v!r}' for k, v in item.inputs.items()) or '无'}"
                  f" → 输出 {item.actual or '无'}")
            if item.status != "跑通":
                print(f"       {item.detail}")
    else:
        if proof.inputs:
            print(f"  试跑输入：{'、'.join(f'{k}={v!r}' for k, v in proof.inputs.items())}")
        if proof.outputs:
            print(f"  输出：{'、'.join(str(v) for v in proof.outputs.values())}")
    _print_coverage(proof.coverage)
    if proof.expected:
        print(f"  期望输出：{proof.expected}")
    total_note = f"（合计 {len(proof.cases)} 次运行）" if len(proof.cases) > 1 else ""
    print(f"  步数 {proof.steps} · 事件 {proof.events}{total_note}")
    if saved_note:
        print(f"  {saved_note}")
    if args.out and proof.realized.functions:
        print(f"  展开后的图已写出：{args.out}（可直接 run / validate / 出码）")
    if proof.verdict == "不可实现":
        return 1
    if proof.verdict == "与预期不符":
        print("  提示：程序是通的，但结果与期望不同 —— 先看期望是否写错，再看功能描述里的条件。")
        return 1
    if proof.verdict == "部分验证通过":
        print("  提示：有通过也有没通过 —— 逐条看上面哪条不符，别只看总数。")
        return 1
    if proof.verdict == "部分可实现":
        print("  提示：占位功能跑得通但没有实现，把功能名写具体一点再试。")
        return 1
    return 0


def cmd_cases(args: argparse.Namespace) -> int:
    """校验一个用例文件并列出内容。**不跑图**：只回答"这个文件本身对不对"。

    为什么要一条独立入口：用例文件是手写/脚本生成的东西，出错时最烦的是
    "到底是文件坏了，还是图跑挂了"。分开就能一秒定位。
    返回码：0 = 文件合法 / 2 = 读不懂或打不开。
    """
    import json as _json
    from pathlib import Path

    from services import AppService
    from storage.case_store import CaseFileError

    try:
        cases = AppService().load_cases(Path(args.file))
    except CaseFileError as exc:
        print(f"用例文件读不懂（{args.file}）：{exc}")
        return 2
    except OSError as exc:
        print(f"打不开用例文件 {args.file}：{exc}")
        return 2

    if args.json:
        print(
            _json.dumps(
                [
                    {"label": item.label, "inputs": item.inputs, "expect": item.expect}
                    for item in cases
                ],
                ensure_ascii=False,
                indent=2,
            )
        )
        return 0

    with_expect = sum(1 for item in cases if item.has_expect)
    print(f"{args.file}：{len(cases)} 条用例（{with_expect} 条给了期望输出）")
    print("-" * 80)
    for index, item in enumerate(cases, start=1):
        given = "、".join(f"{k}={v!r}" for k, v in item.inputs.items()) or "系统挑值"
        want = f" → {item.expect}" if item.has_expect else " →（没给期望，只验能跑）"
        label = f"〔{item.label}〕" if item.label else ""
        print(f"{index}. {label}{given}{want}")
    print("-" * 80)
    if with_expect < len(cases):
        print(f"提示：有 {len(cases) - with_expect} 条没给期望输出，它们只算「跑通」，不算通过。")
    return 0


def cmd_suggest(args: argparse.Namespace) -> int:
    """给「一条用例都没走到的分支」补几条用例骨架（B18 续 5）。

    回答的是覆盖提示后面那句没说出口的话："这条分支没人走过 —— 那我该写什么输入？"
    新造的那几条**只补输入，不写期望**：状态是「跑通」不是「通过」，所以拿它去跑
    不会假装"验证过了"。改完期望再 ``prove --cases-file``，那才算真验过。

    返回码：0 = 每条分支都有着落 / 1 = 有分支试了也走不到 / 2 = 图或用例文件读不进来。
    """
    import json as _json
    from pathlib import Path

    from pydantic import ValidationError

    from ir.flow_ir import load_graph
    from services import AppService
    from storage.case_store import CaseFileError

    try:
        graph = load_graph(Path(args.file))
    except (ValidationError, OSError, ValueError) as exc:
        print(f"无法读取 {args.file}：{type(exc).__name__}: {exc}")
        return 2

    service = AppService()
    cases: list = []
    if args.cases_file:
        try:
            cases = list(service.load_cases(args.cases_file))
        except CaseFileError as exc:
            print(f"用例文件读不懂（{args.cases_file}）：{exc}")
            return 2
        except OSError as exc:
            print(f"打不开用例文件 {args.cases_file}：{exc}")
            return 2
        print(f"从 {args.cases_file} 读到 {len(cases)} 条用例（先拿它们算已走过的分支）")
    cases += [_parse_case(text) for text in (args.case or [])]

    found = service.suggest_cases(graph, cases or None, limit=args.limit)

    if args.save:
        if not found.suggestions:
            print("没有要补的分支，所以没写文件。")
        else:
            from engines.blueprint import Case  # 只借一个类型，不额外拉依赖

            try:
                saved = service.save_cases(
                    args.save,
                    [
                        Case(
                            inputs=item.inputs,
                            expect="",
                            label=item.label,
                            # 存下来时也要带着"这是补的"：下次 prove 才会把它算进看板的另一栏
                            origin=item.case["origin"],
                        )
                        for item in found.suggestions
                    ],
                    graph_name=graph.name,
                )
            except (CaseFileError, OSError) as exc:
                print(f"骨架没能存下来：{exc}")
                return 2
            print(f"骨架已存到：{saved}（{len(found.cases)} 条，期望都空着，改完再 prove）")

    if args.json:
        print(
            _json.dumps(
                {
                    "summary": found.summary,
                    "attempts": found.attempts,
                    "exhausted": found.exhausted,
                    "advice": found.advice,
                    "cases": found.cases,
                    "unreached": [
                        {"name": item.name, "node": item.node_id, "target": item.target}
                        for item in found.unreached
                    ],
                },
                ensure_ascii=False,
                indent=2,
            )
        )
        return 0 if not found.unreached else 1

    print(f"{graph.name}：{found.summary}")
    for item in found.suggestions:
        print(f"  · {item.label}")
        given = "、".join(f"{key}={value!r}" for key, value in item.inputs.items()) or "无输入"
        print(f"    输入 {given} → 现在跑出来：{item.actual or '无'}")
        print(f"    {item.note}")
    if found.unreached:
        print("  这几条试了也走不到：")
        for item in found.unreached:
            print(f"    ✗ {item.name}")
    if found.advice:
        print(f"  {found.advice}")
    return 0 if not found.unreached else 1


def _default_svg_path(spec: Path) -> Path:
    """``x.roadmap.json`` → ``x.svg``（不是 ``x.roadmap.svg``：插图文件名越短越好往
    论文里插，``图3_技术路线.svg`` 比 ``图3_技术路线.roadmap.svg`` 顺眼）。"""
    name = spec.name
    stem = name[: -len(".roadmap.json")] if name.endswith(".roadmap.json") else spec.stem
    return spec.with_name(stem + ".svg")


def _compose_roadmap(args: argparse.Namespace):
    """把一段文字 / 一张草稿排成 Roadmap；失败返回 None 并打印原因。"""
    from pathlib import Path as _Path

    from inputs.roadmap_writer import RoadmapWriterError, compose, compose_from_image

    try:
        if args.from_image:
            source = _Path(args.from_image)
            made = compose_from_image(source.read_bytes(), source.name)
        else:
            source = _Path(args.from_text)
            made = compose(source.read_text(encoding="utf-8"))
    except OSError as exc:
        print(f"✗ 读不了输入文件：{exc}")
        return None
    except RoadmapWriterError as exc:
        print(f"✗ {exc}")
        return None

    if made.warning:
        print(f"⚠ {made.warning}")
    print(f"✓ 已排一版：{made.roadmap.title}（{len(made.roadmap.rows)} 步 / {len(made.roadmap.columns)} 列，"
          f"来源 {'模型' if made.source == 'llm' else '骨架'}）")
    return made.roadmap


def cmd_roadmap(args: argparse.Namespace) -> int:
    """把一份 .roadmap.json 渲染成论文用的矢量技术路线图。

    为什么不放进 ``ui``：这张图是要**改内容再生**的（换病例、加一列、挪一行），
    改完敲一条命令就出新图，比在界面里点十下快，也方便写进论文的复现脚本。
    返回码：0 = 出图 / 2 = spec 不合法（位置会指到第几行第几列）。
    """
    import json as _json
    from pathlib import Path as _Path

    from diagram import load, svg_document
    from diagram.spec import SpecError
    from diagram.svg import physical
    from diagram.theme import style_for

    if args.list_styles:
        return _print_styles()

    if args.list_icons:
        return _print_icons()

    composing = bool(getattr(args, "from_text", "") or getattr(args, "from_image", ""))
    if composing:
        roadmap = _compose_roadmap(args)
        if roadmap is None:
            return 2
        source = _Path(args.from_text or args.from_image)
        args.file = str(source)
    elif not args.file:
        print("✗ 缺 spec 文件；只想看有哪些外观就加 --list-styles")
        print("  也可以让程序先排一版：--from-text 想法.txt / --from-image 草稿.png")
        return 2
    else:
        try:
            roadmap = load(args.file)
        except SpecError as exc:
            print(f"✗ spec 有问题：{exc}")
            return 2

    if args.width:
        try:
            roadmap.width = int(args.width)
        except ValueError:
            print(f"✗ --width 要整数（现在 {args.width!r}）")
            return 2
        if not 800 <= roadmap.width <= 4000:
            print(f"✗ --width={roadmap.width} 超出 800~4000")
            return 2
    if args.cm is not None:
        roadmap.print_cm = float(args.cm)

    if args.style:
        roadmap.style = args.style
    try:
        style = style_for(roadmap)
    except ValueError as exc:
        print(f"✗ --style 不合法：{exc}")
        return 2

    if args.out:
        out = _Path(args.out)
    elif composing:
        out = _Path("out") / f"{_Path(args.from_text or args.from_image).stem}.svg"
    else:
        out = _default_svg_path(_Path(args.file))
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(svg_document(roadmap, style), encoding="utf-8")

    if composing:
        # 生成出来的稿子必须落下 spec：图是要改的（换措辞、加一行），
        # 只给一张 SVG 等于把"可复现"这件事丢了。
        from diagram import dumps as _dumps

        spec_path = out.with_suffix("").with_suffix(".roadmap.json")
        spec_path.write_text(_dumps(roadmap), encoding="utf-8")
        print(f"✓ spec 已存 {spec_path}（改完直接 python main.py roadmap {spec_path}）")

    info = physical(roadmap, style=style)
    if args.json:
        print(
            _json.dumps(
                {
                    "out": str(out),
                    "from": str(args.file) if composing else "",
                    "columns": len(roadmap.columns),
                    "rows": len(roadmap.rows),
                    "panels": len(roadmap.panels),
                    "style": style.name,
                    "layout": style.layout,
                    **info,
                },
                ensure_ascii=False,
            )
        )
        return 0

    from diagram.svg import measure

    box_w, box_h = measure(roadmap, style)
    print(f"✓ 已生成 {out}")
    print(
        f"  {len(roadmap.panels)} 张表头 · {len(roadmap.columns)} 列 × {len(roadmap.rows)} 行"
        f" · 画布 {box_w:.0f}×{box_h:.0f}"
    )
    print(f"  外观 {style.name}（{_LAYOUT_CN.get(style.layout, style.layout)}）")
    if roadmap.print_cm > 0:
        print(
            f"  按 {info['width_cm']:.1f}cm 宽印刷 → {info['width_cm']:.1f}×{info['height_cm']:.1f}cm，"
            f"正文约 {info['body_pt']:.1f}pt"
        )
    else:
        hint = physical(roadmap, 17, style=style)
        print(
            f"  未写印刷宽度（插进 Word 会按 96dpi 铺成 {info['width_cm']:.0f}cm）；"
            f"若按双栏 17cm 排版，正文约 {hint['body_pt']:.1f}pt —— 加 `--cm 17` 可写进文件"
        )
    if info["body_pt"] < 6.0:
        print(
            "  ⚠ 正文不足 6pt：要么把 --cm 调大（如 24），要么减一列 / 减一行 —— "
            "版式内部是等比的，改 width 不会让字变大。"
        )
    if info["height_cm"] > 24.0:
        print(
            f"  ⚠ 整图高 {info['height_cm']:.1f}cm，A4 竖排一页放不下（可用约 24cm）："
            "要么拆成两张图，要么改成横排 / 单页大图（这样印的时候会整体缩，字也跟着小）。"
        )
    return 0


#: 版式中文名（``--list-styles`` 与出图提示里用）。
_LAYOUT_CN = {"matrix": "矩阵式", "swimlane": "泳道式", "band": "阶段带式"}


def _print_icons() -> int:
    """列出装置图标库。

    图标名是手写的（``"icon": "tube"``），没有清单就只能靠猜 —— 而画错的图标不会报错，
    会退化成一个小圆点，图上那一格看着像"漏画了"。
    """
    from diagram.glyphs import glyph_names
    from diagram.svg import _ICONS

    names = glyph_names()
    print(f"{len(names)} 个装置图标（写进 steps[i].icon 或 panels[i].icon）")
    per_line = 6
    for i in range(0, len(names), per_line):
        print("  " + "  ".join(f"{n:<12}" for n in names[i : i + per_line]).rstrip())
    legacy = sorted(_ICONS)
    print(f"\n  另有 {len(legacy)} 个通用线框：{'、'.join(legacy)}")
    print("\n  认不得的名字不报错，会画成一个小圆点（保持\u201c每块都有图标\u201d的节奏）")
    return 0


def _print_styles() -> int:
    """列出 ``LOOKS`` 里全部外观组合。

    组合是人工筛过的清单（不是自由排列），所以得能一眼看全 —— 挑一套合适的比猜一个
    名字快。``auto`` 按内容指纹在其中挑一套，写名字则固定那一套。
    """
    from diagram import LOOKS

    print(f"{len(LOOKS)} 套外观组合（spec 里写 \"style\": \"<名字>\" 可固定；写 \"auto\" 按内容挑）")
    theme = ""
    for look in LOOKS:
        if look.theme != theme:
            theme = look.theme
            print(f"\n  {theme}")
        print(
            f"    {look.name:<28} {_LAYOUT_CN.get(look.layout, look.layout)}"
            f" · 表头 {look.header} · 行首 {look.rail} · 卡片 {look.card}"
        )
    print("\n  也可以只写主题名（如 --style ocean）→ 取该主题第一套组合")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="main.py", description="Sketch2World 启动入口")
    sub = parser.add_subparsers(dest="command")
    sub.add_parser("check", help="环境自检（默认）").set_defaults(func=cmd_check)
    sub.add_parser("ui", help="启动界面").set_defaults(func=cmd_ui)
    sub.add_parser("version", help="打印依赖版本").set_defaults(func=cmd_version)
    kinds = sub.add_parser("kinds", help="列出节点类型、必填参数与 handler 状态")
    kinds.add_argument(
        "--domain", choices=("flowchart", "workflow"), help="只看某个 domain 可用的节点"
    )
    kinds.set_defaults(func=cmd_kinds)
    run = sub.add_parser("run", help="执行一个 .flow.json 并打印事件流（A4/A6 按 domain 分派）")
    run.add_argument("file", help="图文件路径（.flow.json）")
    run.add_argument(
        "-i",
        "--input",
        action="append",
        metavar="键=值",
        help="执行输入，可重复；值按 JSON 解析（如 -i n=7 -i name=小明）",
    )
    run.add_argument("--max-steps", type=int, default=None, help="覆盖最大步数（默认取配置 1000）")
    run.add_argument("--json", action="store_true", help="以 JSON 输出完整事件流（给界面联调用）")
    run.set_defaults(func=cmd_run)
    validate = sub.add_parser("validate", help="逻辑诊断：断路 / 不可达 / 出口 / 死循环 / 表达式")
    validate.add_argument("file", help="图文件路径（.flow.json）")
    validate.add_argument("--json", action="store_true", help="以 JSON 输出 Issue 列表（给界面联调用）")
    validate.set_defaults(func=cmd_validate)
    roundtrip = sub.add_parser(
        "roundtrip", help="往返一致性门禁：图 → 代码 → 图'，比控制流骨架与入参契约"
    )
    roundtrip.add_argument("file", nargs="?", help="图文件路径；省略则跑内置样例全量")
    roundtrip.add_argument("--lang", metavar="LIST", help="只跑指定语言，逗号分隔（默认五门全跑）")
    roundtrip.add_argument("--json", action="store_true", help="JSON 输出（给界面联调用）")
    roundtrip.set_defaults(func=cmd_roundtrip)
    minimize = sub.add_parser(
        "minimize", help="最小复现：把图缩到「刚好还能复现同一个失败」的最小形状"
    )
    minimize.add_argument("file", help="图文件路径（.flow.json）")
    minimize.add_argument(
        "-i", "--input", action="append", metavar="键=值", help="复现失败用的输入（诊断类问题不需要）"
    )
    minimize.add_argument("--out", metavar="PATH", help="把最小复现图写到这里（.flow.json）")
    minimize.add_argument("--json", action="store_true", help="JSON 输出（给界面联调用）")
    minimize.set_defaults(func=cmd_minimize)
    quiz = sub.add_parser("quiz", help="自动出题：读结果 / 数次数 / 补条件，答案由执行引擎算")
    quiz.add_argument("file", help="图文件路径（.flow.json）")
    quiz.add_argument("--count", type=int, default=3, help="出几道题（默认 3）")
    quiz.add_argument("--show-answers", action="store_true", help="连答案一起打印")
    quiz.set_defaults(func=cmd_quiz)
    prove = sub.add_parser(
        "prove", help="可实现性验证：把人话功能图（注册/登录…）展开成流程并跑一遍"
    )
    prove.add_argument("file", help="图文件路径（.flow.json）")
    prove.add_argument("-i", "--input", action="append", metavar="键=值", help="试跑输入；不给就自己挑")
    prove.add_argument(
        "--expect", metavar="值", default="", help="期望输出：跑出这条输出才算「已验证」"
    )
    prove.add_argument(
        "-c",
        "--case",
        action="append",
        metavar="输入|期望",
        help="一条验收用例，可重复：-c \"user=alice,pwd=abc|登录成功\"（竖线左边是输入）",
    )
    prove.add_argument(
        "--cases-file",
        metavar="PATH",
        help="从一个 .cases.json 读用例（可与 -c 叠加，文件里的排在前面）",
    )
    prove.add_argument(
        "--save-cases", metavar="PATH", help="把这次跑的用例存成 .cases.json（没跑用例则不写）"
    )
    prove.add_argument("--out", metavar="PATH", help="把展开后的图写到这里（.flow.json）")
    prove.add_argument("--json", action="store_true", help="JSON 输出（给界面联调用）")
    prove.set_defaults(func=cmd_prove)
    cases = sub.add_parser(
        "cases", help="校验一个 .cases.json 并列出里面的用例（不跑图）"
    )
    cases.add_argument("file", help="用例文件路径（.cases.json）")
    cases.add_argument("--json", action="store_true", help="JSON 输出（给界面联调用）")
    cases.set_defaults(func=cmd_cases)
    suggest = sub.add_parser(
        "suggest", help="补用例骨架：给没走到的分支各试一组能走到它的输入（不写期望）"
    )
    suggest.add_argument("file", help="图文件路径（.flow.json）")
    suggest.add_argument(
        "-c",
        "--case",
        action="append",
        metavar="输入|期望",
        help="已有的验收用例，可重复：先拿它们算已走过的分支，只给剩下的找输入",
    )
    suggest.add_argument(
        "--cases-file", metavar="PATH", help="从一个 .cases.json 读已有用例（可与 -c 叠加）"
    )
    suggest.add_argument(
        "--limit", type=int, default=60, metavar="N", help="最多试多少组输入（默认 60）"
    )
    suggest.add_argument("--save", metavar="PATH", help="把补出来的骨架写成 .cases.json")
    suggest.add_argument("--json", action="store_true", help="JSON 输出（给界面联调用）")
    suggest.set_defaults(func=cmd_suggest)
    demo = sub.add_parser("demo", help="演示案例彩排：三个案例跑完诊断/执行/代码/测试四关（不联网）")
    demo.add_argument("--case", metavar="ID", default="all", help="只跑指定案例（默认 all）")
    demo.add_argument("--list", action="store_true", help="只列案例清单")
    demo.add_argument("--check", action="store_true", help="精简输出；任一案例失败时返回码 1（彩排门禁）")
    demo.set_defaults(func=cmd_demo)
    roadmap = sub.add_parser(
        "roadmap", help="把一份 .roadmap.json 渲染成论文用矢量技术路线图（SVG，可直接嵌 Word / LaTeX）"
    )
    roadmap.add_argument("file", nargs="?", help="spec 文件路径（.roadmap.json）")
    roadmap.add_argument("-o", "--out", metavar="PATH", help="SVG 输出路径（默认与 spec 同名）")
    roadmap.add_argument("--width", type=int, metavar="N", help="覆盖画布宽度（800~4000，默认取 spec）")
    roadmap.add_argument(
        "--cm", type=float, metavar="CM", help="覆盖印刷宽度（0 = 不写物理尺寸，只留等比画布）"
    )
    roadmap.add_argument(
        "--style",
        metavar="NAME",
        help="覆盖外观：主题名（ocean）、全名（ocean-band-block-bar）或 auto（按内容指纹）",
    )
    roadmap.add_argument(
        "--from-text",
        metavar="PATH",
        default="",
        help="还没写 spec？给一个 .txt/.md，程序先排一版（配了 key 走模型，没配走骨架）",
    )
    roadmap.add_argument(
        "--from-image",
        metavar="PATH",
        default="",
        help="给一张草稿照片，走视觉模型排一版（需要 VLM 配置）",
    )
    roadmap.add_argument("--list-styles", action="store_true", help="列出全部外观组合后退出")
    roadmap.add_argument("--list-icons", action="store_true", help="列出装置图标库后退出")
    roadmap.add_argument("--json", action="store_true", help="JSON 输出（给界面 / 脚本联调用）")
    roadmap.set_defaults(func=cmd_roadmap)
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if not getattr(args, "func", None):
        args = parser.parse_args(["check"])
    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main())
