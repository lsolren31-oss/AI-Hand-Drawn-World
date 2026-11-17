"""IR 图级结构校验（A2）。

**边界声明**（避免和 A8 抢活）
- 本模块只判断"图作为数据结构是否自洽"：悬空边、必填参数、分支出口、domain 与 kind 兼容性。
  违规 = 数据坏，构造 ``FlowGraph`` 时直接抛异常。
- 逻辑问题（断开、不可达、死循环、单出口、表达式错误）属于 A8 ``engines/logic_validator.py``，
  返回 ``list[Issue]`` 而不抛异常。两套编码不重叠：本模块用 ``Sxxx``，A8 用 ``Exxx``。

错误编码表
| 编码 | 含义 |
|---|---|
| S001 | 图内没有任何节点 |
| S002 | 缺少 START 节点 |
| S003 | START 节点多于一个 |
| S004 | 缺少 END 节点 |
| S005 | 边的端点指向不存在的节点 |
| S006 | 重复边（from/to/label/type 完全相同） |
| S007 | 节点类型与 domain 不兼容（如 flowchart 里出现 TOOL_CALL） |
| S008 | 节点缺少该类型必需的参数 |
| S009 | 分支节点的出边必须恰好两条，且 label 为 True/False |
| S010 | 非分支节点存在 conditional 出边 |
| S011 | 自环边（from == to） |
"""

from __future__ import annotations

from ir.flow_ir import Domain, FlowGraph, Node, NodeKind

# 仅工作流可用的节点类型（公开：ir/registry.py 的元数据要与其一致，测试会交叉校验）
WORKFLOW_ONLY_KINDS: frozenset[NodeKind] = frozenset(
    {
        NodeKind.SUBFLOW,
        NodeKind.PARALLEL,
        NodeKind.JOIN,
        NodeKind.TOOL_CALL,
        NodeKind.HUMAN,
        NodeKind.WAIT,
        NodeKind.TRY,
    }
)

# 仅流程图可用的循环类型（工作流是 DAG，不允许显式 while/for）
FLOWCHART_ONLY_KINDS: frozenset[NodeKind] = frozenset({NodeKind.FOR, NodeKind.WHILE})

#: 需要"两条 True/False 出口"的节点类型
_BRANCH_KINDS: frozenset[NodeKind] = frozenset(
    {NodeKind.CONDITION, NodeKind.WHILE, NodeKind.FOR}
)

#: 每类节点的必填参数。
#: 结构为 ``{kind: (组1, 组2, ...)}``；每个"组"是同一语义的**同义键**列表，
#: 组内至少出现一个即可，所有组都必须满足。B 写 prompt 时按第一项输出最稳。
REQUIRED_PARAMS: dict[NodeKind, tuple[tuple[str, ...], ...]] = {
    NodeKind.INPUT: (("var", "name"),),
    NodeKind.OUTPUT: (("expr", "value"),),
    NodeKind.PROCESS: (("assign", "expr", "code"),),
    NodeKind.CONDITION: (("expr", "cond"),),
    NodeKind.WHILE: (("expr", "cond"),),
    NodeKind.FOR: (("var",), ("iter", "range")),
    NodeKind.TOOL_CALL: (("tool", "url"),),
    NodeKind.HUMAN: (("prompt", "message"),),
    NodeKind.SUBFLOW: (("ref", "flow_id"),),
    NodeKind.WAIT: (("seconds", "ms"),),
}


def required_params_of(kind: NodeKind) -> tuple[tuple[str, ...], ...]:
    """取某类节点的必填参数组；无必填参数时返回空元组。

    组内任一键即可，组间必须全部满足。``ir/registry.py`` 的元数据展示复用本函数，
    保证"参数契约"只有一个维护点。
    """
    return REQUIRED_PARAMS.get(kind, ())


def _err(code: str, message: str) -> str:
    return f"[{code}] {message}"


def _check_params(node: Node) -> list[str]:
    """按 REQUIRED_PARAMS 检查单节点参数（S008）。"""
    groups = required_params_of(node.kind)
    if not groups:
        return []
    missing = [
        group for group in groups if not any(k in node.params for k in group)
    ]
    if not missing:
        return []
    wanted = "、".join("|".join(group) for group in missing)
    got = "、".join(sorted(node.params)) or "<空>"
    return [
        _err(
            "S008",
            f"节点 {node.id}({node.kind.value}) 缺少参数 {wanted}；当前 params 为 {got}",
        )
    ]


