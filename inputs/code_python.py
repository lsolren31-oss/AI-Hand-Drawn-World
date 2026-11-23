"""Python 源码 → 中间语句（``code_stmt``），用标准库 ``ast``，零依赖。

## 为什么只做"教学子集"

流程图 IR 能表达的是**控制流骨架**：顺序、判断、循环、输入输出。它没有对象、
没有模块、没有异常传播。所以这里只认下面这张表，其余一律报错：

| Python | 中间语句 |
|---|---|
| `x = 表达式` | `Assign` |
| `x += 1` | `Assign`（原样保留整句） |
| `x: int = 0` | `Assign`（注解对流程图无意义，剥掉） |
| `if / elif / else` | `If`（`elif` 就是嵌套的 `If`） |
| `while 条件` | `While` |
| `for i in range(...)` | `For` |
| `print(值)` / `return 值` | `Output` / `Return` |
| `x = input(...)` / `x = int(input(...))` | `Input` |
| `pass` | 不产节点 |

**刻意不支持**：`break` / `continue`（IR 里没有"跳转"），`try` / `with` / `raise` /
`assert` / `del` / `global` / `nonlocal`，类、装饰器、生成器、`match`。
表达式层面还受 `engines.expression` 的白名单约束，越界同样报错并指到行号。

## 入口选择

`if __name__ == "__main__"` 块 > 唯一的函数 > 模块顶层。这对应真实用法：
别人发来一个脚本，要么有 main 保护块交代入口，要么整体就是一个函数。
"""

from __future__ import annotations

import ast
import textwrap

from inputs.code_build import CodeReadError
from inputs.code_stmt import (
    NO_DEFAULT,
    Assign,
    For,
    If,
    Input,
    Output,
    Param,
    Return,
    While,
)

__all__ = ["parse"]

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


def parse(source: str) -> tuple[list[object], list[Param], str]:
    """源码 → (语句列表, 入口参数, 图名)。"""
    # 从编辑器里复制出来的片段常带整体缩进，ast.parse 会直接报 IndentationError
    code = textwrap.dedent(source).strip("\n")
    try:
        module = ast.parse(code)
    except SyntaxError as exc:
        raise CodeReadError(f"语法错误：{exc.msg}", line=exc.lineno) from exc

    stmts, args, name = _pick_entry(module)
    if not stmts:
        raise CodeReadError("这段代码里没有可转换的语句（只有 import / 函数定义？）")
    return _to_stmts(stmts), [Param(a.arg, _annotation(a)) for a in args], name


def _annotation(arg: ast.arg) -> str:
    return ast.unparse(arg.annotation) if arg.annotation else "any"


# ---------------------------------------------------------------- 入口选择


def _pick_entry(module: ast.Module) -> tuple[list[ast.stmt], list[ast.arg], str]:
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


# ---------------------------------------------------------------- 语句转换


def _to_stmts(body: list[ast.stmt]) -> list[object]:
    out: list[object] = []
    for stmt in body:
        converted = _to_stmt(stmt)
        if isinstance(converted, list):
            out.extend(converted)
        elif converted is not None:
            out.append(converted)
    return out


def _to_stmt(stmt: ast.stmt) -> object | list[object] | None:  # noqa: PLR0911
    if isinstance(stmt, ast.Assign):
        return _assign(stmt)
    if isinstance(stmt, ast.AnnAssign):
        return _ann_assign(stmt)
    if isinstance(stmt, ast.AugAssign):
        return _aug_assign(stmt)
    if isinstance(stmt, ast.If):
        return If(
            cond=ast.unparse(stmt.test),
            body=_to_stmts(stmt.body),
            orelse=_to_stmts(stmt.orelse),
            line=stmt.lineno,
        )
    if isinstance(stmt, ast.While):
        if stmt.orelse:
            raise CodeReadError("while ... else 的语义在流程图里没有对应结构", line=stmt.lineno)
        return While(cond=ast.unparse(stmt.test), body=_to_stmts(stmt.body), line=stmt.lineno)
    if isinstance(stmt, ast.For):
        return _for(stmt)
    if isinstance(stmt, ast.Return):
        return Return(
            expr=ast.unparse(stmt.value) if stmt.value is not None else None,
            line=stmt.lineno,
        )
    if isinstance(stmt, ast.Expr):
        return _expr_stmt(stmt)
    if isinstance(stmt, ast.Pass):
        return None
    name = _STMT_NAMES.get(type(stmt), type(stmt).__name__)
    raise CodeReadError(
        f"不支持 {name}：流程图只表达顺序 / 判断 / 循环 / 输入输出。",
        line=stmt.lineno,
    )


def _literal(value: ast.expr) -> object:
    """右边是字面量就返回它，否则 ``NO_DEFAULT``。

    字面量直接当变量默认值写进 IR：引擎会把 default 当初始值，
    `n = 0` 这种写法因此不必再靠 INPUT 节点或外部传参。
    """
    if isinstance(value, ast.Constant) and value.value is not None:
        return value.value
    return NO_DEFAULT


def _assign(stmt: ast.Assign) -> object:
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
        return Input(var=target.id, type=input_type, line=stmt.lineno)

    literal = _literal(stmt.value)
    return Assign(var=target.id, expr=ast.unparse(stmt.value), line=stmt.lineno, literal=literal)


def _ann_assign(stmt: ast.AnnAssign) -> object:
    if stmt.value is None or not isinstance(stmt.target, ast.Name):
        raise CodeReadError("只支持 `x: 类型 = 值` 形式的带注解赋值", line=stmt.lineno)
    literal = _literal(stmt.value)
    return Assign(
        var=stmt.target.id, expr=ast.unparse(stmt.value), line=stmt.lineno, literal=literal
    )


def _aug_assign(stmt: ast.AugAssign) -> object:
    if not isinstance(stmt.target, ast.Name):
        raise CodeReadError("增强赋值只支持单个变量（i += 1）", line=stmt.lineno)
    # 整句原样交给引擎：`x += 1` 是白名单内的写法，拆成 `x = x + 1` 反而多一步转换
    return Assign(var=stmt.target.id, expr="", line=stmt.lineno, text=ast.unparse(stmt))


def _for(stmt: ast.For) -> object:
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
    return For(
        var=stmt.target.id,
        range=ast.unparse(stmt.iter),
        body=_to_stmts(stmt.body),
        line=stmt.lineno,
    )


def _expr_stmt(stmt: ast.Expr) -> object:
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
    return Output(expr=ast.unparse(call.args[0]), line=stmt.lineno)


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

