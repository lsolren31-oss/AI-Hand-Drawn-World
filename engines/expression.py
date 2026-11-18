"""受限表达式求值器（A4）—— 手写 AST 白名单，全程不使用 ``eval``。

## 为什么不用 eval

流程图里的表达式来自 LLM 生成（B3）和手绘识别（B12），属于**不可信输入**。
``eval`` 即使把 ``__builtins__`` 清空，仍可通过 ``().__class__.__mro__[1].
__subclasses__()`` 一类属性链翻出内置函数执行任意代码。本模块的做法是：

    str → ast.parse → 逐节点白名单校验 → 自己递归求值

源码从来没有被交给 Python 解释器执行，属性访问、import、lambda、推导式、
海象运算符、f-string 等一律在"校验"阶段就报错，并且错误信息带列号。

## 支持的语言子集（必须与 B5 生成的 Python 代码保持一致）

| 类别 | 允许 |
|---|---|
| 字面量 | int / float / str / bool / None，list / tuple / dict / set |
| 变量 | 已定义的名字（不接受下划线开头的名字、不接受属性访问） |
| 算术 | ``+ - * / // % **``（幂指数 ≤ 64，整型结果 ≤ 4096 位） |
| 比较 | ``== != < <= > >= in not in`` |
| 布尔 | ``and or not``（短路，返回操作数，与 Python 一致） |
| 三元 | ``a if cond else b``（惰性求值） |
| 下标 | ``x[i]``、切片 ``x[a:b:c]`` |
| 函数调用 | abs/all/any/bool/float/int/len/max/min/range/round/sorted/str/sum |

**刻意不支持**：属性访问（`x.y`）、lambda、推导式、生成器、f-string、
`**kwargs` / `*args`、赋值表达式 `:=`、集合运算、位运算。
这些都是"LLM 有可能生成但演示用不上"的语法，宁可直接报错也不放开口子。

## 三个入口

- ``evaluate(expr, variables)``：求一个表达式的值（CONDITION / OUTPUT 用）。
- ``run_assignment(statement, variables)``：执行赋值（PROCESS 用），
  支持 ``total = 0``、``i = i + 1``、``i += 1``、以及分号分隔的多条赋值。
- ``validate_expression`` / ``validate_assignment``：**只校验不求值**（A8 逻辑诊断用），
  能在执行前把语法错、白名单外语法、未声明变量一次性报出来。
"""

from __future__ import annotations

import ast
import difflib
import keyword
import operator
from collections.abc import Iterable, Mapping
from typing import Any, Final

from engines.errors import AssignmentError, ExpressionError

# ---------------- 资源上限（防止 LLM 生成奇怪东西把进程拖死） ----------------

#: 单个表达式 / 赋值语句的最大字符数
MAX_EXPRESSION_LENGTH: Final = 2000
#: AST 节点总数上限（防止超长链式表达式）
MAX_AST_NODES: Final = 400
#: 整型运算结果的最大二进制位数（约 1233 位十进制，远超演示需要）
MAX_INT_BITS: Final = 4096
#: ``**`` 的指数上限（挡 ``2 ** 10 ** 9`` 这类内存炸弹）
MAX_POW_EXPONENT: Final = 64

#: 允许调用的内建函数（全部是纯函数，无副作用、无 IO）
SAFE_FUNCTIONS: Final[dict[str, Any]] = {
    "abs": abs,
    "all": all,
    "any": any,
    "bool": bool,
    "float": float,
    "int": int,
    "len": len,
    "max": max,
    "min": min,
    "range": range,
    "round": round,
    "sorted": sorted,
    "str": str,
    "sum": sum,
}

_FUNCTION_HINT: Final = "/".join(SAFE_FUNCTIONS)

