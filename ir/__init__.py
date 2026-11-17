"""统一 IR 包：全项目地基（节点 + 边 + 变量）。

对外只从 ``ir.flow_ir`` 取类型，不要在别处重复定义数据结构。
"""

from ir.flow_ir import (
    Domain,
    Edge,
    EdgeType,
    FlowGraph,
    Node,
    NodeKind,
    Provenance,
    RetryPolicy,
)

__all__ = [
    "Domain",
    "Edge",
    "EdgeType",
    "FlowGraph",
    "Node",
    "NodeKind",
    "Provenance",
    "RetryPolicy",
]
