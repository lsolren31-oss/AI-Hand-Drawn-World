"""生成目标语言：同一张图 → 不同语言的源代码。

## 为什么是一层"目标语言"而不是几份生成器

``code_generator`` 里那套「沿边走、遇判断分叉、遇循环缩进」的**控制流展开逻辑**
跟语言无关，只有"长什么样"跟语言有关：块怎么开闭、语句怎么结束、变量怎么声明、
打印怎么写、表达式里的 ``and`` 在 C 里写成 ``&&``。所以这里只抽出后者，前者不动。

形状上和输入端对称：``inputs/code_dialects`` 是"十门语言 → 一份中间语句"，
这里是"一份 IR → 几门语言"。**加一门语言 = 加一个 Target 子类**。

## 只生成验证过能跑的语言

支持 Python / C / C++ / Java / JavaScript —— 这五种本机有运行时，
``tests/test_code_targets.py`` 会**真的编译并运行**生成物、和 Python 版对答案。
Go / 仓颉 / Rust / Kotlin / Swift 只做"读"不做"写"：机器上没有编译器，
生成出来的东西自己没跑过就交出去，等于把风险转给用户。

## 语义边界（写在 `已知边界.md` 里）

- 表达式**逐节点翻译**，不做语义改写：``a / b`` 在 C / Java 里是整除，
  在 Python 里是真除 —— 这个差别保留原样，和读入方向同一条原则。
- 列表 / 字典 / 切片 / 下标赋值只支持 Python：C / Java 的定长数组表达不了
  "往列表里塞一个"。遇到就报错说清楚，不生成半截代码。
"""

from __future__ import annotations

import ast
import re
from dataclasses import dataclass
from typing import Any

__all__ = ["TARGETS", "CodeGenError", "Target", "get_target", "keys"]


class CodeGenError(Exception):
    """代码生成失败（图结构无法映射为结构化代码）。"""


#: 缩进：五种语言都用 4 空格，统一。制表符会因编辑器不同而错位。
INDENT = "    "


@dataclass(frozen=True)
class _Decl:
    """一个变量的声明信息。"""

    name: str
    kind: str  # int / float / str / bool / list / dict / unknown
    default: Any = None


def _decls(graph: Any) -> dict[str, _Decl]:
    out: dict[str, _Decl] = {}
    for name, raw in (getattr(graph, "variables", None) or {}).items():
        decl = raw or {}
        kind = str(decl.get("type") or "").strip() or "unknown"
        out[name] = _Decl(name, kind, decl.get("default"))
    return out


#: 赋值语句：`名字 = 表达式` / `名字 += 表达式`（`==` 不匹配）
_ASSIGN_RE = re.compile(
    r"^\s*([A-Za-z_\u4e00-\u9fff][\w\u4e00-\u9fff]*)\s*(\+=|-=|\*=|/=|%=)?=(?!=)\s*(.+)$"
)


def split_assign(text: str) -> tuple[str, str, str] | None:
    """``x = a + b`` → ``("x", "", "a + b")``；``x += 1`` → ``("x", "+", "1")``。"""
    match = _ASSIGN_RE.match(text or "")
    if not match:
        return None
    return match.group(1), (match.group(2) or "")[:1], match.group(3).strip()


def assign_target(node: Any) -> str | None:
    """取赋值语句的左值名（没有就返回 None）。``a == b`` 这种判断不算赋值。"""
    for key in ("assign", "code"):
        text = node.params.get(key)
        if isinstance(text, str):
            parts = split_assign(text)
            if parts:
                return parts[0]
    return None


def all_decls(graph: Any) -> dict[str, _Decl]:
    """**所有会被写到的变量**，不只 ``graph.variables`` 里声明过的。

    这是个必要之恶：Python 的变量不用声明，所以 ``graph.variables`` 里常常只有
    INPUT 框那几个，中间变量（``total`` / ``is_prime``）根本没登记。C / Java
    必须先声明，于是这里补一遍"图上出现过的左值"，类型从第一次赋的表达式推。
    """
    decls = _decls(graph)
    kinds = {name: decl.kind for name, decl in decls.items()}
    for node in getattr(graph, "nodes", []):
        name = assign_target(node)
        if not name or name in decls:
            continue
        text = str(node.params.get("assign") or node.params.get("code") or "")
        parts = split_assign(text)
        rhs = parts[2] if parts else ""
        kind = _infer_kind(rhs, kinds) if rhs else "unknown"
        decls[name] = _Decl(name, "int" if kind == "unknown" else kind, None)
        kinds[name] = decls[name].kind
    return decls


