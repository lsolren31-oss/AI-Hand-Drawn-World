"""IR → 可运行代码生成（B5/B6），支持多种目标语言。

对外契约（冻结）::

    generate(graph: FlowGraph, language: str = "python") -> str

- flowchart：结构化代码生成（顺序 / if-else / while / for），INPUT 节点作为入口
  参数，OUTPUT 节点打印（并记录返回值）；不使用 eval。
- workflow：生成编排脚本，内嵌 IR payload 并调用受控执行器（A 的 Executor），
  并行 / 汇合 / 重试由调度器负责，不内联裸业务逻辑。

**控制流展开只写一遍**（``_FlowchartEmitter``），语言差异全在
``engines/code_targets.py``：块怎么开闭、语句怎么结束、变量怎么声明、表达式里的
``and`` 在 C 里写成 ``&&``。加一门语言 = 加一个 Target 子类。
"""

from __future__ import annotations

import pprint
import re
from collections import deque
from typing import Any

from engines.code_targets import INDENT as _INDENT
from engines.code_targets import CodeGenError, Target, all_decls, get_target
from engines.statement_parser import iter_names
from ir import Domain, FlowGraph, Node, NodeKind

__all__ = ["CodeGenError", "entry_inputs", "generate"]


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


def _reachable(graph: FlowGraph, sources: list[str]) -> set[str]:
    """从 sources 出发可达的节点集合（含 sources 自身）。"""
    seen: set[str] = set()
    stack = list(sources)
    while stack:
        current = stack.pop()
        if current in seen:
            continue
        seen.add(current)
        stack.extend(edge.to for edge in graph.out_edges(current))
    return seen


def _cycle_path(graph: FlowGraph) -> list[str] | None:
    """找一条「非法环」并返回环上节点序列；无环返回 None。

    WHILE/FOR 节点自带的回边（循环体内指回循环头）是结构化展开需要的，不计入环；
    其余任何环都会让 emitter 在环上无限迭代——历史上直接表现为进程永久卡死。
    """
    loop_headers = {n.id for n in graph.nodes if n.kind in (NodeKind.WHILE, NodeKind.FOR)}
    back_edges: set[tuple[str, str]] = set()
    for edge in graph.edges:
        if edge.to not in loop_headers:
            continue
        body = [out.to for out in graph.out_edges(edge.to)]
        if edge.from_ in _reachable(graph, body):
            back_edges.add((edge.from_, edge.to))

    adj: dict[str, list[str]] = {}
    for edge in graph.edges:
        if (edge.from_, edge.to) not in back_edges:
            adj.setdefault(edge.from_, []).append(edge.to)

    state: dict[str, int] = {}  # 1=在当前路径上，2=已完成
    for root in (node.id for node in graph.nodes):
        if state.get(root):
            continue
        path: list[str] = []
        stack: list[tuple[str, int]] = [(root, 0)]
        while stack:
            node_id, index = stack[-1]
            if index == 0:
                if state.get(node_id) == 2:
                    stack.pop()
                    continue
                state[node_id] = 1
                path.append(node_id)
            children = adj.get(node_id, [])
            if index < len(children):
                stack[-1] = (node_id, index + 1)
                child = children[index]
                if state.get(child) == 1:
                    return path[path.index(child):] + [child]
                if not state.get(child):
                    stack.append((child, 0))
            else:
                state[node_id] = 2
                stack.pop()
                path.pop()
    return None


