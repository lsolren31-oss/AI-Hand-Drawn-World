"""中间语句 → IR 节点的**唯一**发射器。

各语言的读取器（``code_reader`` 的 Python 走子、``code_brace`` 的花括号解析器）
只负责把源码变成 ``code_stmt`` 里的那几种语句；怎么铺节点、怎么连边，
全部收在这一份里 —— 因为这几条规则就是全部语义：

| 语句 | 铺成什么 |
|---|---|
| 赋值 | ``PROCESS``（``params.assign``） |
| 输入 | ``INPUT``（``params.var``） |
| 输出 | ``OUTPUT``（``params.expr``） |
| 判断 | ``CONDITION`` + 两条出边 ``True`` / ``False``，两支的出口合并成新前驱 |
| 循环 | ``WHILE`` / ``FOR``，``True`` 进体、体末回边，``False`` 往下走 |
| ``return`` | 有值：``OUTPUT`` → ``END``；无值：直接 ``END``。之后不可达的语句跳过 |

抄错任何一条，图会"看起来完整、跑出来是错的"，比报错难查得多 ——
所以宁可只有一份。
"""

from __future__ import annotations

import logging
from collections.abc import Sequence
from typing import Any

from engines.expression import validate_assignment, validate_expression
from inputs.code_stmt import (
    NO_DEFAULT,
    Assign,
    Declare,
    For,
    If,
    Input,
    Output,
    Param,
    Return,
    While,
)
from ir import Domain, FlowGraph, parse_graph
from ir.layout import layered_layout

logger = logging.getLogger("inputs.code_build")

__all__ = ["Builder", "CodeReadError"]

#: 前驱集合：(节点 id, 出边标签)。标签 None 表示无条件边。
Preds = list[tuple[str, "str | None"]]


class CodeReadError(Exception):
    """代码转图失败。

    必须带行号：用户手里有一份能跑的代码，报错却指不到位置等于没说。
    构造函数直接拼进 message，界面无需再格式化。
    """

    def __init__(self, message: str, *, line: int | None = None) -> None:
        self.line = line
        self.reason = message
        super().__init__(f"第 {line} 行：{message}" if line else message)