def _kinds(decls: dict[str, _Decl]) -> dict[str, str]:
    """变量名 → 类型，只给要挑占位符的语言用。"""
    return {name: decl.kind for name, decl in decls.items()}


def _infer_kind(expr: str, kinds: dict[str, str]) -> str:
    """猜一个表达式的类型，只为了挑 ``printf`` 的占位符。

    猜错不会崩：C 的 ``printf`` 收到类型不匹配的参数是未定义行为，但这里的推断
    覆盖的都是"图上真的会出现的形状"（变量、算术、比较、白名单函数）。
    """
    try:
        tree = ast.parse((expr or "").strip(), mode="eval")
    except SyntaxError:
        return "unknown"
    return _kind_of(tree.body, kinds)


def _kind_of(node: ast.AST, kinds: dict[str, str]) -> str:
    if isinstance(node, ast.Constant):
        if isinstance(node.value, bool):
            return "bool"
        if isinstance(node.value, int):
            return "int"
        if isinstance(node.value, float):
            return "float"
        if isinstance(node.value, str):
            return "str"
        return "unknown"
    if isinstance(node, ast.Name):
        return kinds.get(node.id, "unknown")
    if isinstance(node, ast.Compare):
        return "bool"
    if isinstance(node, ast.BoolOp):
        return "bool"
    if isinstance(node, ast.UnaryOp):
        return "bool" if isinstance(node.op, ast.Not) else _kind_of(node.operand, kinds)
    if isinstance(node, ast.BinOp):
        if isinstance(node.op, ast.Mod):
            return "int"
        left, right = _kind_of(node.left, kinds), _kind_of(node.right, kinds)
        if "float" in {left, right}:
            return "float"
        return left if left != "unknown" else right
    if isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
        name = node.func.id
        if name == "len":
            return "int"
        if name == "round":
            return "float"
        kinds_of_args = [_kind_of(a, kinds) for a in node.args]
        return "float" if "float" in kinds_of_args else (kinds_of_args[0] if kinds_of_args else "int")
    if isinstance(node, ast.IfExp):
        return _kind_of(node.body, kinds)
    return "unknown"


# ---------------------------------------------------------------- 目标语言


class Target:
    """一种生成目标的语法约定。控制流展开由 ``code_generator`` 负责，这里只管外观。"""

    key = ""
    name = ""
    ext = ".txt"
    #: 文件头里那句"怎么跑"
    run_hint = ""
    #: 界面上代码块的高亮语言（pygments 词法名）
    highlight = "text"
    #: 下载时的 mime
    mime = "text/plain"

    # ---- 表达式
    def expr(self, source: str) -> str:
        """把 IR 里的 Python 写法表达式翻成目标语言。"""
        return source

    # ---- 语句
    def stmt(self, code: str) -> str:
        """一条普通语句（赋值等）。"""
        return code

    def empty_stmt(self) -> str:
        return "pass"

    def if_open(self, cond: str) -> str:
        return f"if {self.expr(cond)}:"

    def else_open(self) -> str:
        return "else:"

    def while_open(self, cond: str) -> str:
        return f"while {self.expr(cond)}:"

    def for_open(self, var: str, spec: str) -> str:
        return f"for {var} in {spec}:"

    def close_block(self) -> str | None:
        """块的收尾行；``None`` = 这个语言靠缩进，不用收。"""
        return None

    def loop_exit_return(self) -> str:
        """循环体里撞上 END 时的收尾语句。"""
        return "return _result"

    # ---- 输出与变量
    def output(self, expr: str, kinds: dict[str, str]) -> list[str]:
        """打印一个表达式。``kinds`` 是 变量名 → 声明类型。
        C 那种要占位符的语言得靠它挑 ``%d`` 还是 ``%g``，其余语言用不上。
        """
        raise NotImplementedError

    def snapshot(self, name: str, kinds: dict[str, str]) -> list[str]:
        """没有 OUTPUT 节点时，结束前把变量终值打出来。"""
        raise NotImplementedError

    # ---- 整份程序
    def wrap(self, body: list[str], *, graph: Any, input_vars: list[str]) -> str:
        raise NotImplementedError


# ---------------------------------------------------------------- Python


