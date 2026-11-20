"""统一 IR schema —— 全项目唯一的图数据结构定义。

状态：**v1.0 冻结（D1）**。此后只允许新增字段 / 新增可选项，不允许改名、改类型、改语义。

职责边界（重要，别越界）
- 本文件负责：**字段级**约束（id 非空、label 归一化、数值范围、位置补全）。
- ``ir/validation.py`` 负责：**图级**结构约束（悬空边、必填参数、分支出口数），构造
  ``FlowGraph`` 时自动执行，违规即抛 ``ValidationError``。
- ``engines/logic_validator.py``（A8）负责：**逻辑**诊断（断开、不可达、死循环、表达式
  错误），只返回 ``list[Issue]``，不抛异常。三者互不重叠。

对外 JSON 约定
- 序列化一律 ``graph.to_dict()``（等价 ``model_dump(by_alias=True, mode="json")``），
  保证边字段名是 ``from`` 而不是 ``from_``。
- 存档文件后缀 ``.flow.json``，UTF-8 不转义中文（``graph.to_json()`` 已处理）。

命令行
- ``python -m ir --dump-schema``  导出 JSON Schema（供 B2 的 LLM 结构化输出用）
- ``python -m ir --check <file>`` 校验一个或多个 ``.flow.json``
"""

from __future__ import annotations

import json
from enum import Enum
from functools import cached_property
from pathlib import Path
from typing import Any, Literal

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    ValidationError,
    ValidationInfo,
    field_validator,
    model_validator,
)

#: 当前 IR 版本。字段语义发生不兼容变化时才改主版本号。
SCHEMA_VERSION = "1.0"

#: 存档文件后缀
GRAPH_SUFFIX = ".flow.json"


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

    @field_validator("times")
    @classmethod
    def _times_non_negative(cls, v: int) -> int:
        if v < 0:
            raise ValueError("retry.times 不能为负数")
        return v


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

    @field_validator("id")
    @classmethod
    def _id_clean(cls, v: str) -> str:
        """id 会出现在边引用、事件流、界面高亮里，必须干净。"""
        v = v.strip()
        if not v:
            raise ValueError("节点 id 不能为空")
        if any(ch.isspace() for ch in v):
            raise ValueError(f"节点 id {v!r} 不能包含空白字符（否则边引用难以对齐）")
        return v

    @field_validator("timeout")
    @classmethod
    def _timeout_positive(cls, v: int | None) -> int | None:
        if v is not None and v <= 0:
            raise ValueError("timeout 必须是正整数（秒）")
        return v

    @model_validator(mode="after")
    def _normalize_position(self) -> Node:
        """补全缺失坐标，避免界面渲染时 KeyError。"""
        x = float(self.position.get("x", 0.0))
        y = float(self.position.get("y", 0.0))
        if self.position != {"x": x, "y": y}:
            self.position = {"x": x, "y": y}
        return self