_ALLOWED_BIN_OPS: Final[frozenset[type]] = frozenset(
    {ast.Add, ast.Sub, ast.Mult, ast.Div, ast.FloorDiv, ast.Mod, ast.Pow}
)
_ALLOWED_UNARY_OPS: Final[frozenset[type]] = frozenset({ast.UAdd, ast.USub, ast.Not})
_ALLOWED_BOOL_OPS: Final[frozenset[type]] = frozenset({ast.And, ast.Or})
_ALLOWED_CMP_OPS: Final[frozenset[type]] = frozenset(
    {ast.Eq, ast.NotEq, ast.Lt, ast.LtE, ast.Gt, ast.GtE, ast.In, ast.NotIn}
)
_ALLOWED_CONSTANT_TYPES: Final = (int, float, str, bool, type(None))

_BIN_OPS: Final[dict[type, Any]] = {
    ast.Add: operator.add,
    ast.Sub: operator.sub,
    ast.Mult: operator.mul,
    ast.Div: operator.truediv,
    ast.FloorDiv: operator.floordiv,
    ast.Mod: operator.mod,
    ast.Pow: operator.pow,
}
_UNARY_OPS: Final[dict[type, Any]] = {
    ast.UAdd: operator.pos,
    ast.USub: operator.neg,
    ast.Not: operator.not_,
}
_CMP_OPS: Final[dict[type, Any]] = {
    ast.Eq: operator.eq,
    ast.NotEq: operator.ne,
    ast.Lt: operator.lt,
    ast.LtE: operator.le,
    ast.Gt: operator.gt,
    ast.GtE: operator.ge,
    ast.In: lambda a, b: a in b,
    ast.NotIn: lambda a, b: a not in b,
}


# ==================== 对外入口 ====================


def evaluate(expression: str, variables: Mapping[str, Any]) -> Any:
    """求值一个表达式。变量从 ``variables`` 取，取不到就报错（不静默给 None）。"""
    tree = _parse(expression)
    _Checker(expression).check(tree)
    return eval_node(tree, variables, expression)


def validate_expression(expression: str, known_names: Iterable[str] | None = None) -> None:
    """只做静态校验，不求值（A8 逻辑诊断用）。不合规抛 `ExpressionError`。

    ``known_names`` 给出时，还会检查变量是否已声明——这能在执行前就抓住拼写错误。
    """
    tree = _parse(expression)
    names = frozenset(known_names) if known_names is not None else None
    _Checker(expression, known_names=names).check(tree)


def validate_assignment(
    statement: str, known_names: Iterable[str] | None = None
) -> list[str]:
    """只做静态校验，**不执行赋值**（A8 逻辑诊断用）。返回被赋值的变量名列表。

    与 ``run_assignment`` 共用同一套语法/白名单规则，但不会写入任何变量，
    因此可以安全地作用在 LLM 生成的未验证语句上。

    ``known_names`` 给出时，还会检查两件事：
    1. 右值引用的变量是否已声明（拼写错误能在执行前就抓住）；
    2. ``i += 1`` 的目标是否有初始值（引擎不允许对未定义变量做增量）。

    不合规一律抛 ``AssignmentError``（``ExpressionError`` 的子类）。
    """
    if not isinstance(statement, str):
        raise AssignmentError(f"赋值语句必须是字符串，当前是 {type(statement).__name__}")

    text = statement.strip()
    if not text:
        raise AssignmentError("赋值语句为空")
    if len(text) > MAX_EXPRESSION_LENGTH:
        raise AssignmentError(f"赋值语句过长（{len(text)} 字符 > {MAX_EXPRESSION_LENGTH}）")

    module = _parse_statements(text)
    if not module.body:
        raise AssignmentError("赋值语句里没有可执行的内容", expression=text)

    # 同一语句串里"先赋值后使用"（``a = 1; a += 1``）要算已声明，故用可变副本逐个累积
    known: set[str] | None = set(known_names) if known_names is not None else None

    targets: list[str] = []
    for stmt in module.body:
        match stmt:
            case ast.Assign():
                if len(stmt.targets) != 1 or not isinstance(stmt.targets[0], ast.Name):
                    target = ast.unparse(stmt.targets[0]) if stmt.targets else "<空>"
                    raise AssignmentError(
                        f"不支持这种赋值目标 {target!r}：只允许单个变量，"
                        "如 `total = 0`；链式赋值 / 元组解包 / 属性赋值都不支持",
                        expression=text,
                        offset=stmt.col_offset,
                    )
                name = stmt.targets[0].id
                _check_target_name(name, text, stmt)
                _Checker(text, known_names=frozenset(known) if known else None).check(
                    ast.Expression(body=stmt.value)
                )
            case ast.AugAssign():
                if not isinstance(stmt.target, ast.Name):
                    raise AssignmentError(
                        "增量赋值的目标必须是单个变量，如 `i += 1`",
                        expression=text,
                        offset=stmt.col_offset,
                    )
                if type(stmt.op) not in _ALLOWED_BIN_OPS:
                    raise AssignmentError(
                        f"不支持的增量运算符 {type(stmt.op).__name__}",
                        expression=text,
                        offset=stmt.col_offset,
                    )
                name = stmt.target.id
                _check_target_name(name, text, stmt)
                if known is not None and name not in known:
                    raise AssignmentError(
                        f"变量 {name!r} 还没有值，无法执行 `{name} += ...`；请先赋值一次",
                        expression=text,
                        offset=stmt.col_offset,
                    )
                _Checker(text, known_names=frozenset(known) if known else None).check(
                    ast.Expression(body=stmt.value)
                )
            case _:
                raise AssignmentError(
                    f"不支持的语句类型 {type(stmt).__name__}；"
                    "PROCESS 节点只执行赋值，如 `total = total + i`",
                    expression=text,
                    offset=getattr(stmt, "col_offset", None),
                )
        targets.append(name)
        if known is not None:
            known.add(name)
    return targets