class PythonTarget(Target):
    key = "python"
    name = "Python"
    ext = ".py"
    run_hint = "python 本文件"
    highlight = "python"
    mime = "text/x-python"

    def output(self, expr: str, kinds: dict[str, str]) -> list[str]:
        return [f"_result = {expr}", "print(_result)"]

    def snapshot(self, name: str, kinds: dict[str, str]) -> list[str]:
        return [f'print(f"{name} = {{{name}!r}}")']

    def wrap(self, body: list[str], *, graph: Any, input_vars: list[str]) -> str:
        decls = _decls(graph)
        params = []
        for var in input_vars:
            decl = decls.get(var)
            annotation = _PY_ANNOTATIONS.get(decl.kind if decl else "", "object")
            default = decl.default if decl else None
            params.append(f"{var}: {annotation} = {default!r}")
        signature = ", ".join(params)
        usage = " ".join(input_vars)
        lines = [
            f'"""{graph.name} —— 由 Sketch2World 代码生成器（B5）从 FlowGraph IR 自动生成。',
            "",
            f"用法：python 本文件 {usage}" if usage else "用法：python 本文件",
            '"""',
            "from __future__ import annotations",
            "",
            "import sys",
            "",
            "",
            f"def solve({signature}) -> object:",
            f'    """{graph.name}：入参来自 INPUT 框与只读变量，OUTPUT 节点打印并返回最后一个输出值。"""',
        ]
        for var in decls.values():
            if var.name in input_vars:
                continue
            annotation = _PY_ANNOTATIONS.get(var.kind, "object")
            lines.append(f"{INDENT}{var.name}: {annotation} = {var.default!r}")
        lines.append(f"{INDENT}_result: object = None")
        lines += [INDENT + line if line else "" for line in body]
        if not any(getattr(n.kind, "value", "") == "OUTPUT" for n in graph.nodes):
            lines += [INDENT + line for line in self._snapshots(graph)]
        lines += [f"{INDENT}return _result", "", ""]
        lines += _python_main(input_vars, decls)
        return "\n".join(lines)

    def _snapshots(self, graph: Any) -> list[str]:
        return [line for name in _decls(graph) for line in self.snapshot(name, {})]


_PY_ANNOTATIONS = {
    "int": "int",
    "float": "float",
    "str": "str",
    "bool": "bool",
    "list": "list",
    "dict": "dict",
}


def _python_main(input_vars: list[str], decls: dict[str, _Decl]) -> list[str]:
    if not input_vars:
        return ['if __name__ == "__main__":', f"{INDENT}solve()", ""]
    casters = {"int": "int", "float": "float", "str": "str", "bool": "bool"}
    specs = ", ".join(
        f'("{name}", {casters.get(decls[name].kind if name in decls else "", "str")})'
        for name in input_vars
    )
    usage = " ".join(input_vars)
    return [
        f"_INPUT_SPECS: list[tuple[str, type]] = [{specs}]",
        "",
        "",
        "def _cast(raw: str, kind: type) -> object:",
        '    """把命令行字符串转成声明类型。bool 不能直接 ``bool("False")``（会得到 True）。"""',
        "    if kind is bool:",
        '        return raw.strip().lower() in ("1", "true", "yes", "y", "是")',
        "    return kind(raw)",
        "",
        "",
        "def _main(argv: list[str] | None = None) -> object:",
        f'    """命令行入口：按顺序传参，缺省用默认值。例：python 本文件 {usage}"""',
        "    args = list(sys.argv[1:] if argv is None else argv)",
        '    if args and args[0] in ("-h", "--help"):',
        f'        print("用法：python " + __file__ + " {usage}")',
        "        return None",
        "    kwargs: dict[str, object] = {}",
        "    for (name, kind), raw in zip(_INPUT_SPECS, args, strict=False):",
        "        try:",
        "            kwargs[name] = _cast(raw, kind)",
        "        except ValueError:",
        '            raise SystemExit(f"参数 {name} 需要 {kind.__name__}，收到 {raw!r}") from None',
        "    return solve(**kwargs)",
        "",
        "",
        'if __name__ == "__main__":',
        f"{INDENT}_main()",
        "",
    ]


# ---------------------------------------------------------------- 花括号语言


#: 只做"同名翻译"的运算符
_SAME_OPS = {
    ast.Add: "+",
    ast.Sub: "-",
    ast.Mult: "*",
    ast.Div: "/",
    ast.Mod: "%",
    ast.Eq: "==",
    ast.NotEq: "!=",
    ast.Lt: "<",
    ast.LtE: "<=",
    ast.Gt: ">",
    ast.GtE: ">=",
}

#: 引擎白名单里的 14 个函数 → 花括号语言里能对上的那几个
_UNSUPPORTED_CALLS = {
    "sum": "求和没有固定类型的等价物",
    "sorted": "排序要额外数据结构",
    "any": "短路求值没有等价写法",
    "all": "短路求值没有等价写法",
    "range": "range 只出现在 for 节点里",
    "str": "转字符串要按类型拼",
    "bool": "转 bool 要按类型判断",
}


