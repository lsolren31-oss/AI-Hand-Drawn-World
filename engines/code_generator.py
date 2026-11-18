"""IR → 可运行 Python 代码生成（B5/B6）。

对外契约（冻结）::

    generate(graph: FlowGraph) -> str

- flowchart：结构化代码生成（顺序 / if-else / while / for），INPUT 节点作为
  ``solve()`` 参数，OUTPUT 节点 print 并记录返回值；不使用 eval。
- workflow：生成编排脚本，内嵌 IR payload 并调用受控执行器（A 的 Executor），
  并行 / 汇合 / 重试由调度器负责，不内联裸业务逻辑。
"""

from __future__ import annotations

import pprint
from collections import deque
from typing import Any

from ir import Domain, FlowGraph, Node, NodeKind

_INDENT = "    "

_TYPE_ANNOTATIONS = {
    "int": "int", "float": "float", "str": "str",
    "bool": "bool", "list": "list", "dict": "dict",
}


class CodeGenError(Exception):
    """代码生成失败（图结构无法映射为结构化代码）。"""


def _param(node: Node, *keys: str) -> Any:
    for key in keys:
        if key in node.params:
            return node.params[key]
    raise CodeGenError(f"节点 {node.id}({node.kind.value}) 缺少参数 {'|'.join(keys)}")


def _branch_targets(graph: FlowGraph, node_id: str) -> tuple[str, str]:
    """取分支节点的 (True 目标, False 目标)。结构校验 S009 保证恰好两条。"""
    outs = graph.out_edges(node_id)
    targets = {e.label: e.to for e in outs}
    if "True" not in targets or "False" not in targets:
        raise CodeGenError(f"分支节点 {node_id} 缺少 True/False 出边")
    return targets["True"], targets["False"]


class _FlowchartEmitter:
    """把 flowchart IR 递归展开为结构化 Python 语句。"""

    def __init__(self, graph: FlowGraph) -> None:
        """初始化发射器与邻接表。"""
        self.g = graph
        self.lines: list[str] = []
        self._adj: dict[str, list[str]] = {}
        self._loops: list[tuple[str, str]] = []  # (循环头, 循环出口) 栈
        for edge in graph.edges:
            self._adj.setdefault(edge.from_, []).append(edge.to)

    def _line(self, indent: int, text: str) -> None:
        self.lines.append(_INDENT * indent + text)

    def _reachable(self, source: str, active: frozenset[str]) -> dict[str, int]:
        """BFS 距离表（含自身，距离 0）；不展开 active 中的循环头，避免把回边当汇合路径。"""
        dist = {source: 0}
        queue = deque([source])
        while queue:
            current = queue.popleft()
            if current in active and current != source:
                continue
            for nxt in self._adj.get(current, []):
                if nxt not in dist:
                    dist[nxt] = dist[current] + 1
                    queue.append(nxt)
        return dist

    def _merge_point(
        self, true_target: str, false_target: str, stop: frozenset[str], active: frozenset[str]
    ) -> str | None:
        """找两条分支的汇合点：优先 stop 集合中双方都可达的节点（循环出口/END），
        否则取双方都可达、距离和最小的节点。"""
        if true_target == false_target:
            return true_target
        dist_t = self._reachable(true_target, active)
        dist_f = self._reachable(false_target, active)
        common = set(dist_t) & set(dist_f)
        if not common:
            return None
        preferred = common & stop
        candidates = preferred or common
        return min(candidates, key=lambda nid: (dist_t[nid] + dist_f[nid], dist_t[nid]))

    def _boundary_stmt(self, target: str) -> str:
        """分支目标是 stop 边界时的语句：回边→continue，循环出口→break，其余→pass。"""
        if self._loops:
            header, exit_ = self._loops[-1]
            if target == header:
                return "continue"
            if target == exit_:
                return "break"
        return "pass"

    def _statements(self, node: Node) -> list[str]:
        kind = node.kind
        if kind == NodeKind.PROCESS:
            code = str(_param(node, "assign", "code", "expr"))
            return code.splitlines() or ["pass"]
        if kind == NodeKind.OUTPUT:
            if "expr" in node.params:
                expr = str(node.params["expr"])
            else:
                value = node.params.get("value")
                expr = value if isinstance(value, str) else repr(value)
            return [f"_result = {expr}", "print(_result)"]
        return []

    def emit_block(
        self,
        node_id: str | None,
        indent: int,
        stop: frozenset[str],
        active: frozenset[str],
        in_loop: bool = False,
    ) -> None:
        """从 node_id 顺序发射语句，直到 stop 集合 / END / 回边。"""
        while node_id is not None and node_id not in active:
            node = self.g.node(node_id)
            kind = node.kind
            if kind == NodeKind.END:
                if in_loop:
                    self._line(indent, "return _result")
                return
            if node_id in stop:
                return
            if kind in (NodeKind.WHILE, NodeKind.FOR):
                body, exit_ = _branch_targets(self.g, node_id)
                if kind == NodeKind.WHILE:
                    self._line(indent, f"while {_param(node, 'expr', 'cond')}:")
                else:
                    var = _param(node, "var")
                    iter_ = str(_param(node, "iter", "range"))
                    self._line(indent, f"for {var} in {iter_}:")
                self._loops.append((node_id, exit_))
                before = len(self.lines)
                self.emit_block(body, indent + 1, stop | {node_id, exit_}, active | {node_id}, True)
                if len(self.lines) == before:
                    self._line(indent + 1, "pass")
                self._loops.pop()
                node_id = exit_
                continue
            if kind == NodeKind.CONDITION:
                true_t, false_t = _branch_targets(self.g, node_id)
                branch_stop = stop | {node_id}
                boundary = true_t in branch_stop or false_t in branch_stop
                merge = None
                if not boundary:
                    merge = self._merge_point(true_t, false_t, branch_stop, active | {node_id})
                    if merge:
                        branch_stop = branch_stop | {merge}
                self._line(indent, f"if {_param(node, 'expr', 'cond')}:")
                if true_t in branch_stop:
                    self._line(indent + 1, self._boundary_stmt(true_t))
                else:
                    before = len(self.lines)
                    self.emit_block(true_t, indent + 1, branch_stop, active | {node_id}, in_loop)
                    if len(self.lines) == before:
                        self._line(indent + 1, "pass")
                self._line(indent, "else:")
                if false_t in branch_stop:
                    self._line(indent + 1, self._boundary_stmt(false_t))
                else:
                    before = len(self.lines)
                    self.emit_block(false_t, indent + 1, branch_stop, active | {node_id}, in_loop)
                    if len(self.lines) == before:
                        self._line(indent + 1, "pass")
                if boundary:
                    return
                node_id = merge
                continue
            for stmt in self._statements(node):
                self._line(indent, stmt)
            outs = self.g.out_edges(node_id)
            node_id = outs[0].to if outs else None

    def emit_body(self, indent: int) -> None:
        """从 START 后继开始发射整个函数体。"""
        start = self.g.start_node
        if start is None:
            raise CodeGenError("图缺少 START 节点")
        outs = self.g.out_edges(start.id)
        if not outs:
            raise CodeGenError("START 节点没有出边")
        before = len(self.lines)
        self.emit_block(outs[0].to, indent, frozenset(), frozenset({start.id}))
        if len(self.lines) == before:
            self._line(indent, "pass")


