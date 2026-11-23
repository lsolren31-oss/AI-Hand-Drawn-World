"""Python 源码 → FlowGraph（B14，ast 解析，零新依赖）。

这是"手绘 / 文字 → 图"的**反方向**：把已经写好的 Python 代码还原成一张流程图，
好让同一套 IR 继续走执行回放、逻辑诊断、代码生成这三条链路。

## 为什么只做"教学子集"

流程图 IR 能表达的是**控制流骨架**：顺序、判断、循环、输入输出。它没有对象、
没有模块、没有异常传播。所以本模块只认下面这张表，其余一律报错：

| Python | IR 节点 |
|---|---|
| `x = 表达式` / `x += 1` / `x: int = 0` | `PROCESS`（`params.assign`） |
| `if / elif / else` | `CONDITION`，两条出边 `True` / `False`（`elif` 就是嵌套的 `if`） |
| `while 条件` | `WHILE`，`True` 进循环体、体末回边 |
| `for i in range(...)` | `FOR`（`params.var` + `params.range`） |
| `print(值)` / `return 值` | `OUTPUT`（`return` 额外连一条到 `END`） |
| `x = input(...)` / `x = int(input(...))` | `INPUT`（`params.var`） |
| `pass` | 跳过 |

**刻意不支持**：`break` / `continue`（IR 里没有"跳转"），`try` / `with` / `raise` /
`assert` / `del` / `global` / `nonlocal`，类、装饰器、生成器、`match`。
表达式层面还受 `engines.expression` 的白名单约束（没有属性访问 `x.y`、没有
f-string、没有推导式、只能调用十几个纯函数），越界同样报错并指到行号。

**为什么不"猜着画"**：一张看起来完整、语义却错的图，比一句"第 7 行不支持"危险得多——
用户会拿着它去执行、去演示。草图识别可以靠 `needs_review` 提示复核，
代码转图不该有这个问题：源码是精确的，读不懂就说明真读不懂。

## 已知取舍

- `return` 在流程图里没有对应语义，被降级成"输出 + 结束"。所以
  `def f(n): return n * 2` 转出来的末尾是 `输出 n * 2`，再生成代码会变成 `print`。
  这是流程图的表达边界，不是 bug。
- `Provenance.source` 是 D1 冻结的 `Literal["text","sketch","canvas","manual"]`，
  没有 `code` 取值，这里复用 `manual`（"人手提供的结构"）。等 IR v2 再加。
"""

from __future__ import annotations

import ast
import logging
import textwrap
from typing import Any

from engines.expression import validate_assignment, validate_expression
from ir import Domain, FlowGraph, parse_graph
from ir.layout import layered_layout

logger = logging.getLogger("inputs.code_reader")

__all__ = ["CodeReadError", "to_graph"]

#: 允许 `x = int(input())` 这层包装的类型转换函数
_INPUT_WRAPPERS = frozenset({"int", "float", "str", "bool"})

#: 报错时给用户看的关键字。直接打 ``Try`` / ``FunctionDef`` 这种 AST 类名，
#: 等于把内部实现扔到用户脸上——他手里写的是 `try:`，不是 `Try`。
_STMT_NAMES: dict[type, str] = {
    ast.Break: "break",
    ast.Continue: "continue",
    ast.Try: "try/except",
    ast.TryStar: "try/except*",
    ast.With: "with",
    ast.AsyncWith: "async with",
    ast.AsyncFor: "async for",
    ast.AsyncFunctionDef: "async def",
    ast.Raise: "raise",
    ast.Assert: "assert",
    ast.Delete: "del",
    ast.Global: "global",
    ast.Nonlocal: "nonlocal",
    ast.Match: "match",
    ast.FunctionDef: "函数内定义函数（def）",
    ast.ClassDef: "类定义（class）",
    ast.Import: "import",
    ast.ImportFrom: "from ... import",
}


class CodeReadError(Exception):
    """代码转图失败。

    必须带行号：用户手里有一份能跑的代码，报错却指不到位置等于没说。
    构造函数直接拼进 message，界面无需再格式化。
    """

    def __init__(self, message: str, *, line: int | None = None) -> None:
        self.line = line
        self.reason = message
        super().__init__(f"第 {line} 行：{message}" if line else message)


