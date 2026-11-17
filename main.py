"""项目启动入口（A1）。

用法::

    python main.py            # 环境自检（默认）
    python main.py check      # 同上，显式
    python main.py ui         # 启动 Streamlit 界面（需 C 的 interface/app.py 就绪）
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
    print(f"  llm_ready     {settings.llm_ready}（无 key 时文字通道不可用，其余功能正常）")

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


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="main.py", description="Sketch2World 启动入口")
    sub = parser.add_subparsers(dest="command")
    sub.add_parser("check", help="环境自检（默认）").set_defaults(func=cmd_check)
    sub.add_parser("ui", help="启动界面").set_defaults(func=cmd_ui)
    sub.add_parser("version", help="打印依赖版本").set_defaults(func=cmd_version)
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if not getattr(args, "func", None):
        args = parser.parse_args(["check"])
    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main())
