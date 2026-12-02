
from __future__ import annotations

from engines.handlers.control import HANDLERS as _CONTROL_HANDLERS
from engines.handlers.workflow import HANDLERS as _WORKFLOW_HANDLERS
from ir.registry import DEFAULT_REGISTRY, NodeRegistry

BUILTIN_HANDLERS: dict = {**_CONTROL_HANDLERS, **_WORKFLOW_HANDLERS}


def load_default_handlers(
    registry: NodeRegistry | None = None, *, override: bool = False
) -> NodeRegistry:
    """把内置 handler 登记到注册表（默认全局 `DEFAULT_REGISTRY`）。

    幂等：已登记同一函数的 kind 会被跳过；只有显式 `override=True` 才覆盖
    （用于测试里替换某个 handler）。
    """
    target = registry if registry is not None else DEFAULT_REGISTRY
    for kind, handler in BUILTIN_HANDLERS.items():
        if target.has(kind) and not override:
            continue
        target.register(kind, handler, override=override)
    return target


__all__ = ["BUILTIN_HANDLERS", "load_default_handlers"]
