"""节点注册表（A3）—— 按 `NodeKind` 查 handler + 单一来源的节点元数据。

## 它解决什么问题

解释器（A4）与调度器（A6）走到一个节点时，必须知道"这类节点该做什么"。
没有注册表就得写 15 个 `if/elif`，每加一种节点都要改核心循环；有注册表则只改登记处。

## 职责边界（别越界）

| 层 | 负责 | 归属 |
|---|---|---|
| handler | **单节点语义**：赋值、求值、调工具。签名 `(node, ctx) -> Any` | `engines/handlers/*`（A4 填充） |
| 解释器 | 下一步去哪、分支选边、`max_steps`、事件流 | `engines/execution_engine.py` |
| 调度器 | 并行批次、拓扑序、汇合、重试 | `engines/workflow_scheduler.py` |
| **本模块** | kind → handler 映射、节点元数据、未注册清晰报错 | 这里 |

注册表 **不管**变量作用域、不做表达式求值、不产生事件。`ctx` 由 A4 构造。

## 分层约束

本模块属于 `ir` 层，**只依赖 `ir.flow_ir` 与 `ir.validation`**，绝不 import `engines`。
因此内置 handler 必须在 `engines/handlers/` 里自行注册，`ir` 不会主动加载它们。
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass
from typing import Any, Protocol, runtime_checkable

from ir.flow_ir import Domain, FlowGraph, Node, NodeKind
from ir.validation import FLOWCHART_ONLY_KINDS, WORKFLOW_ONLY_KINDS, required_params_of

# ==================== 契约类型 ====================

@runtime_checkable
class ExecutionContext(Protocol):
    """handler 能用的最小执行上下文。

    A4 的 `ProgramInterpreter` 会提供一个满足本协议的实现（不必继承）。
    刻意只声明 handler 真正需要的成员，避免把解释器内部结构泄漏给 handler。
    """

    #: 当前变量环境（handler 可直接读写）
    variables: dict[str, Any]

    #: 本次执行的外部输入（INPUT 节点从此取默认值）
    inputs: dict[str, Any]

    def assign(self, statement: str) -> None:
        """执行一条赋值语句，如 ``"total = total + i"``。"""
        ...

    def evaluate(self, expression: str) -> Any:
        """求值一个表达式，如 ``"i <= n"``。"""
        ...


#: handler 签名：``(node, ctx) -> 节点产出``。条件类返回 bool。
Handler = Callable[[Node, ExecutionContext], Any]


# ==================== 异常 ====================

class RegistryError(Exception):
    """注册表相关错误的基类。"""


class UnregisteredNodeKind(RegistryError, LookupError):
    """请求的节点类型没有注册 handler（A3 验收要求：报错必须清晰）。"""

    def __init__(self, kind: NodeKind, registered: Iterable[NodeKind]) -> None:
        self.kind = kind
        self.registered = sorted(k.value for k in registered)
        missing = sorted(k.value for k in NodeKind if k not in set(registered))
        super().__init__(
            f"节点类型 {kind.value} 没有注册 handler。\n"
            f"  已注册：{', '.join(self.registered) or '<无>'}\n"
            f"  未注册：{', '.join(missing) or '<无>'}\n"
            "  提示：在 engines/handlers/ 里写一个函数并 @register(NodeKind."
            f"{kind.value})，或调用 load_default_handlers() 加载内置实现。"
        )


class DuplicateHandler(RegistryError, ValueError):
    """同一 kind 被注册两次（通常是两人各写一份，必须显式 override）。"""

    def __init__(self, kind: NodeKind, existing: Handler, incoming: Handler) -> None:
        super().__init__(
            f"节点类型 {kind.value} 已注册过 handler："
            f"{_describe_handler(existing)}；本次想注册 {_describe_handler(incoming)}。"
            "如确需覆盖，请显式传 override=True。"
        )


# ==================== 节点元数据（单一来源） ====================

@dataclass(frozen=True)
class NodeMeta:
    """一个节点类型的静态描述。

    用途：C 的节点面板 / 工作流表单自动生成、`python main.py kinds` 表格、
    文档与 PPT 里的节点说明。**必填参数不在这里维护**，统一取 `ir.validation.REQUIRED_PARAMS`。
    """

    kind: NodeKind
    name_zh: str
    category: str          # 端 / io / 计算 / 分支 / 工作流
    description: str
    domains: frozenset[Domain]

    @property
    def required_params(self) -> tuple[tuple[str, ...], ...]:
        """必填参数组（组内任一即可，组间必须都满足）。"""
        return required_params_of(self.kind)

    @property
    def params_hint(self) -> str:
        """人类可读的参数提示，如 ``var + iter|range``。"""
        if not self.required_params:
            return "-"
        return " + ".join("|".join(group) for group in self.required_params)

    def supports(self, domain: Domain) -> bool:
        """该节点类型是否可用于指定 domain。"""
        return domain in self.domains


_BOTH = frozenset({Domain.FLOWCHART, Domain.WORKFLOW})
_FLOWCHART = frozenset({Domain.FLOWCHART})
_WORKFLOW = frozenset({Domain.WORKFLOW})

#: 全部 15 种节点的元数据。新增 NodeKind 时这里缺项会被测试直接拦下。
NODE_META: dict[NodeKind, NodeMeta] = {
    NodeKind.START: NodeMeta(
        NodeKind.START, "开始", "端", "流程入口，每个图有且只有一个", _BOTH
    ),
    NodeKind.END: NodeMeta(
        NodeKind.END, "结束", "端", "流程出口，执行到此终止", _BOTH
    ),
    NodeKind.INPUT: NodeMeta(
        NodeKind.INPUT, "输入", "io", "读取一个输入变量，写入变量环境", _BOTH
    ),
    NodeKind.OUTPUT: NodeMeta(
        NodeKind.OUTPUT, "输出", "io", "求值并输出，进入 ExecutionResult.outputs", _BOTH
    ),
    NodeKind.PROCESS: NodeMeta(
        NodeKind.PROCESS, "处理", "计算", "执行赋值或普通处理语句", _BOTH
    ),
    NodeKind.CONDITION: NodeMeta(
        NodeKind.CONDITION, "条件判断", "分支", "求布尔表达式，按 True/False 选边", _BOTH
    ),
    NodeKind.FOR: NodeMeta(
        NodeKind.FOR, "计数循环", "分支", "按 iter 逐次迭代循环体", _FLOWCHART
    ),
    NodeKind.WHILE: NodeMeta(
        NodeKind.WHILE, "条件循环", "分支", "条件为真时反复执行循环体", _FLOWCHART
    ),
    NodeKind.SUBFLOW: NodeMeta(
        NodeKind.SUBFLOW, "子流程", "工作流", "调用另一个流程 / 项目", _WORKFLOW
    ),
    NodeKind.PARALLEL: NodeMeta(
        NodeKind.PARALLEL, "并行分支", "工作流", "同时分发多条分支", _WORKFLOW
    ),
    NodeKind.JOIN: NodeMeta(
        NodeKind.JOIN, "汇合", "工作流", "等待全部前驱完成后继续", _WORKFLOW
    ),
    NodeKind.TOOL_CALL: NodeMeta(
        NodeKind.TOOL_CALL, "工具调用", "工作流", "调用 http / delay / subflow 等适配器", _WORKFLOW
    ),
    NodeKind.HUMAN: NodeMeta(
        NodeKind.HUMAN, "人工审批", "工作流", "挂起等待人工确认后继续", _WORKFLOW
    ),
    NodeKind.WAIT: NodeMeta(
        NodeKind.WAIT, "等待", "工作流", "定时 / 延时后继续", _WORKFLOW
    ),
    NodeKind.TRY: NodeMeta(
        NodeKind.TRY, "异常捕获", "工作流", "捕获失败并走 error 边补偿", _WORKFLOW
    ),
}

# 元数据与 validation 的 domain 规则必须一致，否则两处漂移（测试会校验）
assert all(
    (meta.domains == _FLOWCHART) == (kind in FLOWCHART_ONLY_KINDS)
    and (meta.domains == _WORKFLOW) == (kind in WORKFLOW_ONLY_KINDS)
    for kind, meta in NODE_META.items()
), "节点元数据的 domain 与 ir.validation 的规则不一致"


# ==================== 注册表 ====================

class NodeRegistry:
    """kind → handler 的查表容器。线程内单例式使用（不保证线程安全）。"""

    def __init__(self) -> None:
        self._handlers: dict[NodeKind, Handler] = {}

    # ---------- 注册 ----------
    def add(
        self, kind: NodeKind, handler: Handler, *, override: bool = False
    ) -> Handler:
        """直接登记一个 handler。重复登记默认报错，避免悄悄覆盖别人的实现。"""
        existing = self._handlers.get(kind)
        if existing is not None and not override:
            raise DuplicateHandler(kind, existing, handler)
        self._handlers[kind] = handler
        return handler

    def register(
        self, kind: NodeKind, handler: Handler | None = None, *, override: bool = False
    ):
        """可作装饰器，也可直接调用。

        ``@register(NodeKind.PROCESS)`` 或 ``register(NodeKind.PROCESS, fn)``。
        """
        if handler is not None:
            return self.add(kind, handler, override=override)

        def decorator(fn: Handler) -> Handler:
            return self.add(kind, fn, override=override)

        return decorator

    def unregister(self, kind: NodeKind) -> None:
        """移除登记（主要给测试用，生产代码不该这么干）。"""
        self._handlers.pop(kind, None)

    def clear(self) -> None:
        """清空全部登记（测试隔离用）。"""
        self._handlers.clear()

    # ---------- 查询 ----------
    def has(self, kind: NodeKind) -> bool:
        return kind in self._handlers

    def get(self, kind: NodeKind) -> Handler:
        """取 handler；未注册时抛 ``UnregisteredNodeKind``（含可用清单与修复提示）。"""
        try:
            return self._handlers[kind]
        except KeyError:
            raise UnregisteredNodeKind(kind, self._handlers) from None

    def __contains__(self, kind: object) -> bool:
        return isinstance(kind, NodeKind) and kind in self._handlers

    def __len__(self) -> int:
        return len(self._handlers)

    def __iter__(self) -> Iterator[NodeKind]:
        return iter(self._handlers)

    def registered_kinds(self) -> list[NodeKind]:
        """已注册的 kind，按枚举顺序排列（便于稳定输出）。"""
        return [k for k in NodeKind if k in self._handlers]

    def missing_kinds(self) -> list[NodeKind]:
        """尚未注册的 kind，按枚举顺序排列。"""
        return [k for k in NodeKind if k not in self._handlers]

    # ---------- 图级校验 ----------
    def assert_all_registered(self, graph: FlowGraph) -> None:
        """执行前调用：确认图里用到的每种节点都有 handler。

        比"跑到一半才 KeyError"友好得多，能一次报出所有缺口与涉及的节点 id。
        """
        missing: dict[NodeKind, list[str]] = {}
        for node in graph.nodes:
            if not self.has(node.kind):
                missing.setdefault(node.kind, []).append(node.id)
        if missing:
            detail = "；".join(
                f"{kind.value}（节点：{', '.join(ids)}）" for kind, ids in missing.items()
            )
            raise RegistryError(
                f"图 {graph.name!r} 中有 {len(missing)} 类节点没有 handler：{detail}。\n"
                "  提示：先调用 engines.handlers.load_default_handlers()，"
                "或为这些类型补充 @register(...) 实现。"
            )

    # ---------- 元数据 / 展示 ----------
    def describe(self, domain: Domain | None = None) -> list[dict[str, Any]]:
        """生成表格行（供 CLI 与 C 的节点面板使用）。"""
        rows: list[dict[str, Any]] = []
        for kind in NodeKind:
            meta = NODE_META[kind]
            if domain is not None and not meta.supports(domain):
                continue
            handler = self._handlers.get(kind)
            rows.append(
                {
                    "kind": kind.value,
                    "name_zh": meta.name_zh,
                    "category": meta.category,
                    "domains": "/".join(sorted(d.value for d in meta.domains)),
                    "params": meta.params_hint,
                    "description": meta.description,
                    "handler": _describe_handler(handler) if handler else "<未注册>",
                    "registered": handler is not None,
                }
            )
        return rows

    def meta(self, kind: NodeKind) -> NodeMeta:
        """取节点元数据（所有 NodeKind 必然有元数据）。"""
        return NODE_META[kind]


def _describe_handler(handler: Handler) -> str:
    """``模块.函数名`` 形式的简短描述，用于报错与表格。"""
    module = getattr(handler, "__module__", None) or "?"
    name = getattr(handler, "__qualname__", None) or getattr(handler, "__name__", repr(handler))
    return f"{module}.{name}"


# ==================== 默认实例与便捷函数 ====================

#: 全局默认注册表。内置 handler 由 ``engines.handlers.load_default_handlers()`` 写入。
DEFAULT_REGISTRY = NodeRegistry()


def register(
    kind: NodeKind, handler: Handler | None = None, *, override: bool = False
):
    """向默认注册表登记（装饰器 / 直接调用两用）。"""
    return DEFAULT_REGISTRY.register(kind, handler, override=override)


def get_handler(kind: NodeKind) -> Handler:
    """从默认注册表取 handler。"""
    return DEFAULT_REGISTRY.get(kind)


def has_handler(kind: NodeKind) -> bool:
    """默认注册表是否已登记该 kind。"""
    return DEFAULT_REGISTRY.has(kind)


def assert_all_registered(graph: FlowGraph) -> None:
    """默认注册表的图级校验（执行入口前调用）。"""
    DEFAULT_REGISTRY.assert_all_registered(graph)


def describe_kinds(domain: Domain | None = None) -> list[dict[str, Any]]:
    """默认注册表的表格行。"""
    return DEFAULT_REGISTRY.describe(domain)


def kinds_for(domain: Domain) -> list[NodeKind]:
    """某 domain 可用的节点类型（C 的节点面板直接可用）。"""
    return [k for k, meta in NODE_META.items() if meta.supports(domain)]


__all__ = [
    "DEFAULT_REGISTRY",
    "DuplicateHandler",
    "ExecutionContext",
    "Handler",
    "NODE_META",
    "NodeMeta",
    "NodeRegistry",
    "RegistryError",
    "UnregisteredNodeKind",
    "assert_all_registered",
    "describe_kinds",
    "get_handler",
    "has_handler",
    "kinds_for",
    "register",
]