class BraceTarget(Target):
    """C / C++ / Java / JavaScript 的共同语法。

    只覆盖**标量**：整数、浮点、布尔、字符串。列表 / 字典 / 切片属于
    "动态容器"，C 和 Java 的定长数组表达不了，遇到就报错（不生成半截代码）。
    """

    #: ``and`` / ``or`` / ``not`` 的写法
    and_op = "&&"
    or_op = "||"
    not_op = "!"
    #: 布尔字面量
    true_lit = "true"
    false_lit = "false"
    #: 数学函数前缀：C 用 fabs，Java/JS 用 Math.abs
    math_prefix = ""
    #: 支持 ``str + str`` 吗
    string_concat = True

    def expr(self, source: str) -> str:
        return _render(source, self)

    def stmt(self, code: str, kinds: dict[str, str] | None = None) -> str:
        """一条语句：赋值把右值翻成本语言，其它（continue / break / 调用）原样加 ``;``。"""
        text = (code or "").strip()
        if not text:
            return ";"
        parts = split_assign(text)
        if parts:
            name, op, rhs = parts
            return f"{name} {op}= {self.expr(rhs)};"
        return f"{text};"

    def empty_stmt(self) -> str:
        return ";"

    def if_open(self, cond: str) -> str:
        return f"if ({self.expr(cond)}) {{"

    def else_open(self) -> str:
        return "} else {"

    def while_open(self, cond: str) -> str:
        return f"while ({self.expr(cond)}) {{"

    def for_open(self, var: str, spec: str) -> str:
        start, stop, step = _range_args(spec)
        if step is not None:
            raise CodeGenError(
                f"for 的步长（{spec}）暂不支持生成为 {self.name}："
                "请把步长改成 1，或在循环体里自己累加"
            )
        return f"for ({var} = {self.expr(start)}; {var} < {self.expr(stop)}; {var}++) {{"

    def close_block(self) -> str | None:
        return "}"

    def loop_exit_return(self) -> str:
        return "return 0;"


def _range_args(spec: str) -> tuple[str, str, str | None]:
    """``range(a, b)`` / ``range(b)`` / ``range(a, b, s)`` → (起, 止, 步长)。"""
    text = (spec or "").strip()
    match = re.fullmatch(r"range\s*\((.*)\)", text, re.S)
    if not match:
        raise CodeGenError(f"for 节点的区间不是 range(...)：{spec!r}")
    parts = _split_args(match.group(1))
    if len(parts) == 1:
        return "0", parts[0], None
    if len(parts) == 2:
        return parts[0], parts[1], None
    if len(parts) == 3:
        return parts[0], parts[1], parts[2]
    raise CodeGenError(f"range 的参数个数看不懂：{spec!r}")


def _split_args(text: str) -> list[str]:
    """按顶层逗号切（``f(a, b)`` 里的逗号不算）。"""
    out: list[str] = []
    depth, current = 0, ""
    for ch in text:
        if ch in "([{":
            depth += 1
        elif ch in ")]}":
            depth -= 1
        if ch == "," and depth == 0:
            out.append(current.strip())
            current = ""
            continue
        current += ch
    if current.strip():
        out.append(current.strip())
    return out


def _render(source: str, target: BraceTarget) -> str:
    """Python 写法表达式 → 目标语言表达式（逐节点翻译，不改语义）。"""
    text = (source or "").strip()
    if not text:
        return text
    try:
        tree = ast.parse(text, mode="eval")
    except SyntaxError as exc:
        raise CodeGenError(f"表达式看不懂（{text}）：{exc.msg}") from exc
    return _node(tree.body, target, text)