def _var_declaration(graph: FlowGraph, name: str) -> tuple[str, Any]:
    decl = graph.variables.get(name) or {}
    annotation = _TYPE_ANNOTATIONS.get(str(decl.get("type", "")), "object")
    return annotation, decl.get("default")


def _generate_flowchart(graph: FlowGraph) -> str:
    input_vars: list[str] = []
    for node in graph.nodes:
        if node.kind == NodeKind.INPUT:
            var = str(_param(node, "var", "name"))
            if var not in input_vars:
                input_vars.append(var)

    params = []
    for var in input_vars:
        annotation, default = _var_declaration(graph, var)
        params.append(f"{var}: {annotation} = {default!r}")
    signature = ", ".join(params)

    emitter = _FlowchartEmitter(graph)
    emitter.emit_body(1)

    header = [
        f'"""{graph.name} —— 由 Sketch2World 代码生成器（B5）从 FlowGraph IR 自动生成。"""',
        "from __future__ import annotations",
        "",
        "",
        f"def solve({signature}) -> object:",
        f'    """{graph.name}：INPUT 节点作为参数，OUTPUT 节点打印并返回最后一个输出值。"""',
    ]
    init_lines = []
    for name in graph.variables:
        if name in input_vars:
            continue
        annotation, default = _var_declaration(graph, name)
        init_lines.append(f"{_INDENT}{name}: {annotation} = {default!r}")
    init_lines.append(f"{_INDENT}_result: object = None")
    tail = [
        f"{_INDENT}return _result",
        "",
        "",
        'if __name__ == "__main__":',
        f"{_INDENT}solve()",
        "",
    ]
    return "\n".join(header + init_lines + emitter.lines + tail)


def _generate_workflow(graph: FlowGraph) -> str:
    payload = pprint.pformat(graph.to_dict(), width=100, sort_dicts=False)
    payload_lines = "\n".join(_INDENT + line if line else "" for line in payload.splitlines())
    return f'''"""{graph.name} —— workflow 编排脚本（B6，由 Sketch2World 代码生成器自动生成）。

本脚本不内联裸业务逻辑：并行分发、汇合等待、失败重试与超时均由受控执行器
（engines.execution_engine.Executor，A4/A6）按 IR 中的 retry / timeout /
parallel / join 声明统一调度。
"""

from __future__ import annotations

from typing import Any

from ir import FlowGraph, parse_graph

GRAPH_PAYLOAD: dict[str, Any] = (
{payload_lines}
)


def build_graph() -> FlowGraph:
    """还原编排图（含并行 / 汇合 / 重试策略）。"""
    return parse_graph(GRAPH_PAYLOAD)


def run(inputs: dict[str, Any] | None = None) -> Any:
    """交给受控执行器按 DAG 调度执行，返回 ExecutionResult。"""
    from engines.execution_engine import Executor  # 延迟导入：A4 就绪后即可真跑

    return Executor().run(build_graph(), inputs or {{}})


if __name__ == "__main__":
    print(run())
'''


def generate(graph: FlowGraph) -> str:
    """按 domain 生成可运行 Python 代码文本（flowchart 算法程序 / workflow 编排脚本）。"""
    if graph.domain == Domain.WORKFLOW:
        return _generate_workflow(graph)
    return _generate_flowchart(graph)


__all__ = ["generate", "CodeGenError"]