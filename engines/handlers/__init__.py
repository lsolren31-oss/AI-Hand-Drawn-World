"""内置节点 handler（骨架，A4 逐个填充实现）。

## 用法

```python
from engines.handlers import load_default_handlers
from ir.registry import DEFAULT_REGISTRY

load_default_handlers()          # 幂等，重复调用不会重复注册
DEFAULT_REGISTRY.assert_all_registered(graph)   # 执行前确认图里用到的节点都有 handler
```

## 为什么用显式登记而不是"import 即注册"

协作规范要求"后端模块不允许在 import 时执行副作用"。装饰器自动注册本质是 import 时写全局状态，
会让"谁往全局注册表里塞了东西"变得不可追踪。这里改成显式函数 + 每模块一张 `HANDLERS` 表：
加载时机一目了然，测试也能给自定义 registry 单独装载。

## 当前状态

| 状态 | 节点 |
|---|---|
| 已实现（A4） | `START`、`END`、`INPUT`、`OUTPUT`、`PROCESS`、`CONDITION`、`WHILE`、`FOR` |
| 待 A6 实现 | `SUBFLOW`、`PARALLEL`、`JOIN`、`TOOL_CALL`、`HUMAN`、`WAIT`、`TRY`（函数体为 `NotImplementedError` 并写明预期行为） |

`get_handler()` 对全部 15 种都能取到函数（A3 验收要求），调用未实现的工作流节点会明确报错，
不会静默返回 None 让错误跑到下游。
"""

from __future__ import annotations

from engines.handlers.control import HANDLERS as _CONTROL_HANDLERS
from engines.handlers.workflow import HANDLERS as _WORKFLOW_HANDLERS
from ir.registry import DEFAULT_REGISTRY, NodeRegistry

#: 全部内置 handler（保持枚举顺序，便于排查）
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
