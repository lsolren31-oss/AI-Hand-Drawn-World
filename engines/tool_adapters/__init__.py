"""工具适配器注册表（A7）—— 工作流节点调用外部动作的唯一出口。

## 为什么要多一层

`TOOL_CALL` 节点只写 ``params: {"tool": "http", "url": ...}``，**不直接 import requests**。
所有外部动作都过这层注册表，好处有三个：

1. **可控**：http 只能走 `engines/tool_adapters/builtin.py` 里的实现，
   受 ``settings.http_allowed_hosts`` 白名单与超时约束；
2. **可替**：测试与演示用 `echo` 适配器，不碰网络；
3. **可扩**：以后加 webhook / 数据库 / 消息队列，只在这里注册一个函数。

## 适配器签名（冻结）

```python
def adapter(node: Node, ctx: ExecutionContext) -> Any
```

- 入参是原始节点与执行上下文，返回值即节点产出（会进 `StepEvent.result`）；
- **失败一律抛 `AdapterError`**，不要抛 requests 的原始异常——
  调度器要靠异常类型决定"重试 / 走 TRY 补偿 / 中止"；
- 适配器**不要自己 sleep 很久**，也不要做重试（重试由调度器的 ``node.retry`` 统一负责）。

## 内置适配器

| 名字 | 用途 | 主要参数 |
|---|---|---|
| `echo` | 原样返回参数，测试 / 演示用，零 IO | `value` 或 `args` |
| `delay` | 延时（有上限，避免界面像卡死） | `seconds` / `ms` |
| `http` | HTTP 请求（受白名单 + 超时约束） | `url` / `method` / `headers` / `json` |
| `subflow` | 调用另一张图，等价于 `SUBFLOW` 节点 | `ref` / `flow_id` |
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from engines.errors import EngineError
from ir.flow_ir import Node
from ir.registry import ExecutionContext

#: 适配器签名：``(node, ctx) -> 产出``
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
