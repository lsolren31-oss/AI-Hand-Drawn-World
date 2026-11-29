"""内置工具适配器（A7）：echo / delay / http / subflow。

四个都在这里，是因为它们共享同一套约束（错误类型、参数读取、上限）。
新增适配器请另开文件，并在 `install()` 里注册，不要把这里变成杂物间。
"""

from __future__ import annotations

import time
from typing import Any
from urllib.parse import urlparse

from config import get_settings
from engines.tool_adapters import AdapterError, has_adapter, register_adapter
from ir.flow_ir import Node
from ir.registry import ExecutionContext

#: 单次延时的上限（秒）。界面上"卡住 60 秒"比"少等一会儿"糟糕得多。
MAX_DELAY_SECONDS = 10.0


# ==================== echo ====================


def echo_adapter(node: Node, ctx: ExecutionContext) -> Any:
    """原样返回 ``params["value"]``（或整个 params）。

    演示与单测用它替代真实外部调用：零 IO、结果可预期、不依赖网络。
    """
    if "value" in node.params:
        return node.params["value"]
    if "args" in node.params:
        return node.params["args"]
    return {key: value for key, value in node.params.items() if key != "tool"}


# ==================== delay ====================


def delay_adapter(node: Node, ctx: ExecutionContext) -> float:
    """延时若干秒后返回实际等待时长。

    ``seconds`` 与 ``ms`` 二选一；超过 `MAX_DELAY_SECONDS` 会被截断并体现在返回值里，
    这样界面上看到的"实际等待"和代码里写的"期望等待"不会骗人。
    """
    seconds = _read_seconds(node)
    actual = min(max(seconds, 0.0), MAX_DELAY_SECONDS)
    if actual > 0:
        time.sleep(actual)
    return actual


def _read_seconds(node: Node) -> float:
    """从 ``seconds`` / ``ms`` 读出秒数（字符串数字也接受）。"""
    if "seconds" in node.params:
        raw, scale = node.params["seconds"], 1.0
    elif "ms" in node.params:
        raw, scale = node.params["ms"], 0.001
    else:
        raise AdapterError(f"节点 {node.id}(WAIT/delay) 缺少参数 seconds|ms")

    try:
        value = float(raw)
    except (TypeError, ValueError):
        raise AdapterError(
            f"节点 {node.id}(WAIT/delay) 的 seconds|ms 必须是数字，当前为 {raw!r}"
        ) from None
    return value * scale


# ==================== http ====================


def http_adapter(node: Node, ctx: ExecutionContext) -> dict[str, Any]:
    """发起一次 HTTP 请求，返回 ``{"status": int, "data": ...}``。

    三道闸门（缺一不可）：
    1. 只允许 http/https，``file://`` 之类直接拒；
    2. ``settings.http_allowed_hosts`` 非空时按域名后缀白名单校验（dev 可留空放行）；
    3. 超时取 ``params["timeout"]`` 或 ``settings.http_timeout``，不允许无限等。
    """
    url = node.params.get("url") or node.params.get("endpoint")
    if not isinstance(url, str) or not url.strip():
        raise AdapterError(f"节点 {node.id}(TOOL_CALL) 缺少 url")
    url = url.strip()

    parsed = urlparse(url)
    if parsed.scheme not in {"http", "https"}:
        raise AdapterError(f"只允许 http/https 请求，当前 scheme={parsed.scheme!r}")

    settings = get_settings()
    _assert_host_allowed(parsed.hostname or "", settings.http_allowed_hosts, node.id)

    method = str(node.params.get("method", "GET")).upper()
    headers = node.params.get("headers") or None
    payload = node.params.get("json", node.params.get("body"))
    timeout = node.params.get("timeout") or settings.http_timeout

    try:
        import requests  # 延迟 import：只有真的调 http 才需要
    except ImportError:  # pragma: no cover - requirements 已固定
        raise AdapterError("未安装 requests，无法执行 http 适配器") from None

    try:
        response = requests.request(
            method,
            url,
            headers=headers,
            json=payload if isinstance(payload, dict | list) else None,
            data=None if isinstance(payload, dict | list) or payload is None else str(payload),
            timeout=timeout,
        )
    except Exception as exc:  # noqa: BLE001 - requests 的异常层次随版本变化，统一包一层
        raise AdapterError(
            f"节点 {node.id}(TOOL_CALL) 请求 {url} 失败：{type(exc).__name__}: {exc}"
        ) from exc

    if response.status_code >= 400:
        raise AdapterError(
            f"节点 {node.id}(TOOL_CALL) 请求 {url} 返回 HTTP {response.status_code}"
            f"（{response.reason}），响应片段：{response.text[:200]!r}"
        )

    try:
        data: Any = response.json()
    except ValueError:
        data = response.text
    return {"status": response.status_code, "data": data}


def _assert_host_allowed(host: str, allowed: list[str], node_id: str) -> None:
    """白名单校验：空列表 = 开发态放行；否则按域名后缀匹配。"""
    if not allowed:
        return
    normalized = host.lower()
    for entry in allowed:
        suffix = entry.lower().lstrip(".")
        if normalized == suffix or normalized.endswith(f".{suffix}"):
            return
    raise AdapterError(
        f"节点 {node_id}(TOOL_CALL) 的目标域名 {host!r} 不在白名单内："
        f"{'、'.join(allowed)}（改 .env 的 HTTP_ALLOWED_HOSTS 可放行）"
    )


# ==================== subflow ====================


def subflow_adapter(node: Node, ctx: ExecutionContext) -> Any:
    """把 ``SUBFLOW`` 节点的语义复用到 ``TOOL_CALL{"tool": "subflow"}`` 上。"""
    from engines.subflow import run_subflow  # 延迟 import：避免 dispatch ↔ adapter 循环

    return run_subflow(node, ctx)


# ==================== 注册 ====================

_ADAPTERS = {
    "echo": echo_adapter,
    "delay": delay_adapter,
    "http": http_adapter,
    "subflow": subflow_adapter,
}


def install() -> None:
    """把内置适配器登记到注册表（幂等，已存在则跳过）。

    界面节点库里的 AI / 迭代类节点（LLM、Agent、知识检索、问题分类器、文档与参数
    提取、迭代、循环）在 `engines/tool_adapters/studio.py`，一并在这里装上 ——
    调用方只需要记住 "load_builtin_adapters() 一次就全有了"。
    """
    for name, adapter in _ADAPTERS.items():
        if not has_adapter(name):
            register_adapter(name, adapter)

    from engines.tool_adapters import studio  # noqa: PLC0415 - 延迟导入：studio 要用上面的注册表

    studio.install()


__all__ = [
    "MAX_DELAY_SECONDS",
    "delay_adapter",
    "echo_adapter",
    "http_adapter",
    "install",
    "subflow_adapter",
]
