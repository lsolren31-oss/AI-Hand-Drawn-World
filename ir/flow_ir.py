"""统一 IR schema —— 全项目唯一的图数据结构定义。

状态：**v1.0 冻结（D1）**。之后只允许新增字段，不允许改名 / 改语义。
序列化：对外 JSON 一律 ``graph.model_dump(by_alias=True, mode="json")``，
        以保证 ``Edge.from`` 字段名正确；存档文件后缀 ``.flow.json``。
"""

from __future__ import annotations

from enum import Enum
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator


class Domain(str, Enum):
    FLOWCHART = "flowchart"   # 流程图：算法逻辑
    WORKFLOW = "workflow"     # 工作流：任务编排


class NodeKind(str, Enum):
    # ---- 控制流通用层（两个 domain 都能用）----
    START = "START"
    END = "END"
    PROCESS = "PROCESS"        # 赋值 / 普通处理
    INPUT = "INPUT"            # 输入
    OUTPUT = "OUTPUT"          # 输出
    CONDITION = "CONDITION"    # 条件判断
    FOR = "FOR"                # for 循环
    WHILE = "WHILE"            # while 循环
    # ---- 工作流专属层 ----
    SUBFLOW = "SUBFLOW"        # 子流程
    PARALLEL = "PARALLEL"      # 并行分支起点
    JOIN = "JOIN"              # 汇合点
    TOOL_CALL = "TOOL_CALL"    # 工具 / API 调用
    HUMAN = "HUMAN"            # 人工审批（挂起等待）
    WAIT = "WAIT"              # 定时 / 延时
    TRY = "TRY"                # 异常捕获


class EdgeType(str, Enum):
    DATA = "data"              # 普通数据流
    CONDITIONAL = "conditional"  # 条件分支（label = True/False）
    PARALLEL = "parallel"      # 并行分发
    JOIN = "join"              # 汇合（等全部前驱完成）
    ERROR = "error"            # 失败补偿路径


class RetryPolicy(BaseModel):
    times: int = 0
    backoff: Literal["fixed", "exponential"] = "fixed"


class Node(BaseModel):
    id: str
    kind: NodeKind
    label: str = ""
    params: dict[str, Any] = Field(default_factory=dict)
    position: dict[str, float] = Field(default_factory=lambda: {"x": 0.0, "y": 0.0})
    retry: RetryPolicy | None = None       # 工作流任务重试策略
    timeout: int | None = None             # 秒
    inputs: dict[str, str] = Field(default_factory=dict)   # 变量名 -> 来源路径
    outputs: dict[str, str] = Field(default_factory=dict)  # 变量名 -> 取值路径


class Edge(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    from_: str = Field(alias="from")
    to: str
    label: str | None = None               # 条件分支：True / False
    type: EdgeType = EdgeType.DATA
    join_key: str | None = None            # 同一汇合组共用


class Provenance(BaseModel):
    source: Literal["text", "sketch", "canvas", "manual"]
    confidence: float = 1.0
    needs_review: bool = False             # True 时界面必须走人工校正


class FlowGraph(BaseModel):
    schema_version: str = "1.0"
    domain: Domain
    name: str = "untitled"
    nodes: list[Node]
    edges: list[Edge]
    variables: dict[str, Any] = Field(default_factory=dict)
    provenance: Provenance

    @field_validator("nodes")
    @classmethod
    def _unique_ids(cls, nodes: list[Node]) -> list[Node]:
        ids = [n.id for n in nodes]
        if len(ids) != len(set(ids)):
            raise ValueError("节点 id 必须唯一")
        return nodes


__all__ = [
    "Domain",
    "NodeKind",
    "EdgeType",
    "RetryPolicy",
    "Node",
    "Edge",
    "Provenance",
    "FlowGraph",
]