def run_assignment(statement: str, variables: dict[str, Any]) -> dict[str, Any]:
    """执行赋值语句，**直接修改** ``variables``，返回本次更新的 ``{名字: 新值}``。

    支持：``a = 1``、``i = i + 1``、``i += 1``、``a = 1; b = 2``、多行赋值。
    不支持：链式赋值 ``a = b = 1``、元组解包 ``a, b = 1, 2``、属性/下标赋值
    ``obj.x = 1`` / ``arr[0] = 1``、``del``、``import`` 等任何语句——
    这些都会带"该怎么写"的提示信息报错。
    """
    if not isinstance(statement, str):
        raise AssignmentError(f"赋值语句必须是字符串，当前是 {type(statement).__name__}")

    text = statement.strip()
    if not text:
        raise AssignmentError("赋值语句为空")
    if len(text) > MAX_EXPRESSION_LENGTH:
        raise AssignmentError(f"赋值语句过长（{len(text)} 字符 > {MAX_EXPRESSION_LENGTH}）")

    module = _parse_statements(text)
    if not module.body:
        raise AssignmentError("赋值语句里没有可执行的内容", expression=text)

    updated: dict[str, Any] = {}
    for stmt in module.body:
        match stmt:
            case ast.Assign():
                updated.update(_exec_simple_assign(stmt, variables, text))
            case ast.AugAssign():
                updated.update(_exec_aug_assign(stmt, variables, text))
            case _:
                raise AssignmentError(
                    f"不支持的语句类型 {type(stmt).__name__}；"
                    "PROCESS 节点只执行赋值，如 `total = total + i`",
                    expression=text,
                    offset=getattr(stmt, "col_offset", None),
                )
    return updated