def _node(node: ast.AST, t: BraceTarget, whole: str) -> str:  # noqa: PLR0911, PLR0912
    if isinstance(node, ast.Constant):
        if isinstance(node.value, bool):
            return t.true_lit if node.value else t.false_lit
        if node.value is None:
            raise CodeGenError(f"{t.name} 没有 None：{whole}")
        if isinstance(node.value, str):
            return _c_string(node.value)
        return repr(node.value)

    if isinstance(node, ast.Name):
        return node.id

    if isinstance(node, ast.BinOp):
        op = _SAME_OPS.get(type(node.op))
        if op is None:
            if isinstance(node.op, ast.Pow):
                return f"{t.math_prefix}pow({_node(node.left, t, whole)}, {_node(node.right, t, whole)})"
            if isinstance(node.op, ast.FloorDiv):
                raise CodeGenError(f"整除 // 请改写成 int(a / b)，{t.name} 里没有独立运算符")
            raise CodeGenError(f"运算符 {type(node.op).__name__} 不支持生成 {t.name}")
        left, right = _node(node.left, t, whole), _node(node.right, t, whole)
        if isinstance(node.op, ast.Add) and not t.string_concat and _looks_texty(node):
            raise CodeGenError(f"{t.name} 里字符串拼接要自己写，不能直接用 +：{whole}")
        return f"({left} {op} {right})"

    if isinstance(node, ast.BoolOp):
        op = f" {t.and_op} " if isinstance(node.op, ast.And) else f" {t.or_op} "
        return "(" + op.join(_node(v, t, whole) for v in node.values) + ")"

    if isinstance(node, ast.UnaryOp):
        if isinstance(node.op, ast.Not):
            return f"{t.not_op}({_node(node.operand, t, whole)})"
        if isinstance(node.op, ast.USub):
            return f"(-{_node(node.operand, t, whole)})"
        if isinstance(node.op, ast.UAdd):
            return _node(node.operand, t, whole)
        raise CodeGenError(f"一元运算符 {type(node.op).__name__} 不支持生成 {t.name}")

    if isinstance(node, ast.Compare):
        if len(node.ops) != 1:
            raise CodeGenError(
                f"连续比较（a < b < c）没法直接生成 {t.name}："
                f"{t.name} 里它算成 (a < b) < c，请拆成两个判断（{whole}）"
            )
        op = _SAME_OPS.get(type(node.ops[0]))
        if op is None:
            raise CodeGenError(f"比较运算符 {type(node.ops[0]).__name__} 不支持生成 {t.name}")
        left = _node(node.left, t, whole)
        right = _node(node.comparators[0], t, whole)
        return f"({left} {op} {right})"

    if isinstance(node, ast.Call):
        return _call(node, t, whole)

    if isinstance(node, ast.IfExp):
        return (
            f"({_node(node.test, t, whole)} ? {_node(node.body, t, whole)}"
            f" : {_node(node.orelse, t, whole)})"
        )

    if isinstance(node, ast.Subscript):
        raise CodeGenError(
            f"下标 {whole} 没法生成 {t.name}：C / Java 的数组要在声明时定长，"
            "图上没这个信息（见已知边界 #26）"
        )
    if isinstance(node, (ast.List, ast.Tuple, ast.Dict, ast.Set)):
        raise CodeGenError(
            f"列表 / 字典 {whole} 没法生成 {t.name}：{t.name} 没有动态容器，"
            "请改用 Python 生成（见已知边界 #35）"
        )
    if isinstance(node, ast.Slice):
        raise CodeGenError(f"切片 {whole} 没法生成 {t.name}：切片是 Python 的语法糖")
    if isinstance(node, ast.JoinedStr):
        raise CodeGenError(f"f-string {whole} 没法生成 {t.name}：请改成字符串相加")
    raise CodeGenError(f"表达式里的 {type(node).__name__} 不支持生成 {t.name}：{whole}")


def _call(node: ast.Call, t: BraceTarget, whole: str) -> str:
    if not isinstance(node.func, ast.Name):
        raise CodeGenError(
            f"只认内置函数调用，没法生成 {t.name}：{whole}（属性调用 x.y() 不在白名单里）"
        )
    name = node.func.id
    args = [_node(a, t, whole) for a in node.args]
    if name in _UNSUPPORTED_CALLS:
        raise CodeGenError(f"{name}() 不能生成 {t.name}：{_UNSUPPORTED_CALLS[name]}（{whole}）")
    if name == "abs":
        return f"{t.math_prefix}abs({args[0]})" if args else "abs()"
    if name in {"max", "min"}:
        if len(args) != 2:
            raise CodeGenError(
                f"{name}() 只能生成两个参数的 {t.name} 版（{name} 在 C/Java 里是二元函数）：{whole}"
            )
        sep = ", "
        return f"{t.math_prefix}{name}({sep.join(args)})"
    if name == "len":
        # 列表 / 字典在进到这里之前就被拦了（见 _node 的动态容器分支），
        # 剩下能到 len() 的只有字符串，而四门语言都有字符串长度——
        # 所以不用"这门语言支不支持 len"的开关，直接问它怎么拼。
        return t.strlen(args[0]) if len(args) == 1 else f"len({', '.join(args)})"
    if name == "round":
        return f"{t.math_prefix}round({', '.join(args)})"
    if name in {"int", "float"}:
        return t.cast(name, args[0]) if args else name
    raise CodeGenError(f"函数 {name}() 不支持生成 {t.name}：{whole}")