class Builder:
    """把 ``code_stmt`` 语句列表铺成 ``FlowGraph``。"""

    def __init__(self, name: str) -> None:
        self.name = name
        self.nodes: list[dict[str, Any]] = []
        self.edges: list[dict[str, Any]] = []
        self.variables: dict[str, Any] = {}
        self._counter = 0
        self._end_id = ""

    # ---------------- 基本操作

    def _add(self, kind: str, label: str, params: dict[str, Any]) -> str:
        self._counter += 1
        node_id = f"n{self._counter}"
        self.nodes.append(
            {
                "id": node_id,
                "kind": kind,
                "label": label,
                "params": params,
                "position": {"x": 0.0, "y": 0.0},
            }
        )
        return node_id

    def _link(self, src: str, dst: str, label: str | None = None) -> None:
        edge: dict[str, Any] = {"from": src, "to": dst}
        if label:
            edge["label"] = label
            edge["type"] = "conditional"
        self.edges.append(edge)

    def _connect(self, preds: Preds, dst: str) -> None:
        for src, label in preds:
            self._link(src, dst, label)

    def _register(
        self,
        name: str,
        *,
        type: str | None = None,
        literal: Any = NO_DEFAULT,
        overwrite: bool = False,
    ) -> None:
        """登记变量声明。

        - 不带 ``default`` 键就不带 —— 引擎会把 ``default: None`` 当成
          "默认值就是 None"再按类型转，``int(None)`` 直接 InputError。
        - ``overwrite=False`` 时先登记者为准：循环变量 ``i`` 会被赋值语句
          反复"声明"，不能让后来者把 ``int`` 覆盖成 ``any``。
        """
        if name in self.variables and not overwrite:
            return
        spec: dict[str, Any] = {}
        if type is not None:
            spec["type"] = type
        if literal is not NO_DEFAULT:
            spec["type"] = spec.get("type") or type(literal).__name__
            spec["default"] = literal
        if not spec:
            spec["type"] = "any"
        self.variables[name] = spec

    # ---------------- 表达式校验

    @staticmethod
    def check_expr(expr: str, line: int) -> str:
        """过一遍引擎白名单。这里不校验等于把错误推迟到执行时才炸。"""
        try:
            validate_expression(expr)
        except Exception as exc:  # noqa: BLE001 - 统一翻成带行号的 CodeReadError
            raise CodeReadError(
                f"表达式 {expr!r} 超出流程图支持范围：{exc}",
                line=line,
            ) from exc
        return expr

    @staticmethod
    def check_assign(stmt: str, line: int) -> str:
        try:
            validate_assignment(stmt)
        except Exception as exc:  # noqa: BLE001
            raise CodeReadError(f"赋值语句 {stmt!r} 超出流程图支持范围：{exc}", line=line) from exc
        return stmt

    # ---------------- 主流程

    def build(self, stmts: list[Any], params: Sequence[Param] = ()) -> FlowGraph:
        start = self._add("START", "开始", {})
        # END 的 id 先定下来（return 要提前连它），节点本身最后再入列，
        # 这样节点顺序就是阅读顺序，END 不会插在第二个位置。
        self._end_id = "end"

        preds: Preds = [(start, None)]
        for param in params:
            preds = self._emit_param(param, preds)

        exits = self._emit_block(stmts, preds)
        # 没写 return 的路径直接落到 END
        self._connect(exits, self._end_id)
        self.nodes.append(
            {"id": self._end_id, "kind": "END", "label": "结束", "params": {},
             "position": {"x": 0.0, "y": 0.0}}
        )

        payload = {
            "schema_version": "1.0",
            "domain": Domain.FLOWCHART.value,
            "name": self.name,
            "nodes": self.nodes,
            "edges": self.edges,
            "variables": self.variables,
            # source 只能是 text/sketch/canvas/manual（IR v1.0 冻结），代码转图归到 manual
            "provenance": {"source": "manual", "confidence": 1.0, "needs_review": False},
        }
        graph = parse_graph(payload)

        # 只算一次：布局本身要做 BFS，放进循环里会让大图变成 O(n²)
        positions = layered_layout(graph)
        for node in graph.nodes:
            x, y = positions.get(node.id, (0.0, 0.0))
            node.position = {"x": x, "y": y}
        return graph

    def _emit_param(self, param: Param, preds: Preds) -> Preds:
        """函数参数 → INPUT 节点：图和"生成的程序"都从这里要输入。"""
        self._register(param.name, type=param.type)
        node = self._add("INPUT", f"输入 {param.name}", {"var": param.name})
        self._connect(preds, node)
        return [(node, None)]

    def _emit_block(self, stmts: list[Any], preds: Preds) -> Preds:
        for stmt in stmts:
            if not preds:
                # 上一句已经 return（接到 END），后面的语句不可达
                logger.warning("第 %s 行起不可达，已跳过", getattr(stmt, "line", "?"))
                break
            preds = self._emit_stmt(stmt, preds)
        return preds

    def _emit_stmt(self, stmt: Any, preds: Preds) -> Preds:  # noqa: PLR0911
        if isinstance(stmt, Assign):
            return self._emit_assign(stmt, preds)
        if isinstance(stmt, Declare):
            self._register(stmt.var, type=stmt.type, literal=stmt.literal)
            return preds
        if isinstance(stmt, Input):
            # 已经在前面声明过具体类型的（`int n;` 后头 `cin >> n`）要保留那个类型：
            # 读入写法本身不带类型，不能把它覆盖成 any，否则生成的程序拿到的是字符串
            declared = self.variables.get(stmt.var, {}).get("type")
            kind = stmt.type if stmt.type not in {"", "any", None} else (declared or "any")
            self._register(stmt.var, type=kind, overwrite=True)
            node = self._add("INPUT", f"输入 {stmt.var}", {"var": stmt.var})
            self._connect(preds, node)
            return [(node, None)]
        if isinstance(stmt, Output):
            expr = self.check_expr(stmt.expr, stmt.line)
            node = self._add("OUTPUT", f"输出 {expr}", {"expr": expr})
            self._connect(preds, node)
            return [(node, None)]
        if isinstance(stmt, If):
            return self._emit_if(stmt, preds)
        if isinstance(stmt, While):
            return self._emit_while(stmt, preds)
        if isinstance(stmt, For):
            return self._emit_for(stmt, preds)
        if isinstance(stmt, Return):
            return self._emit_return(stmt, preds)
        raise CodeReadError(f"内部错误：未知语句 {type(stmt).__name__}", line=None)

    # ---------------- 各类语句

    def _emit_assign(self, stmt: Assign, preds: Preds) -> Preds:
        text = stmt.text or f"{stmt.var} = {stmt.expr}"
        source = self.check_assign(text, stmt.line)
        inferred = stmt.type
        if inferred is None and stmt.literal is not NO_DEFAULT:
            inferred = type(stmt.literal).__name__
        self._register(stmt.var, type=inferred or "any", literal=stmt.literal)
        node = self._add("PROCESS", source, {"assign": source})
        self._connect(preds, node)
        return [(node, None)]

    def _emit_if(self, stmt: If, preds: Preds) -> Preds:
        cond = self.check_expr(stmt.cond, stmt.line)
        node = self._add("CONDITION", f"{cond} ?", {"expr": cond})
        self._connect(preds, node)

        then_exits = self._emit_block(stmt.body, [(node, "True")])
        # elif 在各语言的语法树里都是"else 里再套一个 if"，这里不用特判
        else_exits = (
            self._emit_block(stmt.orelse, [(node, "False")]) if stmt.orelse else [(node, "False")]
        )
        return then_exits + else_exits

    def _emit_while(self, stmt: While, preds: Preds) -> Preds:
        cond = self.check_expr(stmt.cond, stmt.line)
        node = self._add("WHILE", cond, {"expr": cond})
        self._connect(preds, node)

        body_exits = self._emit_block(stmt.body, [(node, "True")])
        self._connect(body_exits, node)  # 循环体末尾回到判断，解释器据此再判一次
        return [(node, "False")]

    def _emit_for(self, stmt: For, preds: Preds) -> Preds:
        source = self.check_expr(stmt.range, stmt.line)
        self.variables.setdefault(stmt.var, {"type": "int"})
        node = self._add("FOR", f"for {stmt.var} in {source}", {"var": stmt.var, "range": source})
        self._connect(preds, node)

        body_exits = self._emit_block(stmt.body, [(node, "True")])
        self._connect(body_exits, node)
        return [(node, "False")]

    def _emit_return(self, stmt: Return, preds: Preds) -> Preds:
        """``return`` → 输出 + 结束。

        流程图没有"返回值"这个概念（图本身就是全部产出），所以 ``return x``
        被读成"把 x 交出去然后结束"。这是表达能力的天花板，已在文档说明。
        """
        if stmt.expr is None:
            self._connect(preds, self._end_id)
            return []
        expr = self.check_expr(stmt.expr, stmt.line)
        node = self._add("OUTPUT", f"输出 {expr}", {"expr": expr})
        self._connect(preds, node)
        self._link(node, self._end_id)
        return []