def eval_node(node: ast.AST, variables: Mapping[str, Any], expression: str = "") -> Any:
    """对**已通过白名单校验**的 AST 求值。公开是给 `run_assignment` 复用同一套逻辑。"""
    match node:
        case ast.Expression():
            return eval_node(node.body, variables, expression)

        case ast.Constant():
            return node.value

        case ast.Name():
            try:
                return variables[node.id]
            except KeyError:
                raise _name_error(node, variables, expression) from None

        case ast.BinOp():
            return _eval_binop(node, variables, expression)

        case ast.UnaryOp():
            operand = eval_node(node.operand, variables, expression)
            return _apply(_UNARY_OPS[type(node.op)], (operand,), node, expression)

        case ast.BoolOp():
            # 与 Python 一致：and/or 返回操作数本身，并且短路
            if isinstance(node.op, ast.And):
                result: Any = True
                for value_node in node.values:
                    result = eval_node(value_node, variables, expression)
                    if not result:
                        return result
                return result
            result = False
            for value_node in node.values:
                result = eval_node(value_node, variables, expression)
                if result:
                    return result
            return result

        case ast.Compare():
            left = eval_node(node.left, variables, expression)
            for op, comparator in zip(node.ops, node.comparators, strict=True):
                right = eval_node(comparator, variables, expression)
                if not _apply(_CMP_OPS[type(op)], (left, right), node, expression):
                    return False
                left = right
            return True

        case ast.IfExp():
            # 惰性：只求值被选中的分支，与 Python 一致
            branch = node.body if eval_node(node.test, variables, expression) else node.orelse
            return eval_node(branch, variables, expression)

        case ast.Call():
            return _eval_call(node, variables, expression)

        case ast.List():
            return [eval_node(item, variables, expression) for item in node.elts]

        case ast.Tuple():
            return tuple(eval_node(item, variables, expression) for item in node.elts)

        case ast.Set():
            return {eval_node(item, variables, expression) for item in node.elts}

        case ast.Dict():
            return {
                eval_node(key, variables, expression): eval_node(value, variables, expression)
                for key, value in zip(node.keys, node.values, strict=True)
            }

        case ast.Subscript():
            container = eval_node(node.value, variables, expression)
            index = _eval_slice(node.slice, variables, expression)
            try:
                return container[index]
            except (KeyError, IndexError, TypeError) as exc:
                raise _fail(
                    node,
                    expression,
                    f"下标取值失败（{type(exc).__name__}: {exc}）；"
                    "请确认下标在范围内、且容器类型支持该下标",
                ) from None

        case _:
            # 校验阶段已拦住一切非白名单节点，走到这里说明 _Checker 有漏洞
            raise _fail(node, expression, f"内部错误：未处理的节点 {type(node).__name__}")


# ==================== 解析 ====================


def _parse(expression: str) -> ast.Expression:
    """解析成表达式树，语法错误转成带列号的 `ExpressionError`。"""
    if not isinstance(expression, str):
        raise ExpressionError(f"表达式必须是字符串，当前是 {type(expression).__name__}")
    text = expression.strip()
    if not text:
        raise ExpressionError("表达式为空")
    if len(text) > MAX_EXPRESSION_LENGTH:
        raise ExpressionError(
            f"表达式过长（{len(text)} 字符 > {MAX_EXPRESSION_LENGTH}）", expression=text
        )
    try:
        return ast.parse(text, mode="eval")
    except SyntaxError as exc:
        raise ExpressionError(
            f"语法错误（{exc.msg}）",
            expression=text,
            offset=(exc.offset - 1) if exc.offset else None,
        ) from None


def _parse_statements(text: str) -> ast.Module:
    """解析成语句块（``run_assignment`` 用）。"""
    try:
        return ast.parse(text, mode="exec")
    except SyntaxError as exc:
        raise AssignmentError(
            f"语法错误（{exc.msg}）",
            expression=text,
            offset=(exc.offset - 1) if exc.offset else None,
        ) from None


# ==================== 白名单校验 ====================