def _check_branch(node: Node, graph: FlowGraph) -> list[str]:
    """分支节点必须恰好两条 True/False 出边（S009 / S010）。"""
    outs = graph.out_edges(node.id)
    errors: list[str] = []

    if node.kind in _BRANCH_KINDS:
        labels = sorted(e.label for e in outs if e.label)
        if len(outs) != 2 or labels != ["False", "True"]:
            detail = "、".join(f"{e.to}({e.label})" for e in outs) or "<无>"
            errors.append(
                _err(
                    "S009",
                    f"分支节点 {node.id}({node.kind.value}) 必须恰好有两条出边且 label 分别为 "
                    f"True/False；当前出边：{detail}",
                )
            )
    else:
        bad = [e for e in outs if e.type.value == "conditional"]
        if bad:
            detail = "、".join(f"{e.to}({e.label})" for e in bad)
            errors.append(
                _err(
                    "S010",
                    f"节点 {node.id}({node.kind.value}) 不是分支节点，却有 conditional 出边：{detail}",
                )
            )
    return errors


def check_structure(graph: FlowGraph) -> list[str]:
    """返回全部结构错误（空列表 = 通过）。**不抛异常**，便于软校验场景复用。"""
    errors: list[str] = []

    # S001 空图
    if not graph.nodes:
        return [_err("S001", "图内没有任何节点")]

    ids = {n.id for n in graph.nodes}

    # S002 / S003 START 唯一性
    starts = [n for n in graph.nodes if n.kind == NodeKind.START]
    if not starts:
        errors.append(_err("S002", "缺少 START 节点：每个图必须有且只有一个起点"))
    elif len(starts) > 1:
        names = "、".join(n.id for n in starts)
        errors.append(_err("S003", f"START 节点多于一个：{names}"))

    # S004 至少一个 END
    if not any(n.kind == NodeKind.END for n in graph.nodes):
        errors.append(_err("S004", "缺少 END 节点：执行无法正常终止"))

    # S005 悬空边 / S006 重复边 / S011 自环
    seen: set[tuple[str, str, str | None, str]] = set()
    for edge in graph.edges:
        if edge.from_ not in ids or edge.to not in ids:
            missing = [x for x in (edge.from_, edge.to) if x not in ids]
            errors.append(
                _err(
                    "S005",
                    f"边 {edge.from_}->{edge.to} 指向不存在的节点：{'、'.join(missing)}",
                )
            )
        key = (edge.from_, edge.to, edge.label, edge.type.value)
        if key in seen:
            errors.append(
                _err("S006", f"重复边 {edge.from_}->{edge.to}(label={edge.label})")
            )
        seen.add(key)
        if edge.from_ == edge.to and edge.from_ in ids:
            errors.append(_err("S011", f"自环边 {edge.from_}->{edge.to}：请插入中间处理节点"))

    # S007 domain / kind 兼容性
    for node in graph.nodes:
        if node.kind in WORKFLOW_ONLY_KINDS and graph.domain == Domain.FLOWCHART:
            errors.append(
                _err(
                    "S007",
                    f"节点 {node.id} 的类型 {node.kind.value} 仅工作流可用，"
                    f"当前 domain=flowchart",
                )
            )
        elif node.kind in FLOWCHART_ONLY_KINDS and graph.domain == Domain.WORKFLOW:
            errors.append(
                _err(
                    "S007",
                    f"节点 {node.id} 的类型 {node.kind.value} 仅流程图可用；"
                    f"工作流是 DAG，循环请用 PARALLEL/JOIN 或拆子流程",
                )
            )

    # S008 必填参数 + S009/S010 分支出口
    for node in graph.nodes:
        errors.extend(_check_params(node))
        errors.extend(_check_branch(node, graph))

    return errors


def summarize(node_kind: NodeKind) -> str:
    """给界面/文档用的一行参数说明，如 ``INPUT: var|name``。"""
    groups = REQUIRED_PARAMS.get(node_kind)
    if not groups:
        return f"{node_kind.value}: <无必填参数>"
    return f"{node_kind.value}: " + " + ".join("|".join(g) for g in groups)


def required_param_table() -> list[tuple[str, str]]:
    """(节点类型, 必填参数说明) 列表，按枚举顺序，供 README / 表单提示生成。"""
    return [(kind.value, summarize(kind).split(": ", 1)[1]) for kind in NodeKind]


__all__ = [
    "FLOWCHART_ONLY_KINDS",
    "REQUIRED_PARAMS",
    "WORKFLOW_ONLY_KINDS",
    "check_structure",
    "required_param_table",
    "required_params_of",
    "summarize",
]