def _looks_texty(node: ast.AST) -> bool:
    """粗略判断"这个加法是不是在拼字符串"。"""
    for sub in ast.walk(node):
        if isinstance(sub, ast.Constant) and isinstance(sub.value, str):
            return True
    return False


def _c_string(value: str) -> str:
    """Python 字符串 → C / Java / JS 的字符串字面量（转义规则一致，够用）。"""
    escaped = (
        value.replace("\\", "\\\\")
        .replace('"', '\\"')
        .replace("\n", "\\n")
        .replace("\t", "\\t")
    )
    return f'"{escaped}"'


# ---------------------------------------------------------------- C


class CTarget(BraceTarget):
    key = "c"
    name = "C"
    ext = ".c"
    run_hint = "gcc -std=c11 -o prog 本文件.c && ./prog"
    highlight = "c"
    mime = "text/x-csrc"
    math_prefix = ""
    string_concat = False

    def strlen(self, arg: str) -> str:
        return f"strlen({arg})"

    def cast(self, kind: str, arg: str) -> str:
        return f"(({('int' if kind == 'int' else 'double')}){arg})"

    def output(self, expr: str, kinds: dict[str, str]) -> list[str]:
        return [f'printf("{self.format_of(expr, kinds)}\\n", {self.arg_of(expr, kinds)});']

    def snapshot(self, name: str, kinds: dict[str, str]) -> list[str]:
        return [f'printf("{name} = {self.format_of(name, kinds)}\\n", {self.arg_of(name, kinds)});']

    def format_of(self, expr: str, kinds: dict[str, str]) -> str:
        """按表达式类型挑 ``printf`` 的占位符 —— C 不像 Java 那样能"自动 to_string"。"""
        return _FORMATS.get(_infer_kind(expr, kinds), "%d")

    def arg_of(self, expr: str, kinds: dict[str, str]) -> str:
        """真传进 printf 的实参。bool 要转成字符串，否则打出来是 1 / 0。"""
        rendered = self.expr(expr)
        if _infer_kind(expr, kinds) == "bool":
            return _BOOL_ARG.format(rendered)
        return rendered

    #: C 系的头文件；C++ 换成自己的那套
    includes = (
        "#include <math.h>",
        "#include <stdbool.h>",
        "#include <stdio.h>",
        "#include <stdlib.h>",
        "#include <string.h>",
    )

    def header(self, graph: Any, input_vars: list[str]) -> list[str]:
        """文件头注释。C 用块注释，C++ 用 ``//``（块注释里出现 ``*/`` 会提前闭合）。"""
        return [
            f"/* {graph.name} —— 由 Sketch2World 代码生成器从 FlowGraph IR 自动生成。",
            " *",
            f" * 编译运行：{self.run_hint} {' '.join(input_vars)}".rstrip(),
            " */",
        ]

    def wrap(self, body: list[str], *, graph: Any, input_vars: list[str]) -> str:
        decls = all_decls(graph)
        lines = [
            *self.header(graph, input_vars),
            *self.includes,
            "",
            "int main(int argc, char** argv) {",
            *_c_inputs(input_vars, decls),
            *_c_decls(decls, input_vars),
        ]
        lines += [INDENT + line if line else "" for line in body]
        if not any(getattr(n.kind, "value", "") == "OUTPUT" for n in graph.nodes):
            lines += [INDENT + line for name in decls for line in self.snapshot(name, _kinds(decls))]
        lines += [f"{INDENT}return 0;", "}", ""]
        return "\n".join(lines)


_FORMATS = {
    "int": "%d",
    # %.17g 而不是 %g：%g 只给 6 位有效数字，3.14r² 会被打成 28.26，
    # 和 Python 那边的 28.259999999999998 对不上。17 位能无损回读。
    "float": "%.17g",
    "bool": "%s",
    "str": "%s",
    "unknown": "%d",
}

#: bool 在 C 里是 0/1，直接 %d 会打出 1/0，和别的语言对不上
_BOOL_ARG = '({} ? "true" : "false")' 


def _c_type(kind: str) -> str:
    return {"int": "int", "float": "double", "bool": "bool", "str": "char*"}.get(kind, "double")


