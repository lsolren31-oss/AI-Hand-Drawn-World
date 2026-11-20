"""项目启动入口（A1）。

用法::

    python main.py            # 环境自检（默认）
    python main.py check      # 同上，显式
    python main.py ui         # 启动 Streamlit 界面（需 C 的 interface/app.py 就绪）
    python main.py kinds      # 列出节点类型、必填参数与 handler 注册状态
    python main.py run x.flow.json -i n=7   # 执行图（flowchart/workflow 自动分派）并打印事件流
    python main.py validate x.flow.json     # 逻辑诊断（A8）：只看得出 Exxx 问题，不执行
    python main.py version    # 打印关键依赖版本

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
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if not getattr(args, "func", None):
        args = parser.parse_args(["check"])
    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main())