class _Checker(ast.NodeVisitor):
    """逐个节点确认"在白名单内"。任何未显式支持的节点都会报错。

    实现要点：**不调用 `generic_visit`**，而是每种允许的节点自己决定访问哪些子节点。
    这样运算符节点（`ast.Add` 等）只在父节点里比对类型，不会被当成语法错误。
    """

    def __init__(self, expression: str, *, known_names: frozenset[str] | None = None) -> None:
        self.expression = expression
        self.known_names = known_names
        self._count = 0

    def check(self, tree: ast.AST) -> None:
        self.visit(tree)

    def generic_visit(self, node: ast.AST) -> None:
        name = type(node).__name__
        raise _fail(
            node,
            self.expression,
            f"不支持 {name} 语法。表达式仅允许算术 / 比较 / 布尔 / 三元 / 下标 / "
            f"列表字面量与 {_FUNCTION_HINT} 函数调用",
        )

    # ---- 叶子 ----

    def visit_Expression(self, node: ast.Expression) -> None:
        self._tick(node)
        self.visit(node.body)

    def visit_Constant(self, node: ast.Constant) -> None:
        self._tick(node)
        if not isinstance(node.value, _ALLOWED_CONSTANT_TYPES):
            raise _fail(
                node, self.expression, f"不支持的字面量类型 {type(node.value).__name__}"
            )

    def visit_Name(self, node: ast.Name) -> None:
        self._tick(node)
        if not isinstance(node.ctx, ast.Load):
            raise _fail(node, self.expression, "这里只能读取变量，不能赋值")
        if node.id.startswith("_"):
            raise _fail(
                node,
                self.expression,
                f"变量名 {node.id!r} 以下划线开头，引擎内部变量不可在表达式中使用",
            )
        if self.known_names is not None and node.id not in self.known_names:
            self._unknown_name(node)

    # ---- 运算 ----

    def visit_BinOp(self, node: ast.BinOp) -> None:
        self._tick(node)
        if type(node.op) not in _ALLOWED_BIN_OPS:
            raise _fail(node, self.expression, f"不支持的运算符 {type(node.op).__name__}")
        self.visit(node.left)
        self.visit(node.right)

    def visit_UnaryOp(self, node: ast.UnaryOp) -> None:
        self._tick(node)
        if type(node.op) not in _ALLOWED_UNARY_OPS:
            raise _fail(node, self.expression, f"不支持的运算符 {type(node.op).__name__}")
        self.visit(node.operand)

    def visit_BoolOp(self, node: ast.BoolOp) -> None:
        self._tick(node)
        if type(node.op) not in _ALLOWED_BOOL_OPS:
            raise _fail(node, self.expression, f"不支持的布尔运算符 {type(node.op).__name__}")
        for value in node.values:
            self.visit(value)

    def visit_Compare(self, node: ast.Compare) -> None:
        self._tick(node)
        for op in node.ops:
            if type(op) not in _ALLOWED_CMP_OPS:
                raise _fail(node, self.expression, f"不支持的比较运算符 {type(op).__name__}")
        self.visit(node.left)
        for comparator in node.comparators:
            self.visit(comparator)

    def visit_IfExp(self, node: ast.IfExp) -> None:
        self._tick(node)
        self.visit(node.test)
        self.visit(node.body)
        self.visit(node.orelse)

    # ---- 调用 ----

    def visit_Call(self, node: ast.Call) -> None:
        self._tick(node)
        if not isinstance(node.func, ast.Name):
            raise _fail(
                node,
                self.expression,
                "只允许直接调用内置函数，不支持方法调用或函数表达式"
                f"（可用：{_FUNCTION_HINT}）",
            )
        func_name = node.func.id
        if func_name not in SAFE_FUNCTIONS:
            suggestion = difflib.get_close_matches(func_name, list(SAFE_FUNCTIONS), n=1)
            hint = f"，是否想用 {suggestion[0]!r}？" if suggestion else ""
            raise _fail(
                node,
                self.expression,
                f"不允许调用 {func_name!r}{hint}（可用：{_FUNCTION_HINT}）",
            )
        if node.keywords:
            raise _fail(node, self.expression, "函数调用不支持关键字参数")
        for arg in node.args:
            if isinstance(arg, ast.Starred):
                raise _fail(node, self.expression, "函数调用不支持 *args 展开")
            self.visit(arg)

    # ---- 容器与下标 ----

    def visit_List(self, node: ast.List) -> None:
        self._tick(node)
        for item in node.elts:
            self.visit(item)

    def visit_Tuple(self, node: ast.Tuple) -> None:
        self._tick(node)
        for item in node.elts:
            self.visit(item)

    def visit_Set(self, node: ast.Set) -> None:
        self._tick(node)
        for item in node.elts:
            self.visit(item)

    def visit_Dict(self, node: ast.Dict) -> None:
        self._tick(node)
        for key, value in zip(node.keys, node.values, strict=True):
            if key is None:
                raise _fail(node, self.expression, "不支持字典解包（**）")
            self.visit(key)
            self.visit(value)

    def visit_Subscript(self, node: ast.Subscript) -> None:
        self._tick(node)
        self.visit(node.value)
        self._visit_slice(node.slice)

    # ---- 内部 ----

    def _visit_slice(self, node: ast.AST) -> None:
        """下标部分：普通表达式 / 切片 / 多维下标组成的元组。"""
        if isinstance(node, ast.Slice):
            for part in (node.lower, node.upper, node.step):
                if part is not None:
                    self.visit(part)
        elif isinstance(node, ast.Tuple):
            self._tick(node)
            for item in node.elts:
                self._visit_slice(item)
        else:
            self.visit(node)

    def _tick(self, node: ast.AST) -> None:
        self._count += 1
        if self._count > MAX_AST_NODES:
            raise _fail(node, self.expression, f"表达式过于复杂（节点数 > {MAX_AST_NODES}）")

    def _unknown_name(self, node: ast.Name) -> None:
        assert self.known_names is not None
        suggestion = difflib.get_close_matches(node.id, sorted(self.known_names), n=1)
        hint = f"，是否想用 {suggestion[0]!r}？" if suggestion else ""
        known = "、".join(sorted(self.known_names)) or "<无>"
        raise _fail(
            node,
            self.expression,
            f"变量 {node.id!r} 未声明{hint}（已声明：{known}）",
        )