class _FlowchartEmitter:
    """把 flowchart IR 递归展开为结构化语句。

    这里**只写一遍控制流**：什么时候开 if、什么时候回边变 continue、两条分支在
    哪儿汇合。具体长什么样（``if (...) {`` 还是 ``if ...:``）交给 ``Target``。
    """

    def __init__(self, graph: FlowGraph, target: Target | None = None) -> None:
        """初始化发射器与邻接表。"""
        self.g = graph
        self.t = target or get_target("python")
        self.lines: list[str] = []
        self._adj: dict[str, list[str]] = {}
        self._loops: list[tuple[str, str]] = []  # (循环头, 循环出口) 栈
        # 变量名 → 声明类型：C 那种要占位符的语言靠它挑 %d / %g。
        # 必须用 all_decls（含图上写出来的中间变量），只有 graph.variables 会漏。
        self.kinds: dict[str, str] = {
            name: decl.kind for name, decl in all_decls(graph).items()
        }
        for edge in graph.edges:
            self._adj.setdefault(edge.from_, []).append(edge.to)

    def _line(self, indent: int, text: str) -> None:
        self.lines.append(_INDENT * indent + text if text else "")

    def _close(self, indent: int) -> None:
        """收块。缩进语言返回 ``None``，什么都不写。"""
        tail = self.t.close_block()
        if tail is not None:
            self._line(indent, tail)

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
        """分支目标是 stop 边界时的语句：回边→continue，循环出口→break，其余→空语句。"""
        if self._loops:
            header, exit_ = self._loops[-1]
            if target == header:
                return self.t.stmt("continue")
            if target == exit_:
                return self.t.stmt("break")
        return self.t.empty_stmt()

    def _statements(self, node: Node) -> list[str]:
        kind = node.kind
        if kind == NodeKind.PROCESS:
            code = str(_param(node, "assign", "code", "expr"))
            # 一个 PROCESS 框里可能写了多行；每行都要各自收尾（`;` 或什么都不加）
            return [self.t.stmt(line) for line in code.splitlines()] or [self.t.empty_stmt()]
        if kind == NodeKind.OUTPUT:
            if "expr" in node.params:
                expr = str(node.params["expr"])
            else:
                value = node.params.get("value")
                expr = value if isinstance(value, str) else repr(value)
            return self.t.output(expr, self.kinds)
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
                    # 循环体里撞上 END：直接收尾（Python 返回 _result，其它语言 return 0）
                    self._line(indent, self.t.loop_exit_return())
                return
            if node_id in stop:
                return
            if kind in (NodeKind.WHILE, NodeKind.FOR):
                body, exit_ = _branch_targets(self.g, node_id)
                if kind == NodeKind.WHILE:
                    self._line(indent, self.t.while_open(str(_param(node, "expr", "cond"))))
                else:
                    var = _param(node, "var")
                    iter_ = str(_param(node, "iter", "range"))
                    self._line(indent, self.t.for_open(var, iter_))
                self._loops.append((node_id, exit_))
                before = len(self.lines)
                self.emit_block(body, indent + 1, stop | {node_id, exit_}, active | {node_id}, True)
                if len(self.lines) == before:
                    self._line(indent + 1, self.t.empty_stmt())
                self._loops.pop()
                self._close(indent)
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
                self._line(indent, self.t.if_open(str(_param(node, "expr", "cond"))))
                if true_t in branch_stop:
                    self._line(indent + 1, self._boundary_stmt(true_t))
                else:
                    before = len(self.lines)
                    self.emit_block(true_t, indent + 1, branch_stop, active | {node_id}, in_loop)
                    if len(self.lines) == before:
                        self._line(indent + 1, self.t.empty_stmt())
                self._line(indent, self.t.else_open())
                if false_t in branch_stop:
                    self._line(indent + 1, self._boundary_stmt(false_t))
                else:
                    before = len(self.lines)
                    self.emit_block(false_t, indent + 1, branch_stop, active | {node_id}, in_loop)
                    if len(self.lines) == before:
                        self._line(indent + 1, self.t.empty_stmt())
                self._close(indent)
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
            self._line(indent, self.t.empty_stmt())


def _assign_target(node: Node) -> str | None:
    """取赋值语句的左值名（没有就返回 None）。"""
    for key in ("assign", "code"):
        text = node.params.get(key)
        if not isinstance(text, str):
            continue
        match = re.match(r"^\s*([A-Za-z_\u4e00-\u9fff][\w\u4e00-\u9fff]*)", text)
        if match:
            return match.group(1)
    return None


