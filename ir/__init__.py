
# ruff: noqa: F401  —— 本文件是重导出层，符号供外部使用
from __future__ import annotations

from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:  # 仅供类型检查器与 IDE
    from ir.flow_ir import (
        SCHEMA_VERSION,
        Domain,
        Edge,
        EdgeType,
        FlowGraph,
        Node,
        NodeKind,
        Provenance,
        RetryPolicy,
        diagnose_payload,
        export_json_schema,
        load_graph,
        parse_graph,
        parse_graph_soft,
        save_graph,
    )
    from ir.registry import (
        DEFAULT_REGISTRY,
        ExecutionContext,
        Handler,
        NodeMeta,
        NodeRegistry,
        RegistryError,
        UnregisteredNodeKind,
        describe_kinds,
        get_handler,
        has_handler,
        kinds_for,
        register,
    )
    from ir.validation import REQUIRED_PARAMS, check_structure, required_param_table

_EXPORTS = {
    "SCHEMA_VERSION": "ir.flow_ir",
    "Domain": "ir.flow_ir",
    "Edge": "ir.flow_ir",
    "EdgeType": "ir.flow_ir",
    "FlowGraph": "ir.flow_ir",
    "Node": "ir.flow_ir",
    "NodeKind": "ir.flow_ir",
    "Provenance": "ir.flow_ir",
    "RetryPolicy": "ir.flow_ir",
    "diagnose_payload": "ir.flow_ir",
    "export_json_schema": "ir.flow_ir",
    "load_graph": "ir.flow_ir",
    "parse_graph": "ir.flow_ir",
    "parse_graph_soft": "ir.flow_ir",
    "save_graph": "ir.flow_ir",
    "DEFAULT_REGISTRY": "ir.registry",
    "ExecutionContext": "ir.registry",
    "Handler": "ir.registry",
    "NODE_META": "ir.registry",
    "NodeMeta": "ir.registry",
    "NodeRegistry": "ir.registry",
    "RegistryError": "ir.registry",
    "UnregisteredNodeKind": "ir.registry",
    "describe_kinds": "ir.registry",
    "get_handler": "ir.registry",
    "has_handler": "ir.registry",
    "kinds_for": "ir.registry",
    "register": "ir.registry",
    "REQUIRED_PARAMS": "ir.validation",
    "check_structure": "ir.validation",
    "required_param_table": "ir.validation",
}

__all__ = list(_EXPORTS)


def __getattr__(name: str) -> Any:
    """按需导入子模块中的符号。"""
    module_name = _EXPORTS.get(name)
    if module_name is None:
        raise AttributeError(f"module 'ir' has no attribute {name!r}")
    from importlib import import_module

    value = getattr(import_module(module_name), name)
    globals()[name] = value  # 缓存，后续访问不再走 __getattr__
    return value


def __dir__() -> list[str]:
    return sorted(__all__)