# ==================== 求值细节 ====================


def _eval_binop(node: ast.BinOp, variables: Mapping[str, Any], expression: str) -> Any:
    """二元运算。幂运算与整型溢出单独设防，其余直接映射到 operator。"""
    left = eval_node(node.left, variables, expression)
    right = eval_node(node.right, variables, expression)

    if isinstance(node.op, ast.Pow):
        if isinstance(right, int) and abs(right) > MAX_POW_EXPONENT:
            raise _fail(
                node,
                expression,
                f"幂指数 {right} 过大（上限 {MAX_POW_EXPONENT}），请改写算法",
            )

    result = _apply(_BIN_OPS[type(node.op)], (left, right), node, expression)

    if isinstance(result, int) and not isinstance(result, bool):
        if result.bit_length() > MAX_INT_BITS:
            raise _fail(
                node, expression, f"整数结果过大（超过 {MAX_INT_BITS} 位），请检查算法"
            )
    return result


def _eval_call(node: ast.Call, variables: Mapping[str, Any], expression: str) -> Any:
    """调用白名单函数。校验阶段已确认 func 是合法名字，这里只做求值与错误包装。"""
    assert isinstance(node.func, ast.Name)  # 校验阶段已保证
    func = SAFE_FUNCTIONS[node.func.id]
    args = [eval_node(arg, variables, expression) for arg in node.args]
    try:
        return func(*args)
    except (TypeError, ValueError, ZeroDivisionError) as exc:
        raise _fail(
            node,
            expression,
            f"{node.func.id}() 调用失败（{type(exc).__name__}: {exc}）",
        ) from None


def _eval_slice(node: ast.AST, variables: Mapping[str, Any], expression: str) -> Any:
    """把下标 AST 求值成 Python 的 int / slice / tuple。"""
    if isinstance(node, ast.Slice):
        return slice(
            *(
                eval_node(part, variables, expression) if part is not None else None
                for part in (node.lower, node.upper, node.step)
            )
        )
    if isinstance(node, ast.Tuple):
        return tuple(_eval_slice(item, variables, expression) for item in node.elts)
    return eval_node(node, variables, expression)


def _apply(func: Any, args: tuple[Any, ...], node: ast.AST, expression: str) -> Any:
    """执行运算符并统一包装异常（类型不匹配、除零是最常见的两类）。"""
    try:
        return func(*args)
    except ZeroDivisionError:
        raise _fail(node, expression, "除数为零") from None
    except TypeError as exc:
        raise _fail(
            node, expression, f"类型不匹配（{exc}）；请检查参与运算的变量类型"
        ) from None