def _node_reads(node: Node) -> set[str]:
    """节点读取的名字。

    **赋值语句的左值不算读取**（`S = S - 1` 左边那个 S 是写），否则"先写后读"会被
    误判成"有人在入口处读它"。增量赋值 `i += 1` 例外：它本来就先读再加。
    """
    names: set[str] = set()
    target = _assign_target(node)
    for key, value in node.params.items():
        if not isinstance(value, str):
            continue
        found = set(iter_names(value))
        if key in ("assign", "code") and target and not re.search(r"\+=", value):
            found.discard(target)
        names |= found
    return names


def entry_inputs(graph: FlowGraph) -> list[str]:
    """**在任一赋值之前就被读取**的变量 —— 它们的值只有外部能给。

    为什么不能用"只读不写"当判据：`S = S - 1` 这种一步既读又写，按"只读"筛就漏了，
    于是 S 被当成内部变量初始化成 0，程序永远从 0 开始、永远走同一条分支
    （实测就是这个症状：补全把 `going_down(S-1)` 翻成 `S = S - 1` 之后，
    S 反而从参数里消失了）。

    做法是从 START 做一次"到达定值"传播：每个节点带着"到这里为止已经定过值的名字"
    往下走，某节点读到不在集合里的名字 → 那是入口输入。环上靠集合单调增长收敛。
    """
    start = graph.start_node
    if start is None:
        return []

    reads = {node.id: _node_reads(node) for node in graph.nodes}
    writes = {node.id: {t} if (t := _assign_target(node)) else set() for node in graph.nodes}

    external: list[str] = []
    seen: dict[str, frozenset[str]] = {}
    queue: list[tuple[str, frozenset[str]]] = [(start.id, frozenset())]
    while queue:
        node_id, defined = queue.pop()
        if node_id in seen and seen[node_id] >= defined:
            continue
        seen[node_id] = seen.get(node_id, defined) | defined
        for name in reads.get(node_id, set()) - defined:
            if name not in external:
                external.append(name)
        nxt = defined | writes.get(node_id, set()) | frozenset(external)
        for edge in graph.out_edges(node_id):
            queue.append((edge.to, frozenset(nxt)))
    return external


def _input_vars(graph: FlowGraph) -> list[str]:
    """函数的入参：INPUT 节点要的变量 + 入口处就被读取的变量。

    第二条是手绘图的关键：`S=0?` 里的 S 从外部进来，图上没有任何 INPUT 框。
    只按"声明了什么"或"没被写过"来判都会漏 —— 见 `entry_inputs` 的说明。
    """
    ordered: list[str] = []
    for node in graph.nodes:
        if node.kind != NodeKind.INPUT:
            continue
        var = str(_param(node, "var", "name"))
        if var not in ordered:
            ordered.append(var)
    for name in entry_inputs(graph):
        if name not in ordered:
            ordered.append(name)
    return ordered


def _generate_flowchart(graph: FlowGraph, target: Target) -> str:
    """控制流展开（只写一遍）→ 交给目标语言拼成整份程序。"""
    cycle = _cycle_path(graph)
    if cycle:
        raise CodeGenError(
            "图存在非法环路 " + " → ".join(cycle)
            + "（除 WHILE/FOR 回边外不允许成环），无法生成结构化代码"
        )
    input_vars = _input_vars(graph)
    emitter = _FlowchartEmitter(graph, target)
    emitter.emit_body(0)
    return target.wrap(emitter.lines, graph=graph, input_vars=input_vars)