def to_graph(source: str, domain: Domain = Domain.FLOWCHART) -> FlowGraph:
    """源码 → ``FlowGraph``（结构已校验、位置已排版）。

    只在 ``flowchart`` 域工作：工作流是任务编排（并行 / 人工审批 / 重试），
    普通 Python 代码里推不出这些语义，硬转会造出一张只有顺序边的假工作流。
    """
    if domain is not Domain.FLOWCHART:
        raise CodeReadError(
            "代码转流程图只支持「流程图」输出类型。"
            "工作流是任务编排（并行、人工审批、重试），普通代码里没有这些语义。"
        )
    if not (source or "").strip():
        raise CodeReadError("没有可转换的代码：先粘贴一段 Python。")

    # 从编辑器里复制出来的片段常带整体缩进，ast.parse 会直接报 IndentationError
    code = textwrap.dedent(source).strip("\n")
    try:
        module = ast.parse(code)
    except SyntaxError as exc:
        raise CodeReadError(f"语法错误：{exc.msg}", line=exc.lineno) from exc

    stmts, params, entry_name = _pick_entry(module)
    if not stmts:
        raise CodeReadError("这段代码里没有可转换的语句（只有 import / 函数定义？）")

    builder = _Builder(entry_name)
    return builder.build(stmts, params)


# ---------------------------------------------------------------- 入口选择


def _pick_entry(module: ast.Module) -> tuple[list[ast.stmt], list[ast.arg], str]:
    """决定"从哪开始转"：main 保护块 > 唯一的函数 > 模块顶层。

    这个优先级对应真实用法：别人发来一个脚本，要么有 ``if __name__ == "__main__"``
    交代入口，要么整体就是一个函数；两者都没有时才按顶层语句转。
    """
    for stmt in module.body:
        if _is_main_guard(stmt):
            return list(stmt.body), [], "main 块"

    funcs = [s for s in module.body if isinstance(s, ast.FunctionDef)]
    if len(funcs) == 1:
        fn = funcs[0]
        return list(fn.body), list(fn.args.args), fn.name

    # 顶层：跳过 import / 函数 / 类定义，其余按顺序转
    kept = [
        s
        for s in module.body
        if not isinstance(s, (ast.Import, ast.ImportFrom, ast.FunctionDef, ast.AsyncFunctionDef,
                              ast.ClassDef))
    ]
    name = "顶层语句" if funcs else "代码转流程图"
    return kept, [], name


def _is_main_guard(stmt: ast.stmt) -> bool:
    if not isinstance(stmt, ast.If):
        return False
    test = stmt.test
    return (
        isinstance(test, ast.Compare)
        and isinstance(test.left, ast.Name)
        and test.left.id == "__name__"
        and len(test.comparators) == 1
        and isinstance(test.comparators[0], ast.Constant)
        and test.comparators[0].value == "__main__"
    )


# ---------------------------------------------------------------- 构建器