def _exec_simple_assign(
    stmt: ast.Assign, variables: dict[str, Any], text: str
) -> dict[str, Any]:
    """``a = <expr>``：只允许单目标、目标必须是普通变量名。"""
    if len(stmt.targets) != 1 or not isinstance(stmt.targets[0], ast.Name):
        target = ast.unparse(stmt.targets[0]) if stmt.targets else "<空>"
        raise AssignmentError(
            f"不支持这种赋值目标 {target!r}：只允许单个变量，"
            "如 `total = 0`；链式赋值 / 元组解包 / 属性赋值都不支持",
            expression=text,
            offset=stmt.col_offset,
        )
    name = stmt.targets[0].id
    _check_target_name(name, text, stmt)
    value = _eval_checked(stmt.value, variables, text)
    variables[name] = value
    return {name: value}


def _exec_aug_assign(
    stmt: ast.AugAssign, variables: dict[str, Any], text: str
) -> dict[str, Any]:
    """``i += 1`` 这类增量赋值。"""
    if not isinstance(stmt.target, ast.Name):
        raise AssignmentError(
            "增量赋值的目标必须是单个变量，如 `i += 1`",
            expression=text,
            offset=stmt.col_offset,
        )
    if type(stmt.op) not in _ALLOWED_BIN_OPS:
        raise AssignmentError(
            f"不支持的增量运算符 {type(stmt.op).__name__}",
            expression=text,
            offset=stmt.col_offset,
        )
    name = stmt.target.id
    _check_target_name(name, text, stmt)
    if name not in variables:
        raise AssignmentError(
            f"变量 {name!r} 还没有值，无法执行 `{name} += ...`；请先赋值一次",
            expression=text,
            offset=stmt.col_offset,
        )
    current = variables[name]
    delta = _eval_checked(stmt.value, variables, text)
    result = _apply(_BIN_OPS[type(stmt.op)], (current, delta), stmt, text)
    variables[name] = result
    return {name: result}


def _eval_checked(node: ast.AST, variables: dict[str, Any], text: str) -> Any:
    """对语句内部的子表达式做"校验 + 求值"。"""
    _Checker(text).check(ast.Expression(body=node))
    return eval_node(node, variables, text)


def _check_target_name(name: str, text: str, stmt: ast.AST) -> None:
    """赋值目标名不能是内部保留名（下划线开头）或 Python 关键字。"""
    if name.startswith("_"):
        raise AssignmentError(
            f"变量名 {name!r} 以下划线开头，属于引擎内部命名空间，请换一个名字",
            expression=text,
            offset=getattr(stmt, "col_offset", None),
        )
    if keyword.iskeyword(name):
        raise AssignmentError(
            f"{name!r} 是 Python 关键字，不能作为变量名",
            expression=text,
            offset=getattr(stmt, "col_offset", None),
        )


def _fail(node: ast.AST, expression: str, message: str) -> ExpressionError:
    """构造带列号的错误对象（调用处统一 ``raise _fail(...)``）。"""
    return ExpressionError(
        message, expression=expression, offset=getattr(node, "col_offset", None)
    )


def _name_error(
    node: ast.Name, variables: Mapping[str, Any], expression: str
) -> ExpressionError:
    """变量未定义：附带"是不是想用 XX"的提示，LLM 拼错时能自救。"""
    suggestion = difflib.get_close_matches(node.id, sorted(map(str, variables)), n=1)
    hint = f"，是否想用 {suggestion[0]!r}？" if suggestion else ""
    available = "、".join(sorted(map(str, variables))) or "<无>"
    return _fail(node, expression, f"变量 {node.id!r} 未定义{hint}（当前可用：{available}）")


__all__ = [
    "MAX_EXPRESSION_LENGTH",
    "SAFE_FUNCTIONS",
    "eval_node",
    "evaluate",
    "run_assignment",
    "validate_assignment",
    "validate_expression",
]