def _generate_workflow(graph: FlowGraph) -> str:
    payload = pprint.pformat(graph.to_dict(), width=100, sort_dicts=False)
    payload_lines = "\n".join(_INDENT + line if line else "" for line in payload.splitlines())
    return f'''"""{graph.name} —— workflow 编排脚本（B6，由 Sketch2World 代码生成器自动生成）。

本脚本不内联裸业务逻辑：并行分发、汇合等待、失败重试与超时均由受控执行器
（engines.dispatch.run_graph → WorkflowScheduler，A4/A6）按 IR 中的 retry /
timeout / parallel / join 声明统一调度。

运行位置有要求：脚本要靠仓库里的 ``ir`` / ``engines`` 才能真正执行（这是 workflow
编排脚本和 flowchart 脚本的区别，后者是自包含的）。请把它放在仓库目录（或其子目录，
比如 ``output/``）下运行；挪到别处启动会直接报错并说明原因，不会算出个假结果。
"""

from __future__ import annotations

import sys
from pathlib import Path


def _ensure_project_root() -> bool:
    """把仓库根目录加入 sys.path：生成物常被写到 output/ 等子目录，直接 import 会失败。

    向上找到 ``ir/__init__.py`` 所在目录即仓库根；找不到返回 False（由调用方报清晰错误）。
    """
    try:
        here = Path(__file__).resolve()
    except NameError:  # exec() 执行时没有 __file__
        here = Path.cwd() / "_generated_workflow.py"
    if here.is_dir():  # __file__ 为空串时 resolve 出的是目录，补个文件名好取父级
        here = here / "_generated_workflow.py"
    for base in (here.parent, *here.parents):
        if (base / "ir" / "__init__.py").is_file():
            entry = str(base)
            if entry not in sys.path:
                sys.path.insert(0, entry)
            return True
    return False


if not _ensure_project_root():
    raise RuntimeError(
        "找不到 Sketch2World 的 ir 包：请把本脚本放在仓库目录（或其子目录）下运行，"
        "或把仓库根目录加入 PYTHONPATH。"
    )

from typing import Any  # noqa: E402  引导 sys.path 之后才能 import 项目包
from ir import FlowGraph, parse_graph  # noqa: E402

GRAPH_PAYLOAD: dict[str, Any] = (
{payload_lines}
)


def build_graph() -> FlowGraph:
    """还原编排图（含并行 / 汇合 / 重试策略）。"""
    return parse_graph(GRAPH_PAYLOAD)


def run(inputs: dict[str, Any] | None = None) -> Any:
    """交给受控执行器按 DAG 调度执行，返回 ExecutionResult。"""
    from engines.dispatch import run_graph  # 延迟导入：公共入口，按 domain 分派

    return run_graph(build_graph(), inputs or {{}})


if __name__ == "__main__":
    print(run())
'''


def generate(graph: FlowGraph, language: str = "python") -> str:
    """按 domain / 目标语言生成可运行代码文本。

    - ``language="python"``（默认）：flowchart 出算法程序，workflow 出编排脚本。
    - 其它语言（C / C++ / Java / JavaScript）：只支持 flowchart。workflow 脚本要
      import 本项目的执行器，翻成别的语言没有意义，直接说清楚。

    Python 出门前过一遍 ``compile()``：``services.generate_code`` 的契约是
    "返回值保证可编译"，生成坏了就该当场报错，而不是让用户下载一个跑不起来的
    ``.py``。别的语言本进程里编不了，靠 ``tests/test_code_targets.py`` 真编译真运行。
    """
    target = get_target(language)
    if graph.domain == Domain.WORKFLOW:
        if target.key != "python":
            raise CodeGenError(
                f"workflow 编排脚本只能生成 Python：它要 import 本项目的执行器，"
                f"{target.name} 版没有对应的运行时"
            )
        return _generate_workflow(graph)
    code = _generate_flowchart(graph, target)
    if target.key != "python":
        return code
    try:
        compile(code, f"<codegen:{graph.name}>", "exec")
    except SyntaxError as exc:  # pragma: no cover - 真出这事说明生成器有 bug
        raise CodeGenError(
            f"生成的代码有语法错误（第 {exc.lineno} 行）：{exc.msg}\n"
            "这是生成器的 bug，不是图的错——请把这张图的 .flow.json 反馈给成员 B"
        ) from exc
    return code