class _Builder:
    """把语句列表铺成节点与边。

    核心是一个"前驱集合"的传递：``_emit_block`` 从上一步的出口接着往下接，
    返回本段的出口。判断 / 循环因此天然支持嵌套——它们只是把出口拆成两路或多路。
    """

    def __init__(self, entry_name: str) -> None:
        self.name = entry_name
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

    def _connect(self, preds: list[tuple[str, str | None]], dst: str) -> None:
        for src, label in preds:
            self._link(src, dst, label)

    def _declare(self, name: str, value: ast.expr | None) -> None:
        """补一条变量声明。类型能推就推，推不出就 ``any``。

        只有"源码里确实写死了字面量"才给 default：引擎会把 default 当初始值，
        凭空塞一个 None 进去会让 ``x = x + 1`` 这类语句在第一次执行前就撞类型错。
        """
        if name in self.variables:
            return
        if isinstance(value, ast.Constant) and value.value is not None:
            self.variables[name] = {"type": type(value.value).__name__, "default": value.value}
        else:
            self.variables[name] = {"type": "any"}

    # ---------------- 表达式校验

    @staticmethod
    def _check_expr(expr: str, line: int) -> str:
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
    def _check_assign(stmt: str, line: int) -> str:
        try:
            validate_assignment(stmt)
        except Exception as exc:  # noqa: BLE001
            raise CodeReadError(f"赋值语句 {stmt!r} 超出流程图支持范围：{exc}", line=line) from exc
        return stmt

    # ---------------- 主流程

    def build(self, stmts: list[ast.stmt], params: list[ast.arg]) -> FlowGraph:
        start = self._add("START", "开始", {})
        # END 的 id 先定下来（return 要提前连它），节点本身最后再入列，
        # 这样节点顺序就是阅读顺序，END 不会插在第二个位置。
        self._end_id = "end"

        preds: list[tuple[str, str | None]] = [(start, None)]
        for arg in params:
            preds = self._emit_param(arg, preds)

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

    def _emit_param(
        self, arg: ast.arg, preds: list[tuple[str, str | None]]
    ) -> list[tuple[str, str | None]]:
        """函数参数 → INPUT 节点：图和"生成的程序"都从这里要输入。"""
        name = arg.arg
        # 不写 default：引擎会把 "default: None" 当成"默认值就是 None"再按类型转，
        # int(None) 直接 InputError。没有默认值就不该有这个键（见 engines/context.py）。
        self.variables[name] = {"type": ast.unparse(arg.annotation) if arg.annotation else "any"}
        node = self._add("INPUT", f"输入 {name}", {"var": name})
        self._connect(preds, node)
        return [(node, None)]

    def _emit_block(
        self, stmts: list[ast.stmt], preds: list[tuple[str, str | None]]
    ) -> list[tuple[str, str | None]]:
        for stmt in stmts:
            if not preds:
                # 上一句已经 return（接到 END），后面的语句不可达
                logger.warning("第 %s 行起不可达，已跳过", stmt.lineno)
                break
            preds = self._emit_stmt(stmt, preds)
        return preds

    def _emit_stmt(
        self, stmt: ast.stmt, preds: list[tuple[str, str | None]]
    ) -> list[tuple[str, str | None]]:
        if isinstance(stmt, ast.Assign):
            return self._emit_assign(stmt, preds)
        if isinstance(stmt, ast.AnnAssign):
            return self._emit_ann_assign(stmt, preds)
        if isinstance(stmt, ast.AugAssign):
            return self._emit_aug_assign(stmt, preds)
        if isinstance(stmt, ast.If):
            return self._emit_if(stmt, preds)
        if isinstance(stmt, ast.While):
            return self._emit_while(stmt, preds)
        if isinstance(stmt, ast.For):
            return self._emit_for(stmt, preds)
        if isinstance(stmt, ast.Return):
            return self._emit_return(stmt, preds)
        if isinstance(stmt, ast.Expr):
            return self._emit_expr_stmt(stmt, preds)
        if isinstance(stmt, ast.Pass):
            return preds
        name = _STMT_NAMES.get(type(stmt), type(stmt).__name__)
        raise CodeReadError(
            f"不支持 {name}：流程图只表达顺序 / 判断 / 循环 / 输入输出。",
            line=stmt.lineno,
        )

    # ---------------- 各类语句

    def _emit_assign(
        self, stmt: ast.Assign, preds: list[tuple[str, str | None]]
    ) -> list[tuple[str, str | None]]:
        if len(stmt.targets) != 1:
            raise CodeReadError(
                "一次给多个变量赋值（a = b = 1）无法画成一步，请拆成两条", line=stmt.lineno
            )
        target = stmt.targets[0]
        if not isinstance(target, ast.Name):
            raise CodeReadError(
                "只支持给单个名字赋值；下标 / 属性 / 解包（a[0] = 、a.b = 、a, b = ）不支持",
                line=stmt.lineno,
            )

        if (input_type := _input_type(stmt.value)) is not None:
            # 类型必须从 `int(input())` 的包装函数带出来：丢了它，生成的程序会把
            # 命令行参数当字符串，`i <= n` 立刻 TypeError。
            # 同样不写 default —— 没有默认值就该让 INPUT 节点去要（见 _emit_param）。
            self.variables[target.id] = {"type": input_type}
            node = self._add("INPUT", f"输入 {target.id}", {"var": target.id})
        else:
            source = self._check_assign(ast.unparse(stmt), stmt.lineno)
            self._declare(target.id, stmt.value)
            node = self._add("PROCESS", source, {"assign": source})
        self._connect(preds, node)
        return [(node, None)]

    def _emit_ann_assign(
        self, stmt: ast.AnnAssign, preds: list[tuple[str, str | None]]
    ) -> list[tuple[str, str | None]]:
        if stmt.value is None or not isinstance(stmt.target, ast.Name):
            raise CodeReadError("只支持 `x: 类型 = 值` 形式的带注解赋值", line=stmt.lineno)
        name = stmt.target.id
        # 注解对流程图无意义，剥掉再交给引擎（`x: int = 0` 过不了赋值白名单）
        source = self._check_assign(f"{name} = {ast.unparse(stmt.value)}", stmt.lineno)
        self._declare(name, stmt.value)
        node = self._add("PROCESS", source, {"assign": source})
        self._connect(preds, node)
        return [(node, None)]

    def _emit_aug_assign(
        self, stmt: ast.AugAssign, preds: list[tuple[str, str | None]]
    ) -> list[tuple[str, str | None]]:
        if not isinstance(stmt.target, ast.Name):
            raise CodeReadError("增强赋值只支持单个变量（i += 1）", line=stmt.lineno)
        source = self._check_assign(ast.unparse(stmt), stmt.lineno)
        node = self._add("PROCESS", source, {"assign": source})
        self._connect(preds, node)
        return [(node, None)]

    def _emit_if(
        self, stmt: ast.If, preds: list[tuple[str, str | None]]
    ) -> list[tuple[str, str | None]]:
        cond = self._check_expr(ast.unparse(stmt.test), stmt.lineno)
        node = self._add("CONDITION", f"{cond} ?", {"expr": cond})
        self._connect(preds, node)

        then_exits = self._emit_block(stmt.body, [(node, "True")])
        # elif 在 AST 里就是 orelse 里的另一个 If，递归即可展开，不需要特判
        else_exits = (
            self._emit_block(stmt.orelse, [(node, "False")])
            if stmt.orelse
            else [(node, "False")]
        )
        return then_exits + else_exits

    def _emit_while(
        self, stmt: ast.While, preds: list[tuple[str, str | None]]
    ) -> list[tuple[str, str | None]]:
        if stmt.orelse:
            raise CodeReadError("while ... else 的语义在流程图里没有对应结构", line=stmt.lineno)
        cond = self._check_expr(ast.unparse(stmt.test), stmt.lineno)
        node = self._add("WHILE", cond, {"expr": cond})
        self._connect(preds, node)

        body_exits = self._emit_block(stmt.body, [(node, "True")])
        self._connect(body_exits, node)  # 循环体末尾回到判断，解释器据此再判一次
        return [(node, "False")]

    def _emit_for(
        self, stmt: ast.For, preds: list[tuple[str, str | None]]
    ) -> list[tuple[str, str | None]]:
        if not isinstance(stmt.target, ast.Name):
            raise CodeReadError("for 只支持单个循环变量（for i in range(...)）", line=stmt.lineno)
        if not (
            isinstance(stmt.iter, ast.Call)
            and isinstance(stmt.iter.func, ast.Name)
            and stmt.iter.func.id == "range"
        ):
            raise CodeReadError(
                "for 只支持 range(...) 迭代；遍历列表 / 字典请改写成下标循环", line=stmt.lineno
            )
        source = self._check_expr(ast.unparse(stmt.iter), stmt.lineno)
        var = stmt.target.id
        self.variables.setdefault(var, {"type": "int"})
        node = self._add("FOR", f"for {var} in {source}", {"var": var, "range": source})
        self._connect(preds, node)

        body_exits = self._emit_block(stmt.body, [(node, "True")])
        self._connect(body_exits, node)
        return [(node, "False")]

    def _emit_return(
        self, stmt: ast.Return, preds: list[tuple[str, str | None]]
    ) -> list[tuple[str, str | None]]:
        """``return`` → 输出 + 结束。

        流程图没有"返回值"这个概念（图本身就是全部产出），所以 ``return x``
        被读成"把 x 交出去然后结束"。这是表达能力的天花板，已在模块 docstring 说明。
        """
        if stmt.value is None:
            self._connect(preds, self._end_id)
            return []
        expr = self._check_expr(ast.unparse(stmt.value), stmt.lineno)
        node = self._add("OUTPUT", f"输出 {expr}", {"expr": expr})
        self._connect(preds, node)
        self._link(node, self._end_id)
        return []

    def _emit_expr_stmt(
        self, stmt: ast.Expr, preds: list[tuple[str, str | None]]
    ) -> list[tuple[str, str | None]]:
        call = stmt.value
        if not (isinstance(call, ast.Call) and isinstance(call.func, ast.Name)):
            raise CodeReadError(
                "单独一行的表达式没有效果，无法画成节点（只有 print(...) 可以）", line=stmt.lineno
            )
        if call.func.id != "print":
            raise CodeReadError(
                f"函数调用 {call.func.id}(...) 不支持：流程图只能表达 print 输出，"
                "其余调用没有副作用语义",
                line=stmt.lineno,
            )
        if len(call.args) != 1 or call.keywords:
            raise CodeReadError("print 只支持一个值、不支持关键字参数", line=stmt.lineno)
        expr = self._check_expr(ast.unparse(call.args[0]), stmt.lineno)
        node = self._add("OUTPUT", f"输出 {expr}", {"expr": expr})
        self._connect(preds, node)
        return [(node, None)]


def _input_type(value: ast.expr) -> str | None:
    """``input(...)`` / ``int(input(...))`` 这类读输入的写法 → 变量类型。

    返回 ``None`` 表示这不是输入调用。纯 ``input()`` 得到的是字符串，标 ``str``；
    带 ``int`` / ``float`` 包装的按包装函数标，生成的程序据此转换命令行参数。
    """
    if not isinstance(value, ast.Call) or not isinstance(value.func, ast.Name):
        return None
    if value.func.id == "input":
        return "str"
    inner = value.args[0] if len(value.args) == 1 else None
    if (
        value.func.id in _INPUT_WRAPPERS
        and isinstance(inner, ast.Call)
        and isinstance(inner.func, ast.Name)
        and inner.func.id == "input"
    ):
        return value.func.id
    return None