def _c_inputs(input_vars: list[str], decls: dict[str, _Decl]) -> list[str]:
    if not input_vars:
        return []
    lines = [f"{INDENT}/* 输入：命令行按顺序传，缺省用变量声明里的初值 */"]
    for index, name in enumerate(input_vars, start=1):
        decl = decls.get(name)
        kind = decl.kind if decl else "unknown"
        default = _c_default(kind, decl.default if decl else None)
        lines.append(f"{INDENT}{_c_type(kind)} {name} = {default};")
        convert = {
            "int": f"atoi(argv[{index}])",
            "float": f"atof(argv[{index}])",
            "bool": f"(strcmp(argv[{index}], \"1\") == 0)",
            "str": f"argv[{index}]",
        }.get(kind, f"atof(argv[{index}])")
        lines.append(f"{INDENT}if (argc > {index}) {name} = {convert};")
    lines.append("")
    return lines


def _c_decls(decls: dict[str, _Decl], input_vars: list[str]) -> list[str]:
    rest = [d for name, d in decls.items() if name not in input_vars]
    if not rest:
        return []
    lines = [f"{INDENT}/* 变量 */"]
    for decl in rest:
        lines.append(f"{INDENT}{_c_type(decl.kind)} {decl.name} = {_c_default(decl.kind, decl.default)};")
    lines.append("")
    return lines


def _c_default(kind: str, default: Any) -> str:
    if isinstance(default, bool):
        return "true" if default else "false"
    if isinstance(default, (int, float)):
        return repr(default)
    if isinstance(default, str):
        return _c_string(default)
    return {"int": "0", "float": "0.0", "bool": "false", "str": '""'}.get(kind, "0")


# ---------------------------------------------------------------- C++


class CppTarget(CTarget):
    key = "cpp"
    name = "C++"
    ext = ".cpp"
    run_hint = "g++ -std=c++17 -o prog 本文件.cpp && ./prog"
    highlight = "cpp"
    mime = "text/x-c++src"
    includes = (
        "#include <cmath>",
        "#include <cstdio>",
        "#include <cstdlib>",
        "#include <cstring>",
        "#include <string>",
    )

    def strlen(self, arg: str) -> str:
        return f"std::string({arg}).size()"

    def header(self, graph: Any, input_vars: list[str]) -> list[str]:
        return [
            f"// {graph.name} —— 由 Sketch2World 代码生成器从 FlowGraph IR 自动生成。",
            "//",
            f"// 编译运行：{self.run_hint} {' '.join(input_vars)}".rstrip(),
        ]


# ---------------------------------------------------------------- Java


class JavaTarget(BraceTarget):
    key = "java"
    name = "Java"
    ext = ".java"
    run_hint = "javac -encoding UTF-8 本文件.java && java Main"
    highlight = "java"
    mime = "text/x-java"
    math_prefix = "Math."

    def strlen(self, arg: str) -> str:
        return f"{arg}.length()"

    def cast(self, kind: str, arg: str) -> str:
        return f"(({('int' if kind == 'int' else 'double')}){arg})"

    def output(self, expr: str, kinds: dict[str, str]) -> list[str]:
        return [f"System.out.println({self.expr(expr)});"]

    def snapshot(self, name: str, kinds: dict[str, str]) -> list[str]:
        return [f'System.out.println("{name} = " + {name});']

    def wrap(self, body: list[str], *, graph: Any, input_vars: list[str]) -> str:
        decls = all_decls(graph)
        lines = [
            f"// {graph.name} —— 由 Sketch2World 代码生成器从 FlowGraph IR 自动生成。",
            "//",
            f"// 编译运行：{self.run_hint} {' '.join(input_vars)}".rstrip(),
            "",
            "public class Main {",
            f"{INDENT}public static void main(String[] args) {{",
        ]
        for index, name in enumerate(input_vars):
            decl = decls.get(name)
            kind = decl.kind if decl else "unknown"
            lines.append(f"{INDENT * 2}{_java_type(kind)} {name} = {_java_default(kind, decl.default if decl else None)};")
            convert = {
                "int": f"Integer.parseInt(args[{index}])",
                "float": f"Double.parseDouble(args[{index}])",
                "bool": f"Boolean.parseBoolean(args[{index}])",
                "str": f"args[{index}]",
            }.get(kind, f"Double.parseDouble(args[{index}])")
            lines.append(f"{INDENT * 2}if (args.length > {index}) {name} = {convert};")
        for decl in decls.values():
            if decl.name in input_vars:
                continue
            kind = _java_type(decl.kind)
            lines.append(f"{INDENT * 2}{kind} {decl.name} = {_java_default(decl.kind, decl.default)};")
        lines.append("")
        lines += [INDENT * 2 + line if line else "" for line in body]
        if not any(getattr(n.kind, "value", "") == "OUTPUT" for n in graph.nodes):
            lines += [INDENT * 2 + line for name in decls for line in self.snapshot(name, _kinds(decls))]
        lines += [f"{INDENT}}}", "}", ""]
        return "\n".join(lines)