class Edge(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    from_: str = Field(alias="from")
    to: str
    label: str | None = None               # 条件分支：True / False
    type: EdgeType = EdgeType.DATA
    join_key: str | None = None            # 同一汇合组共用
    #: 是否为「补齐推断」出来的边。图上并无此连线，是结构补齐按阅读顺序猜的。
    #: None = 有图像证据；True = 推断，前端应高亮让用户确认（别当成事实展示）。
    #: 用 None 而不是 False 作默认值，配合 model_dump(exclude_none=True) 才不会
    #: 给每一条正常边都塞一个 "inferred": false，把已有快照/断言的 diff 撑爆。
    inferred: bool | None = None

    @field_validator("from_", "to")
    @classmethod
    def _endpoint_clean(cls, v: str) -> str:
        v = v.strip()
        if not v:
            raise ValueError("边的端点节点 id 不能为空")
        return v

    @field_validator("label")
    @classmethod
    def _normalize_label(cls, v: str | None) -> str | None:
        """只做大小写归一化（true/TRUE → True），不做语义翻译。

        中文「是/否」等写法一律拒绝并提示——契约要确定，不要靠猜。
        """
        if v is None:
            return None
        s = v.strip()
        if s.lower() in {"true", "false"}:
            return s.capitalize()
        return s

    @model_validator(mode="after")
    def _label_and_join_rules(self) -> Edge:
        if self.type == EdgeType.CONDITIONAL:
            if not self.label:
                raise ValueError(
                    f"条件边 {self.from_}->{self.to} 必须携带 label（'True' 或 'False'）"
                )
            if self.label not in {"True", "False"}:
                raise ValueError(
                    f"条件边 {self.from_}->{self.to} 的 label 必须是 'True'/'False'，"
                    f"当前为 {self.label!r}"
                )
        elif self.label in {"True", "False"}:
            raise ValueError(
                f"边 {self.from_}->{self.to} 带有分支 label {self.label!r}，"
                f"但 type={self.type.value}；分支边请设 type='conditional'"
            )
        if self.type == EdgeType.JOIN and not (self.join_key or "").strip():
            raise ValueError(f"汇合边 {self.from_}->{self.to} 必须提供 join_key")
        return self


class Provenance(BaseModel):
    source: Literal["text", "sketch", "canvas", "manual"]
    confidence: float = Field(default=1.0, ge=0.0, le=1.0)
    needs_review: bool = False             # True 时界面必须走人工校正


class FlowGraph(BaseModel):
    """统一图结构。构造即做结构校验（可用 context skip_structure 跳过，见 parse_graph_soft）。"""

    schema_version: str = SCHEMA_VERSION
    domain: Domain
    name: str = "untitled"
    nodes: list[Node]
    edges: list[Edge]
    variables: dict[str, Any] = Field(default_factory=dict)
    provenance: Provenance

    # ---------------- 字段级校验 ----------------
    @field_validator("schema_version")
    @classmethod
    def _version_format(cls, v: str) -> str:
        parts = v.split(".")
        if len(parts) != 2 or not all(p.isdigit() for p in parts):
            raise ValueError(f"schema_version 必须是 '主.次' 形式，当前为 {v!r}")
        return v

    @field_validator("nodes")
    @classmethod
    def _unique_ids(cls, nodes: list[Node]) -> list[Node]:
        ids = [n.id for n in nodes]
        dup = sorted({i for i in ids if ids.count(i) > 1})
        if dup:
            raise ValueError(f"节点 id 必须唯一，重复项：{', '.join(dup)}")
        return nodes

    # ---------------- 图级结构校验 ----------------
    @model_validator(mode="after")
    def _structure(self, info: ValidationInfo) -> FlowGraph:
        """调用 ir/validation.py 的规则表。延迟导入避免循环依赖。"""
        if (info.context or {}).get("skip_structure"):
            return self
        from ir.validation import check_structure

        errors = check_structure(self)
        if errors:
            raise ValueError("图结构校验未通过：\n" + "\n".join(errors))
        return self

    # ---------------- 便捷查询（引擎 A4/A6 共用） ----------------
    @cached_property
    def node_map(self) -> dict[str, Node]:
        """id → Node。图构造后视为不可变，故可安全缓存。"""
        return {n.id: n for n in self.nodes}

    def node(self, node_id: str) -> Node:
        """按 id 取节点，缺失时抛出带上下文的 KeyError。"""
        try:
            return self.node_map[node_id]
        except KeyError:
            raise KeyError(f"图中不存在节点 {node_id!r}") from None

    def out_edges(self, node_id: str) -> list[Edge]:
        """出边（保持 edges 声明顺序，条件分支依赖此顺序稳定）。"""
        return [e for e in self.edges if e.from_ == node_id]

    def in_edges(self, node_id: str) -> list[Edge]:
        """入边。"""
        return [e for e in self.edges if e.to == node_id]

    @property
    def start_node(self) -> Node | None:
        """唯一的 START 节点（结构校验保证存在且唯一）。"""
        for n in self.nodes:
            if n.kind == NodeKind.START:
                return n
        return None

    @property
    def end_nodes(self) -> list[Node]:
        """所有 END 节点。"""
        return [n for n in self.nodes if n.kind == NodeKind.END]

    # ---------------- 序列化 ----------------
    def to_dict(self) -> dict[str, Any]:
        """对外 JSON 字典（by_alias，保证 from 字段名正确）。"""
        return self.model_dump(by_alias=True, mode="json")

    def to_json(self, indent: int = 2) -> str:
        """带缩进、不转义中文的 JSON 文本。"""
        return json.dumps(self.to_dict(), ensure_ascii=False, indent=indent)

    def save(self, path: str | Path) -> Path:
        """写盘为 ``.flow.json``（父目录不存在时自动创建）。"""
        target = Path(path)
        if target.suffix != ".json":
            target = target.with_name(target.name + GRAPH_SUFFIX)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(self.to_json() + "\n", encoding="utf-8", newline="\n")
        return target


# ==================== 模块级工具函数 ====================

def parse_graph(data: dict[str, Any] | str) -> FlowGraph:
    """严格解析：字段与结构全部校验，不合规抛 ``ValidationError``。"""
    if isinstance(data, str):
        return FlowGraph.model_validate_json(data)
    return FlowGraph.model_validate(data)


def parse_graph_soft(data: dict[str, Any] | str) -> tuple[FlowGraph | None, list[str]]:
    """宽松解析：**结构问题不抛异常**，返回 (graph, errors)。

    用途：
    - C 的人工校正页存草稿（画到一半、分支还没连完）；
    - B 的 LLM 修复循环（拿错误列表回喂模型重试）。

    字段级错误（类型错、枚举非法）仍无法构造对象，此时返回 ``(None, errors)``。
    """
    payload = json.loads(data) if isinstance(data, str) else data
    try:
        graph = FlowGraph.model_validate(payload, context={"skip_structure": True})
    except ValidationError as exc:
        return None, [_format_field_error(err) for err in exc.errors()]

    from ir.validation import check_structure

    return graph, check_structure(graph)


def diagnose_payload(data: dict[str, Any] | str) -> list[str]:
    """诊断任意 payload，**永不抛异常**，返回人类可读错误列表（空列表 = 合规）。

    这是给 B 的 LLM 重试循环用的入口：把返回的字符串拼进下一轮 prompt 即可。
    """
    try:
        return parse_graph_soft(data)[1]
    except (json.JSONDecodeError, TypeError) as exc:
        return [f"JSON 无法解析：{exc}"]


def load_graph(path: str | Path) -> FlowGraph:
    """从 ``.flow.json`` 读取并严格校验。"""
    return FlowGraph.model_validate_json(Path(path).read_text(encoding="utf-8"))


def save_graph(graph: FlowGraph, path: str | Path) -> Path:
    """等价于 ``graph.save(path)``，便于函数式调用。"""
    return graph.save(path)


def export_json_schema(path: str | Path | None = None) -> dict[str, Any]:
    """导出 JSON Schema（by_alias=True，属性名为 ``from``）。

    用途：B2 把 schema 塞进 LLM 的 structured output / function calling 约束，
    从源头减少"模型输出格式错"的概率；同时可作为前端表单生成的依据。
    """
    schema = FlowGraph.model_json_schema(by_alias=True)
    schema["$schema"] = "https://json-schema.org/draft/2020-12/schema"
    schema["title"] = "Sketch2World FlowGraph"
    schema["description"] = f"统一 IR schema v{SCHEMA_VERSION}（冻结）。边字段名为 from。"
    if path is not None:
        target = Path(path)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(
            json.dumps(schema, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
            newline="\n",
        )
    return schema


def _format_field_error(err: dict[str, Any]) -> str:
    """把 pydantic 的错误条目转成一句可直接给用户看的中文。"""
    loc = ".".join(str(p) for p in err.get("loc", ())) or "<root>"
    msg = str(err.get("msg", "")).removeprefix("Value error, ")
    return f"[字段] {loc}: {msg}"


# ==================== 命令行 ====================

def _main(argv: list[str] | None = None) -> int:
    import argparse

    parser = argparse.ArgumentParser(prog="python -m ir", description="IR v1.0 工具")
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument(
        "--dump-schema",
        nargs="?",
        const=str(Path(__file__).with_name("flow_graph.schema.json")),
        metavar="PATH",
        help="导出 JSON Schema（默认写到 ir/flow_graph.schema.json）",
    )
    group.add_argument("--check", nargs="+", metavar="FILE", help="校验 .flow.json 文件")
    args = parser.parse_args(argv)

    if args.dump_schema:
        export_json_schema(args.dump_schema)
        print(f"JSON Schema 已写入 {args.dump_schema}")
        return 0

    failed = 0
    for item in args.check:
        errors = diagnose_payload(Path(item).read_text(encoding="utf-8"))
        if errors:
            failed += 1
            print(f"[FAIL] {item}")
            for line in errors:
                print(f"       {line}")
        else:
            print(f"[ OK ] {item}")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(_main())
