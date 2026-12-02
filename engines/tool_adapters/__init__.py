
from __future__ import annotations

from collections.abc import Callable
from typing import Any

from engines.errors import EngineError
from ir.flow_ir import Node
from ir.registry import ExecutionContext

Adapter = Callable[[Node, ExecutionContext], Any]


class AdapterError(EngineError):
    """适配器执行失败（网络错误、状态码非 2xx、参数缺失等）。"""


class UnknownAdapter(AdapterError, LookupError):
    """``params["tool"]`` 指向了未注册的适配器。"""

    def __init__(self, name: str, registered: list[str]) -> None:
        self.name = name
        self.registered = sorted(registered)
        super().__init__(
            f"未知的工具适配器 {name!r}。已注册：{'、'.join(self.registered) or '<无>'}。"
            "提示：内置适配器需先调用 engines.tool_adapters.load_builtin_adapters()，"
            "或在 engines/tool_adapters/ 里 register_adapter(name, fn) 注册新适配器。"
        )


_REGISTRY: dict[str, Adapter] = {}


def register_adapter(name: str, adapter: Adapter, *, override: bool = False) -> Adapter:
    """注册适配器（重复注册默认报错，避免悄悄覆盖别人的实现）。"""
    key = (name or "").strip().lower()
    if not key:
        raise ValueError("适配器名字不能为空")
    if key in _REGISTRY and not override:
        raise ValueError(f"适配器 {key!r} 已注册；如确需覆盖请传 override=True")
    _REGISTRY[key] = adapter
    return adapter


def unregister_adapter(name: str) -> None:
    """移除注册（测试隔离用）。"""
    _REGISTRY.pop((name or "").strip().lower(), None)


def get_adapter(name: str) -> Adapter:
    """取适配器；未注册时抛 `UnknownAdapter`（带可用清单）。"""
    key = (name or "").strip().lower()
    try:
        return _REGISTRY[key]
    except KeyError:
        raise UnknownAdapter(key, list(_REGISTRY)) from None


def has_adapter(name: str) -> bool:
    return (name or "").strip().lower() in _REGISTRY


def registered_adapters() -> list[str]:
    """已注册的适配器名（给文档 / CLI 用）。"""
    return sorted(_REGISTRY)


def load_builtin_adapters() -> None:
    """装载内置适配器。**幂等**，且刻意不在 import 时执行（无副作用原则）。

    延迟 import `builtin` 模块，避免 requests 之类依赖在只用 flowchart 时被拉起。
    """
    from engines.tool_adapters import builtin

    builtin.install()


__all__ = [
    "Adapter",
    "AdapterError",
    "UnknownAdapter",
    "get_adapter",
    "has_adapter",
    "load_builtin_adapters",
    "register_adapter",
    "registered_adapters",
    "unregister_adapter",
]