def _java_type(kind: str) -> str:
    return {"int": "int", "float": "double", "bool": "boolean", "str": "String"}.get(kind, "double")


def _java_default(kind: str, default: Any) -> str:
    if isinstance(default, bool):
        return "true" if default else "false"
    if isinstance(default, (int, float)):
        return repr(default)
    if isinstance(default, str):
        return _c_string(default)
    return {"int": "0", "float": "0.0", "bool": "false", "str": '""'}.get(kind, "0")


# ---------------------------------------------------------------- JavaScript


class JavaScriptTarget(BraceTarget):
    key = "javascript"
    name = "JavaScript"
    ext = ".js"
    run_hint = "node 本文件.js"
    highlight = "javascript"
    mime = "text/javascript"
    math_prefix = "Math."

    def strlen(self, arg: str) -> str:
        return f"{arg}.length"

    def cast(self, kind: str, arg: str) -> str:
        return f"Math.{'trunc' if kind == 'int' else 'floor'}({arg})"

    def output(self, expr: str, kinds: dict[str, str]) -> list[str]:
        return [f"console.log({self.expr(expr)});"]

    def snapshot(self, name: str, kinds: dict[str, str]) -> list[str]:
        return [f'console.log("{name} = " + {name});']

    def wrap(self, body: list[str], *, graph: Any, input_vars: list[str]) -> str:
        decls = all_decls(graph)
        lines = [
            f"// {graph.name} —— 由 Sketch2World 代码生成器从 FlowGraph IR 自动生成。",
            "//",
            f"// 运行：{self.run_hint} {' '.join(input_vars)}".rstrip(),
            "",
            "function main(argv) {",
        ]
        for index, name in enumerate(input_vars):
            decl = decls.get(name)
            kind = decl.kind if decl else "unknown"
            lines.append(f"{INDENT}let {name} = {_js_default(kind, decl.default if decl else None)};")
            convert = {
                "int": f"parseInt(argv[{index}], 10)",
                "float": f"Number(argv[{index}])",
                "bool": f"argv[{index}] === 'true'",
                "str": f"argv[{index}]",
            }.get(kind, f"Number(argv[{index}])")
            lines.append(f"{INDENT}if (argv.length > {index}) {name} = {convert};")
        for decl in decls.values():
            if decl.name in input_vars:
                continue
            lines.append(f"{INDENT}let {decl.name} = {_js_default(decl.kind, decl.default)};")
        lines.append("")
        lines += [INDENT + line if line else "" for line in body]
        if not any(getattr(n.kind, "value", "") == "OUTPUT" for n in graph.nodes):
            lines += [INDENT + line for name in decls for line in self.snapshot(name, _kinds(decls))]
        lines += [f"{INDENT}return 0;", "}", "", "main(process.argv.slice(2));", ""]
        return "\n".join(lines)


def _js_default(kind: str, default: Any) -> str:
    if isinstance(default, bool):
        return "true" if default else "false"
    if isinstance(default, (int, float)):
        return repr(default)
    if isinstance(default, str):
        return _c_string(default)
    return {"int": "0", "float": "0.0", "bool": "false", "str": '""'}.get(kind, "0")


# ---------------------------------------------------------------- 登记表


TARGETS: dict[str, Target] = {
    target.key: target
    for target in (
        PythonTarget(),
        CTarget(),
        CppTarget(),
        JavaTarget(),
        JavaScriptTarget(),
    )
}

#: 别名：界面 / 命令行里可能写成这些
_ALIASES = {
    "py": "python",
    "c++": "cpp",
    "js": "javascript",
    "node": "javascript",
}


def keys() -> list[str]:
    """支持的目标语言（顺带把中文名一起给界面用）。"""
    return list(TARGETS)


def get_target(language: str | None) -> Target:
    """按 key / 别名 / 中文名取目标；认不出来就报错并列出可选项。"""
    text = (language or "python").strip().lower()
    key = _ALIASES.get(text, text)
    if key in TARGETS:
        return TARGETS[key]
    for target in TARGETS.values():
        if text == target.name.lower():
            return target
    choices = "、".join(f"{t.key}（{t.name}）" for t in TARGETS.values())
    raise CodeGenError(f"不支持生成 {language!r}：目前能生成 {choices}")
