"""花括号语言 → 中间语句：C / C++ / Java / Go / 仓颉 / JS / C# / Rust / Kotlin / Swift。

## 一段解析器，十个方言

这些语言的控制流骨架是同一个东西：`if (cond) { }`、`while`、计数 `for`、
花括号块。变的只有语句怎么结束、变量怎么声明、怎么打印、怎么读输入 ——
全在 ``code_dialects.Dialect`` 里。所以本模块里**不许出现语言专名分支**
（除了表达式改写的关键字），加语言 = 改表。

## 只认教学子集，读不懂就报错

| 源码 | 中间语句 |
|---|---|
| `int n = 5;` / `let n = 5` / `var n int = 5` / `n := 5` | ``Declare`` + ``Assign`` |
| `int a = 1, b = 2;` | 两个 ``Declare`` + 两条 ``Assign``（逗号不是表达式的一部分） |
| `int a[3] = {1, 2, 3};` | ``Assign``：`a = [1, 2, 3]`（花括号就是"一组值"） |
| `n = n + 1` / `n += 1` / `n++` | ``Assign`` |
| `if (c) { } else { }` | ``If`` |
| `while (c) { }` | ``While`` |
| `for (int i = 0; i < n; i++)` / `for (i in 0..n)` | ``For``（统一折成 `range(...)`） |
| `printf` / `cout <<` / `System.out.println` / `fmt.Println` / `println!` | ``Output`` |
| `scanf` / `cin >>` / `sc.nextInt()` / `fmt.Scan` / `readln()` | ``Input`` |
| `return x;` | ``Return`` |

读下标（`arr[j]`）可以，**写下标不行**（`arr[j] = x`）；`break` / `switch` / `try` /
类 / 函数式 / 指针算术 / 位运算 / 三目也都不认。

## 报错：一次列全，先划清责任

不认的写法不是撞到第一处就抛 —— ``scan_blockers`` 先把**所有**挡路的写法扫出来，
拼成一条「这段代码本身没有语法问题，是流程图表达不了下面这 N 处」的说明
（每处给行号、原文、为什么画不出、怎么改）。理由很实在：撞到第一处就抛时，
"第一处"往往只是解析器没吃下某种**合法**写法，报出来的话跟用户真正想问的
（"我代码明明是对的"）完全对不上；而且改一行冒一行不叫排查，叫抽卡。

扫描范围只算**会被读的部分**：入口函数、被调用的函数、顶层语句。没被调用的函数
整段不进图，扫它只会制造噪音。

## 表达式怎么办

表达式引擎（``engines.expression``）的白名单是按 **Python** 语法定的，所以这里
把操作符翻过去：`&&`→`and`、`||`→`or`、`!`→`not`、`true/false/null`→`True/False/None`。
**不做语义改写**：`a / b` 在 C 里是整除、在 Python 里是真除，这里保持原样 ——
转换器不该偷偷改变程序的意思（这条写进了 `已知边界.md`）。
"""

from __future__ import annotations

import re
from typing import Any, NamedTuple

from inputs.code_build import CodeReadError
from inputs.code_dialects import Dialect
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

__all__ = ["Blocker", "Tok", "parse", "scan_blockers", "tokenize"]


class Tok(NamedTuple):
    kind: str  # id / num / str / op / nl
    text: str
    line: int


# ---------------------------------------------------------------- 词法

#: 多字符运算符，长的排前面（`..<` 必须先于 `..` 匹配）
_OPS: tuple[str, ...] = (
    ">>=", "<<=", "..=", "...", "===", "!==", "..<",
    "::", "->", "=>", ":=", "==", "!=", "<=", ">=", "&&", "||", "++", "--",
    "+=", "-=", "*=", "/=", "%=", "<<", ">>", "..", "**", "??", "?.",
    "+", "-", "*", "/", "%", "=", "<", ">", "!", "&", "|", "^", "~", "?", ":",
    ";", ",", ".", "(", ")", "[", "]", "{", "}", "@",
)

_NUM_RE = re.compile(
    r"(?:0[xX][0-9a-fA-F]+|\d+\.(?!\.)\d*|\.\d+|\d+)(?:[eE][+-]?\d+)?[fFuUlL]*"
)
_ID_RE = re.compile(r"[^\W\d]\w*", re.UNICODE)


def tokenize(source: str, dialect: Dialect) -> list[Tok]:
    """源码 → token 流，带行号。注释与预处理/导入行在这里就被丢掉。"""
    toks: list[Tok] = []
    text = source or ""
    i, line, n = 0, 1, len(text)
    depth = 0  # () [] 内部不产生换行 token：多行表达式不该被当成语句结束
    at_line_start = True

    while i < n:
        ch = text[i]

        if ch == "\n":
            if depth == 0:
                toks.append(Tok("nl", "\n", line))
            line += 1
            i += 1
            at_line_start = True
            continue
        if ch in " \t\r":
            i += 1
            continue

        # 注释
        if text.startswith("//", i):
            j = text.find("\n", i)
            i = n if j < 0 else j
            continue
        if text.startswith("/*", i):
            j = text.find("*/", i + 2)
            if j < 0:
                raise CodeReadError("块注释没有闭合（缺 */）", line=line)
            line += text.count("\n", i, j)
            i = j + 2
            continue

        # `#include <stdio.h>` 一类预处理行：整行丢掉
        if ch == "#" and dialect.key in {"c", "cpp"}:
            j = text.find("\n", i)
            i = n if j < 0 else j
            continue

        # 导入行 / 包名声明：整行丢掉（不丢的话 `import java.util.Scanner;`
        # 会被当成一条语句，报出来的错跟用户写的东西完全对不上）
        if at_line_start:
            m = _ID_RE.match(text, i)
            if m and m.group() in dialect.skip_lines:
                j = text.find("\n", i)
                i = n if j < 0 else j
                continue

        at_line_start = False

        # 字符串 / 字符字面量：原样保留（含引号），表达式重建时直接用
        if ch in "\"'`":
            j = i + 1
            while j < n:
                if text[j] == "\\":
                    j += 2
                    continue
                if text[j] == ch:
                    j += 1
                    break
                if text[j] == "\n" and ch != "`":
                    raise CodeReadError("字符串没有闭合（换行前缺引号）", line=line)
                j += 1
            else:
                raise CodeReadError("字符串没有闭合", line=line)
            toks.append(Tok("str", text[i:j], line))
            line += text.count("\n", i, j)
            i = j
            continue

        if ch.isdigit() or (ch == "." and i + 1 < n and text[i + 1].isdigit()):
            m = _NUM_RE.match(text, i)
            if m:
                toks.append(Tok("num", m.group(), line))
                i = m.end()
                continue

        m = _ID_RE.match(text, i)
        if m:
            word = m.group()
            j = m.end()
            # Rust 的 `println!`：宏名带感叹号，跟着标识符一起收
            if j < n and text[j] == "!" and not text.startswith("!=", j):
                word += "!"
                j += 1
            toks.append(Tok("id", word, line))
            i = j
            continue

        for op in _OPS:
            if text.startswith(op, i):
                toks.append(Tok("op", op, line))
                if op in {"(", "["}:
                    depth += 1
                elif op in {")", "]"}:
                    depth = max(0, depth - 1)
                i += len(op)
                break
        else:
            raise CodeReadError(f"不认识的字符 {ch!r}", line=line)

    toks.append(Tok("op", "", line))  # 哨兵：EOF
    return toks


# ---------------------------------------------------------------- 语法

#: 出现在 `(` 前面但**不是**函数定义的名字
_NOT_FUNC = frozenset({
    "if", "while", "for", "switch", "catch", "return", "else", "do", "new",
    "print", "println", "printf", "sizeof", "readln", "readLine", "prompt",
})

#: 表达式里出现就等于"引擎办不到"的操作符，先拦下来给一句人话
_BANNED_OPS: dict[str, str] = {
    "&": "位与 &",
    "|": "位或 |",
    "^": "异或 ^",
    "~": "取反 ~",
    "<<": "左移 <<",
    ">>": "右移 >>",
    "?": "三目运算符 ?:",
    "??": "空合并 ??",
    ">>=": "移位赋值",
    "<<=": "移位赋值",
    "++": "表达式里的自增 ++",
    "--": "表达式里的自减 --",
}

_KEYWORD_LITERALS: dict[str, str] = {
    "true": "True", "True": "True",
    "false": "False", "False": "False",
    "null": "None", "NULL": "None", "nil": "None", "nullptr": "None", "None": "None",
}

#: 常见外文函数 → 引擎白名单里的等价物（纯函数，语义不变）
_FUNC_ALIASES: dict[str, str] = {
    "strlen": "len",
    "fabs": "abs",
    "std::abs": "abs",
    "std::max": "max",
    "std::min": "min",
    "to_string": "str",
}

_NO_SPACE_BEFORE = {")", "]", ",", ":", ";", "."}
_NO_SPACE_AFTER = {"(", "[", "."}
#: 这些词后面跟着 `(` / `[` 时必须留空格，否则 `not(a)` 在 Python 里是语法错误
_NO_GLUE_AFTER = {"not", "and", "or", "if", "else", "in", "return"}
#: 表达式拼接时"左边算一个完整操作数"的判据
_OPERAND_END = re.compile(r"[\w\)\]]$")


class _Parser:
    def __init__(self, toks: list[Tok], dialect: Dialect) -> None:
        self.toks = toks
        self.d = dialect
        self.i = 0
        self.top_level = False
        self.in_main = False

    # ---------------- token 操作

    def _peek(self, k: int = 0) -> Tok:
        return self.toks[min(self.i + k, len(self.toks) - 1)]

    def _next(self) -> Tok:
        tok = self._peek()
        self.i += 1
        return tok

    def _at(self, text: str) -> bool:
        return self._peek().text == text

    def _at_end(self) -> bool:
        return self._peek().text == ""

    def _accept(self, text: str) -> bool:
        if self._at(text):
            self.i += 1
            return True
        return False

    def _expect(self, text: str, why: str) -> None:
        if not self._accept(text):
            raise self._err(f"这里应该是 {text!r}（{why}），实际是 {self._peek().text!r}")

    def _err(self, message: str, line: int | None = None) -> CodeReadError:
        return CodeReadError(message, line=line if line is not None else self._peek().line)

    def _skip_nl(self) -> None:
        while self._peek().kind == "nl" or self._at(";"):
            self.i += 1

    # ---------------- 入口

    def parse_program(self) -> tuple[list[Any], list[Param], str]:
        entry = self._find_entry()
        if entry is None:
            raise self._err(
                "没找到可转换的入口：请把逻辑放在 main 函数里"
                "（或整段只保留一个函数）。"
            )
        name, params, body_start = entry
        if body_start < 0:  # 顶层脚本：没有函数，从 0 开始按语句读
            self.top_level = True
            body = []
            while not self._at_end():
                stmt = self._parse_statement()
                if isinstance(stmt, list):
                    body.extend(stmt)
                elif stmt is not None:
                    body.append(stmt)
                self._skip_nl()
        else:
            self.i = body_start
            body = self._parse_block()
        if not body:
            raise self._err("这段代码里没有可转换的语句")
        return body, params, name

    def _find_entry(self) -> tuple[str, list[Param], int] | None:
        """找 main；没有 main 时，**整份文件只有一个函数**也认。

        返回的第三个值是**函数体的 `{` 下标**；顶层脚本返回 ``-1``。
        """
        funcs = self._find_functions()
        mains = [f for f in funcs if self._is_main(f[0])]
        if mains:
            # main 的参数（argc/argv、String[] args）是系统给的，不当输入
            name, _, idx, _ = mains[0]
            self.in_main = True
            return name, [], idx
        if len(funcs) == 1 and self._is_sole_definition(funcs[0][2]):
            # "只有一个函数"必须是**只有**它：JS 脚本里写了个 helper 再往下走主流程时，
            # 把 helper 当入口会把参数当输入、把主流程整段丢掉。
            name, params, idx, _ = funcs[0]
            return name, params, idx
        if funcs and not self._statements_after_last_function(funcs):
            names = "、".join(f[0] for f in funcs[:5])
            raise self._err(
                f"找到多个函数（{names}）但没有 main，不知道该从哪个开始。"
                "请把入口函数改名为 main。"
            )
        # 没有 main：顶层语句（JS / Swift 脚本）
        if any(t.kind in {"id", "num", "str"} for t in self.toks):
            return "顶层语句", [], -1
        return None

    def _is_sole_definition(self, body_start: int) -> bool:
        """这个函数体之后还有没有别的语句（有的话就不是"整份文件只有一个函数"）。"""
        end = self._match_brace(body_start)
        if end is None:
            return False
        return all(
            tok.text in {"", ";", "}"} or tok.kind == "nl" for tok in self.toks[end + 1 :]
        )

    def _match_brace(self, open_idx: int) -> int | None:
        depth = 0
        for j in range(open_idx, len(self.toks)):
            text = self.toks[j].text
            if text == "{":
                depth += 1
            elif text == "}":
                depth -= 1
                if depth == 0:
                    return j
            elif text == "":
                return None
        return None

    def _statements_after_last_function(self, funcs: list[tuple[str, list[Param], int, int]]) -> bool:
        """最后一个函数定义之后还有没有语句（JS 脚本：写完 helper 再写主流程）。"""
        ends = [self._match_brace(f[2]) for f in funcs]
        last = max((end for end in ends if end is not None), default=None)
        if last is None:
            return True
        return any(
            tok.text not in {"", ";", "}"} and tok.kind != "nl" for tok in self.toks[last + 1 :]
        )

    def _is_main(self, name: str) -> bool:
        wanted = {n.lower() for n in self.d.main_names}
        return name.lower() in wanted

    def _find_functions(self) -> list[tuple[str, list[Param], int, int]]:
        """扫出所有"名字(参数) { … }"形态的函数定义（返回体起止下标）。"""
        out: list[tuple[str, list[Param], int, int]] = []
        i = 0
        while i < len(self.toks):
            tok = self.toks[i]
            if tok.text != "(" or tok.kind != "op":
                i += 1
                continue
            name_tok = self.toks[i - 1] if i else None
            if not name_tok or name_tok.kind != "id" or name_tok.text in _NOT_FUNC:
                i += 1
                continue
            close = self._match_paren(i)
            if close is None:
                i += 1
                continue
            j = close + 1
            # 跳过返回类型（仓颉 `): Int64 {`、Rust/Kotlin/Swift `) -> Int {`）
            while j < len(self.toks) and self.toks[j].kind in {"nl"}:
                j += 1
            if j < len(self.toks) and self.toks[j].text in {":", "->"}:
                while j < len(self.toks) and self.toks[j].text not in {"{", "", ";"}:
                    j += 1
            if j >= len(self.toks) or self.toks[j].text != "{":
                i += 1
                continue
            params = self._parse_params(self.toks[i + 1 : close])
            out.append((name_tok.text, params, j, close))
            i = close + 1
        return out

    def _match_paren(self, open_idx: int) -> int | None:
        depth = 0
        for j in range(open_idx, len(self.toks)):
            text = self.toks[j].text
            if text == "(":
                depth += 1
            elif text == ")":
                depth -= 1
                if depth == 0:
                    return j
            elif text == "":
                return None
        return None

    def _parse_params(self, toks: list[Tok]) -> list[Param]:
        """参数 → INPUT。`void` / 空括号 / `main(String[] args)` 返回空列表。"""
        params: list[Param] = []
        for chunk in _split_top(toks, ","):
            chunk = [t for t in chunk if t.kind != "nl"]
            if not chunk:
                continue
            colon = _find_top(chunk, ":")
            if colon is not None:  # 仓颉 / Kotlin / TS：`n: Int64`
                names = [t for t in chunk[:colon] if t.kind == "id"]
                if not names:
                    continue
                name = names[-1].text
                type_words = [t.text for t in chunk[colon + 1 :] if t.kind == "id"]
            else:
                ids = [t for t in chunk if t.kind == "id"]
                if not ids or (len(ids) == 1 and ids[0].text == "void"):
                    continue
                if self.d.param_name_first:  # Go：`n int`
                    name = ids[0].text
                    type_words = [t.text for t in ids[1:]]
                else:  # C 系：`int n`
                    name = ids[-1].text
                    type_words = [t.text for t in ids[:-1]]
            params.append(Param(name, self._engine_type(type_words) or "any"))
        return params

    def _engine_type(self, words: list[str]) -> str | None:
        for word in reversed(words):
            if word in self.d.types:
                return self.d.types[word]
        return None

    # ---------------- 块与语句

    def _parse_block(self) -> list[Any]:
        self._expect("{", "语句块要包在花括号里")
        out: list[Any] = []
        while not self._at("}") and not self._at_end():
            stmt = self._parse_statement()
            if isinstance(stmt, list):
                out.extend(stmt)
            elif stmt is not None:
                out.append(stmt)
            self._skip_nl()
        self._expect("}", "花括号没有闭合")
        return out

    def _parse_block_or_single(self) -> list[Any]:
        if self._at("{"):
            return self._parse_block()
        stmt = self._parse_statement()
        if stmt is None:
            return []
        return stmt if isinstance(stmt, list) else [stmt]

    def _skip_definition(self) -> None:
        """整段跳过函数 / 类定义：读到 `{` 再配对到 `}`。"""
        while not self._at_end() and not self._at("{"):
            self.i += 1
        if self._at_end():
            return
        depth = 0
        while not self._at_end():
            text = self._next().text
            if text == "{":
                depth += 1
            elif text == "}":
                depth -= 1
                if depth == 0:
                    return

    def _parse_statement(self) -> Any:  # noqa: PLR0911, PLR0912
        tok = self._peek()
        if tok.kind == "nl" or tok.text == ";":
            self.i += 1
            return None
        if tok.text == "{":
            return self._parse_block()

        if tok.kind == "id":
            word = tok.text
            if word == "if":
                return self._parse_if()
            if word == "while":
                return self._parse_while()
            if word == "for":
                return self._parse_for()
            if word == "return":
                return self._parse_return()
            if word in {"break", "continue"}:
                raise self._err(
                    f"不支持 {word}：流程图里没有「跳转」这个动作，"
                    "循环只能靠条件退出。请把逻辑改成标志变量或直接写成条件。"
                )
            if word in {"else", "elif"}:
                raise self._err(f"{word} 前面没有对应的 if")
            if word in {"switch", "case", "default", "do", "goto", "defer", "select"}:
                raise self._err(
                    f"不支持 {word}：流程图只表达顺序 / 判断 / 循环 / 输入输出。"
                    f"多分支请改写成 if / else if 链。"
                )
            if word in {"try", "catch", "finally", "throw", "raise", "assert"}:
                raise self._err(f"不支持 {word}：流程图没有异常传播。")
            if word in {"func", "fn", "fun", "function", "def", "class", "struct",
                        "interface", "enum", "namespace", "impl", "trait", "object"}:
                if self.top_level:
                    # 顶层脚本里的函数 / 类定义整段跳过，只画它下面的语句
                    self._skip_definition()
                    return None
                raise self._err(
                    f"不支持在流程里定义 {word}：请把要画的那段直接写在 main 里。"
                )
            if self._is_decl_start():
                return self._parse_decl()
        return self._parse_simple()

    def _is_decl_start(self) -> bool:
        word = self._peek().text
        if word in self.d.types or word in self.d.decl_words:
            return True
        return self._unknown_type_word()

    def _unknown_type_word(self) -> bool:
        """类型名不在方言表里的声明：`Scanner sc = ...`、`MyType x;`。

        判据是"两个标识符连写、且第二个后面直接是 `=` / `;` / `:`"。
        `x = 5`（第二个是 `=`）和 `foo(a)`（第二个是 `(`）都不会误判。
        """
        if self.d.param_name_first:
            # Go 的声明是"名字 类型"：`var total int = 0` 里 `total` 是名字，
            # 按"未知类型"吃掉它会把整条语句读成 `int = 0`。
            return False
        nxt, after = self._peek(1), self._peek(2)
        return nxt.kind == "id" and (after.text in {"=", ";", ":", ","} or after.kind == "nl")

    # ---------------- 声明

    def _parse_decl(self) -> Any:
        line = self._peek().line
        out: list[Any] = []
        shared_types: list[str] = []  # `int n, i, total = 0;` 里的声明类型要跟着走
        while True:
            type_words: list[str] = list(shared_types)
            # 吃掉修饰词与类型词，直到遇到"名字"为止
            while (
                self._peek().kind == "id"
                and (
                    self._peek().text in self.d.decl_words
                    or self._peek().text in self.d.types
                    or self._unknown_type_word()
                )
                and not self._name_follows()
            ):
                type_words.append(self._next().text)
            self._skip_array_suffix()
            if self._peek().kind != "id":
                raise self._err("声明里缺少变量名")
            name = self._next().text
            # 数组后缀 `int a[3]` / `int[] a`：方括号对流程图没意义，跳过
            self._skip_array_suffix()

            # 仓颉 / Kotlin / TS 的 `let n: Int64`
            if self._accept(":"):
                while self._peek().kind == "id" or self._at("["):
                    type_words.append(self._next().text)
                self._skip_array_suffix()
            # Go 的 `var n int`
            elif self._peek().kind == "id" and self._peek().text in self.d.types:
                type_words.append(self._next().text)

            engine_type = self._engine_type(type_words) or "any"
            if not shared_types:
                shared_types = list(type_words)

            if self._accept("=") or self._accept(":="):
                init = _brace_init_to_list(self._collect_expr(stop_at_comma=True))
                if init and init[0].text == "new":
                    # `Scanner sc = new Scanner(System.in)` 不是流程的一步
                    return None
                out.append(self._init_to_stmt(name, init, engine_type, line))
            else:
                out.append(Declare(name, engine_type, line=line))
            if not self._accept(","):
                break
        self._skip_nl()
        return out

    def _skip_array_suffix(self) -> None:
        """吃掉 `[...]`（数组长度 / 空括号）：`int a[3]`、`int[] a`、`String[] args`。"""
        while self._at("["):
            depth = 0
            while not self._at_end():
                text = self._next().text
                if text == "[":
                    depth += 1
                elif text == "]":
                    depth -= 1
                    if depth == 0:
                        break

    def _name_follows(self) -> bool:
        """当前这个 id 到底是"类型"还是"变量名"。

        `int n = 5`：`int` 后面是 `n`（id）→ 是类型；
        `let n = 5`：`let` 后面是 `n`，但 `n` 之后是 `=` → `let` 算修饰词、`n` 是名字；
        `var x = 1`：`var` 本身在 types 里，同样按"后面跟 `=`"判成修饰词。
        """
        nxt = self._peek(1)
        return nxt.kind == "nl" or nxt.text in {"=", ":=", ";", ",", ":", ""}

    def _init_to_stmt(self, name: str, init: list[Tok], engine_type: str, line: int) -> Any:
        """初始值 → INPUT 还是 PROCESS。"""
        got_input = self._as_input(name, init, engine_type, line)
        if got_input is not None:
            return got_input
        literal = _literal_value(init)
        return Assign(
            var=name,
            expr=self._expr(init),
            line=line,
            type=engine_type,
            literal=literal,
        )

    # ---------------- if / while / for / return

    def _parse_if(self) -> If:
        line = self._peek().line
        self._expect("if", "这里应该是 if")
        cond = self._cond_tokens()
        body = self._parse_block_or_single()
        self._skip_nl()
        orelse: list[Any] = []
        if self._accept("else"):
            if self._at("if"):
                orelse = [self._parse_if()]
            else:
                orelse = self._parse_block_or_single()
        return If(cond=self._expr(cond), body=body, orelse=orelse, line=line)

    def _parse_while(self) -> While:
        line = self._peek().line
        self._expect("while", "这里应该是 while")
        cond = self._cond_tokens()
        body = self._parse_block_or_single()
        return While(cond=self._expr(cond), body=body, line=line)

    def _cond_tokens(self) -> list[Tok]:
        if self._at("("):
            return self._collect_paren()
        return self._collect_until_brace()

    def _parse_for(self) -> Any:
        line = self._peek().line
        self._expect("for", "这里应该是 for")
        if self._at("("):
            inner = self._collect_paren()
        else:
            inner = self._collect_until_brace()

        parts = _split_top(inner, ";")
        if len(parts) == 1:
            # `for (i in 0..n)` / `for i in range(n)` → 区间循环
            for_part = parts[0]
            if _find_top(for_part, "in") is not None or _find_top(for_part, ":=") is not None:
                return self._range_for(for_part, line)
            # `for cond { }`（Go 的 while 写法）
            body = self._parse_block_or_single()
            return While(cond=self._expr(for_part), body=body, line=line)

        if len(parts) != 3:
            raise self._err("for 只支持 `for (初始化; 条件; 步进)` 这种计数循环", line=line)

        var, start_expr = self._for_init(parts[0], line)
        stop_expr, step = self._for_cond_step(parts[1], parts[2], var, line)
        body = self._parse_block_or_single()
        return For(var=var, range=f"range({start_expr}, {stop_expr}{step})", body=body, line=line)

    def _for_init(self, toks: list[Tok], line: int) -> tuple[str, str]:
        toks = [t for t in toks if t.kind != "nl"]
        eq = _find_top(toks, "=")
        if eq is None:
            eq = _find_top(toks, ":=")
        if eq is None:
            raise self._err("for 的初始化要写成 `i = 0` 或 `int i = 0`", line=line)
        left, right = toks[:eq], toks[eq + 1 :]
        names = [t.text for t in left if t.kind == "id"]
        if not names:
            raise self._err("for 的初始化里没找到循环变量", line=line)
        return names[-1], self._expr(right)

    def _for_cond_step(
        self, cond: list[Tok], step: list[Tok], var: str, line: int
    ) -> tuple[str, str]:
        cond = [t for t in cond if t.kind != "nl"]
        idx = next(
            (k for k, t in enumerate(cond) if t.text in {"<", "<=", ">", ">="}),
            None,
        )
        if idx is None:
            raise self._err(f"for 的条件只支持 `{var} < n` / `<=` / `>` / `>=`", line=line)
        op = cond[idx].text
        left = self._expr(cond[:idx]).strip()
        bound = self._expr(cond[idx + 1 :]).strip()
        if left != var:
            raise self._err(f"for 的条件左边必须是循环变量 {var}", line=line)
        if re.search(rf"\b{re.escape(var)}\b", bound):
            raise self._err(f"for 的终止条件不能依赖循环变量自己（{bound}）", line=line)

        step_value = self._step_value(step, var, line)
        if op == "<":
            return bound, "" if step_value == "1" else f", {step_value}"
        if op == "<=":
            return f"{bound} + 1", "" if step_value == "1" else f", {step_value}"
        if op == ">":
            if not step_value.startswith("-"):
                step_value = f"-{step_value}"
            # 递减方向必须写出步长：`range(3, 0)` 是空循环
            return bound, f", {step_value}"
        # >=
        if not step_value.startswith("-"):
            step_value = f"-{step_value}"
        return f"{bound} - 1", f", {step_value}"

    def _step_value(self, step: list[Tok], var: str, line: int) -> str:
        toks = [t for t in step if t.kind != "nl"]
        if len(toks) == 2 and toks[0].text == var and toks[1].text in {"++", "--"}:
            return "1" if toks[1].text == "++" else "-1"
        if len(toks) == 2 and toks[1].text == var and toks[0].text in {"++", "--"}:
            return "1" if toks[0].text == "++" else "-1"
        plus = _find_top(toks, "+=")
        if plus is not None and self._expr(toks[:plus]).strip() == var:
            return self._expr(toks[plus + 1 :])
        minus = _find_top(toks, "-=")
        if minus is not None and self._expr(toks[:minus]).strip() == var:
            return "-(" + self._expr(toks[minus + 1 :]) + ")"
        eq = _find_top(toks, "=")
        if eq is not None and self._expr(toks[:eq]).strip() == var:
            rhs = toks[eq + 1 :]
            plus = _find_top(rhs, "+")
            if plus is not None and self._expr(rhs[:plus]).strip() == var:
                return self._expr(rhs[plus + 1 :])
            minus = _find_top(rhs, "-")
            if minus is not None and self._expr(rhs[:minus]).strip() == var:
                return "-(" + self._expr(rhs[minus + 1 :]) + ")"
        raise self._err(f"for 的步进只支持 {var}++ / {var}-- / {var} += k / {var} = {var} + k", line)

    def _range_for(self, toks: list[Tok], line: int) -> For:
        marks = [k for k, t in enumerate(toks) if t.text in {"in", ":="}]
        if not marks:
            raise self._err("看不懂这个 for：要写成 `for (i in 0..n)`", line=line)
        k = marks[0]
        left = [t for t in toks[:k] if t.kind == "id"]
        if not left:
            raise self._err("for 里没找到循环变量", line=line)
        var = left[-1].text
        right = [t for t in toks[k + 1 :] if t.kind != "nl"]

        if right and right[0].text == "range":
            return For(var=var, range=self._expr(right), body=self._parse_block_or_single(), line=line)

        for marker in ("..<", "..=", "...", "..", "until"):
            pos = _find_top(right, marker)
            if pos is not None:
                start = self._expr(right[:pos])
                stop = self._expr(right[pos + 1 :])
                # `0..n` 含不含右端看语言（仓颉 / Kotlin 含，Rust / Swift 不含）；
                # `..<`、`until` 一定不含，`..=`、`...` 一定含
                inclusive = marker in {"..=", "..."} or (
                    marker == ".." and self.d.inclusive_range
                )
                stop_expr = f"{stop} + 1" if inclusive else stop
                return For(
                    var=var,
                    range=f"range({start}, {stop_expr})",
                    body=self._parse_block_or_single(),
                    line=line,
                )
        raise self._err("for 的区间写法要像 `0..n` / `0..<n` / `0 until n`", line=line)

    def _parse_return(self) -> Return:
        line = self._peek().line
        self._expect("return", "这里应该是 return")
        if self._peek().kind == "nl" or self._peek().text in {";", "}"}:
            return Return(None, line)
        expr = self._collect_expr()
        if self.in_main:
            # main 的返回值是进程退出码，不是算法的产出：`return 0;` 画成
            # "输出 0" 会在一张干净的图上多出一个莫名其妙的框。
            return Return(None, line)
        return Return(self._expr(expr), line)

    # ---------------- 赋值 / 调用 / 输出

    def _parse_simple(self) -> Any:  # noqa: PLR0912
        line = self._peek().line
        if self._peek().kind != "id":
            raise self._err(f"看不懂这一行（以 {self._peek().text!r} 开头）")

        lead = self._next().text

        # C++ 的 `cout << a << endl` / `cin >> n`
        if lead in self.d.print_chain and self._at("<<"):
            return self._parse_chain_output(lead)
        if lead in self.d.input_chain and self._at(">>"):
            return self._parse_chain_output(lead)

        # 点号链：`System.out.println` / `console.log` / `sc.nextInt`
        dotted = lead
        while self._at(".") and self._peek(1).kind == "id":
            self.i += 1
            dotted += "." + self._next().text

        if self._at("<<") and dotted in self.d.print_chain:
            return self._parse_chain_output(dotted)

        if self._at("["):
            # 下标赋值在表达式引擎里没有对应写法（见已知边界 #26）
            j = self.i
            depth = 0
            while j < len(self.toks):
                if self.toks[j].text == "[":
                    depth += 1
                elif self.toks[j].text == "]":
                    depth -= 1
                    if depth == 0:
                        break
                j += 1
            if j + 1 < len(self.toks) and self.toks[j + 1].text == "=":
                raise self._err(
                    f"不支持下标赋值 {lead}[...] = ...：表达式引擎只允许读下标，不允许写",
                    line=line,
                )
            raise self._err(f"看不懂这一行（{lead}[...] 后面不是赋值）", line=line)

        if self._at("=") or self._at(":=") or self._peek().text in {
            "+=", "-=", "*=", "/=", "%=", "&=", "|=", "^=", "<<=", ">>="
        }:
            return self._assignment(dotted, line)

        if self._at("++") or self._at("--"):
            op = "+=" if self._next().text == "++" else "-="
            return Assign(var=dotted, expr="", line=line, text=f"{dotted} {op} 1")

        if self._at("("):
            return self._call_statement(dotted, line)

        raise self._err(f"看不懂这一行：{dotted} 后面是 {self._peek().text!r}", line=line)

    def _assignment(self, name: str, line: int) -> Any:
        if "." in name:
            raise self._err(f"不支持给成员赋值（{name} = ...），只支持给单个变量赋值", line=line)
        op = self._next().text
        if name.startswith("std::"):
            raise self._err("看不懂这一行", line=line)
        rhs = self._collect_expr()
        got_input = self._as_input(name, rhs, "any", line)
        if got_input is not None:
            return got_input
        if op in {"=", ":="}:
            return Assign(var=name, expr=self._expr(rhs), line=line)
        # `x += 1` 整句交给引擎（赋值白名单认 +=）
        return Assign(var=name, expr="", line=line, text=f"{name} {op} {self._expr(rhs)}")

    def _call_statement(self, name: str, line: int) -> Any:
        args = self._collect_args()
        bare = name.rstrip("!")
        if bare in {"scanf", "fmt.Scan", "fmt.Scanln", "fmt.Scanf"}:
            return self._input_call(bare, args, line)
        if name.endswith("!") or bare in self.d.print_calls or name in self.d.print_dotted:
            return self._output_from_call(name, args, line)
        if bare in self.d.input_calls or name.split(".")[-1] in self.d.input_suffixes:
            raise self._err(
                f"{name}(...) 读到的东西没有存下来。请写成 `x = {name}(...)`。", line=line
            )
        raise self._err(
            f"函数调用 {name}(...) 不支持：流程图只表达输入输出，"
            "自定义函数调用请展开成步骤。",
            line=line,
        )

    def _input_call(self, name: str, args: list[list[Tok]], line: int) -> Input:
        """`scanf("%d", &n)` / `fmt.Scan(&n)` 这种"语句式读入"。"""
        if not args:
            raise self._err(f"{name} 里没有任何参数", line=line)
        fmt = args[0] if _is_plain_string(args[0]) else None
        targets = args[1:] if fmt is not None else args
        if len(targets) != 1:
            raise self._err(
                f"一次读 {len(targets)} 个值画不成一个节点：请一行读一个。", line=line
            )
        toks = [t for t in targets[0] if t.kind != "nl"]
        if toks and toks[0].text == "&":
            toks = toks[1:]
        target = self._expr(toks)
        if not re.fullmatch(r"\w+", target):
            raise self._err(f"读入的目标必须是单个变量，而不是 {target}", line=line)
        kind = _scan_type(_string_body(args[0])) if fmt is not None else "any"
        return Input(var=target, type=kind, line=line)

    def _output_from_call(self, name: str, args: list[list[Tok]], line: int) -> Any:
        bare = name.rstrip("!")
        # `printf("%d", x)` / `System.out.printf` / `fmt.Printf`：要解析格式串
        if bare in {"printf", "System.out.printf", "fmt.Printf"} or (
            self.d.printf_style and name == "printf"
        ):
            return self._format_output(args, line, "%")
        # Rust 的 `println!("{}", x)`
        if name.endswith("!"):
            return self._format_output(args, line, "{}")
        # `Console.WriteLine("x={0}", x)` 这种占位符写法
        if len(args) == 2 and _is_plain_string(args[0]) and "{" in _string_body(args[0]):
            return self._format_output(args, line, "{0}")
        if not args:
            return None  # 空 print 只是换行，不产节点
        if len(args) > 1:
            raise self._err(
                f"{name}(...) 一次打印多个值画不成一个节点：请拆成多行，"
                "或先用 + 拼成一个字符串。",
                line=line,
            )
        return Output(expr=self._expr(args[0]), line=line)

    def _format_output(self, args: list[list[Tok]], line: int, style: str) -> Any:
        if not args:
            return None
        if not _is_plain_string(args[0]):
            raise self._err("格式输出的第一个参数要是字符串字面量", line=line)
        fmt = _string_body(args[0])
        values = args[1:]
        if style == "%":
            holes = len(re.findall(r"%(?!%)[-+ #0-9.]*[diouxXfFeEgGsc]", fmt))
        elif style == "{}":
            holes = fmt.count("{}")
        else:
            holes = len(set(re.findall(r"\{(\d+)\}", fmt)))
        if holes == 0:
            return Output(expr=_py_string(fmt), line=line)
        if holes == 1 and len(values) == 1:
            return Output(expr=self._expr(values[0]), line=line)
        raise self._err(
            f"格式化输出里有 {holes} 个占位、{len(values)} 个值："
            "示意图里一段文字就是一个输出框，请拆成多行。",
            line=line,
        )

    def _parse_chain_output(self, lead: str) -> Any:
        """`cout << a << endl` / `cin >> n`。"""
        line = self._peek().line
        is_input = lead in self.d.input_chain
        op = ">>" if is_input else "<<"
        operands: list[str] = []
        while self._accept(op):
            toks = self._collect_operand()
            if not toks:
                break
            text = self._expr(toks)
            if text in {"endl", "std.endl", "None"} or text == "'\\n'":
                continue  # 换行符不算"输出一个值"
            operands.append(text)
        self._skip_nl()
        if not operands:
            return None
        if is_input:
            if len(operands) > 1:
                raise self._err(
                    f"一次读 {len(operands)} 个值画不成一个节点：请一行读一个。", line=line
                )
            name = operands[0].lstrip("&").strip()
            if not re.fullmatch(r"\w+", name):
                raise self._err(f"读入的目标必须是单个变量，而不是 {name}", line=line)
            return Input(var=name, type="any", line=line)
        if len(operands) > 1:
            raise self._err(
                f"一次输出 {len(operands)} 个值画不成一个节点：请一行输出一个。", line=line
            )
        return Output(expr=operands[0], line=line)

    def _collect_operand(self) -> list[Tok]:
        """`<<` / `>>` 的操作数：读到下一个同级运算符或语句结束。"""
        out: list[Tok] = []
        depth = 0
        while True:
            tok = self._peek()
            if tok.text == "" or (depth == 0 and (tok.text in {"<<", ">>", ";", "}"} or tok.kind == "nl")):
                break
            if tok.text in {"(", "["}:
                depth += 1
            elif tok.text in {")", "]"}:
                depth -= 1
            out.append(self._next())
        return out

    # ---------------- 输入识别

    def _as_input(self, name: str, toks: list[Tok], engine_type: str, line: int) -> Input | None:
        """判断等号右边是不是"读一个输入"，是就翻成 ``Input``。"""
        if not toks:
            return None
        text = self._expr(toks)

        # `sc.nextInt()` / `nput.next()` 这类
        suffix = re.fullmatch(r"\w+\.(\w+)\s*\(\s*\)", text)
        if suffix and suffix.group(1) in self.d.input_suffixes:
            return Input(var=name, type=_SUFFIX_TYPES.get(suffix.group(1), "any"), line=line)

        kind = _input_call_type(text)
        if kind is None:
            return None
        # 有具体声明就以声明为准（`int n = readln()` 里读回来的是字符串，
        # 但作者的意思是要个整数），没声明才用读入写法推出来的类型。
        declared = engine_type if engine_type not in {"", "any", None} else None
        return Input(var=name, type=declared or kind, line=line)

    # ---------------- token 收集

    def _collect_paren(self) -> list[Tok]:
        self._expect("(", "这里应该是左括号")
        depth = 1
        out: list[Tok] = []
        while depth > 0:
            tok = self._next()
            if tok.text == "":
                raise self._err("括号没有闭合")
            if tok.text == "(":
                depth += 1
            elif tok.text == ")":
                depth -= 1
                if depth == 0:
                    break
            out.append(tok)
        return out

    def _collect_args(self) -> list[list[Tok]]:
        """收集调用参数（形如 ``f(a, b)``）。"""
        if not self._at("("):
            raise self._err("这里应该是函数调用的左括号")
        if self._peek(1).text == ")":
            self.i += 2
            return []
        inner = self._collect_paren()
        return [chunk for chunk in _split_top(inner, ",") if chunk] if inner else []

    def _collect_until_brace(self) -> list[Tok]:
        out: list[Tok] = []
        depth = 0
        while True:
            tok = self._peek()
            if tok.text == "":
                break
            if depth == 0 and tok.text == "{":
                break
            if tok.text in {"(", "["}:
                depth += 1
            elif tok.text in {")", "]"}:
                depth -= 1
            out.append(self._next())
        return out

    def _collect_expr(self, *, stop_at_comma: bool = False) -> list[Tok]:
        """读到语句结束：`;` / 换行 / `}`（三者都算，方言无关，够用）。

        ``stop_at_comma`` 只有声明用得到：`int a = 3, b = 1;` 要在第一个**顶层**
        逗号处停下，否则 `b = 1` 会被并进 `a` 的初始值，报出来的错就跟用户
        写的那行完全对不上。花括号里的逗号（`{1, 2, 3}`）不算顶层。
        """
        out: list[Tok] = []
        depth = 0  # () []
        brace = 0  # {}
        while True:
            tok = self._peek()
            if tok.text == "":
                break
            if depth == 0 and brace == 0:
                if tok.text in {";", "}"} or tok.kind == "nl":
                    break
                if stop_at_comma and tok.text == ",":
                    break
            if tok.text in {"(", "["}:
                depth += 1
            elif tok.text in {")", "]"}:
                depth -= 1
            elif tok.text == "{":
                brace += 1
            elif tok.text == "}":
                brace -= 1
            out.append(self._next())
        return out

    # ---------------- 表达式翻译

    def _expr(self, toks: list[Tok]) -> str:
        """token → Python 写法的表达式（引擎白名单只认 Python）。"""
        parts: list[str] = []
        prev: Tok | None = None
        for tok in toks:
            if tok.kind == "num":
                parts.append(_py_number(tok.text))
                prev = tok
                continue
            if tok.kind == "str":
                parts.append(tok.text)
                prev = tok
                continue
            if tok.kind == "nl":
                continue
            if tok.kind == "id":
                parts.append(_KEYWORD_LITERALS.get(tok.text, _FUNC_ALIASES.get(tok.text, tok.text)))
                prev = tok
                continue
            text = tok.text
            if text == "!":
                # 贴在操作数后面的 `!` 是"我保证非空"（Kotlin/Swift），不是逻辑取反：
                # `readLine()!` / `x!!` 直接丢掉，`!flag` 才翻成 `not flag`
                if prev is not None and (prev.kind in {"id", "num", "str"} or prev.text in {")", "]"}):
                    continue
            if text in _BANNED_OPS:
                raise self._err(f"{_BANNED_OPS[text]} 不在流程图支持范围内", line=tok.line)
            if text == "&&":
                text = "and"
            elif text == "||":
                text = "or"
            elif text == "!":
                text = "not"
            elif text == "::":
                text = "."  # `std::max` → `std.max`，别名表里认的是点号
            parts.append(text)
            prev = tok
        return _join(parts)


#: `sc.nextInt` 这类后缀 → 类型
_SUFFIX_TYPES: dict[str, str] = {
    "nextInt": "int", "nextLong": "int", "nextDouble": "float",
    "nextFloat": "float", "next": "str", "nextLine": "str",
}


# ---------------------------------------------------------------- 小工具


def _brace_init_to_list(toks: list[Tok]) -> list[Tok]:
    """`int a[3] = {1, 2, 3};` 的花括号初始化 → Python 列表字面量 `[1, 2, 3]`。

    花括号在 C / Java / Go / JS 里就是"一组值"，翻成列表字面量是最贴近原意的
    做法，而且表达式引擎的白名单里本来就有 `list`。**不做语义美化**：C 的数组
    是定长的、Python 的列表不是，这个差别保留（见 `已知边界.md` 第 30 条）。
    """
    if not any(tok.text == "{" for tok in toks):
        return toks
    return [
        Tok("op", "[" if tok.text == "{" else ("]" if tok.text == "}" else tok.text), tok.line)
        if tok.text in {"{", "}"}
        else tok
        for tok in toks
    ]


def _split_top(toks: list[Tok], sep: str) -> list[list[Tok]]:
    """在括号深度 0 处按 ``sep`` 切。
    
    `printf("%d,%d", a, b)` 里的逗号在括号深度 1，不能被切开。
    """
    out: list[list[Tok]] = []
    cur: list[Tok] = []
    depth = 0
    for tok in toks:
        if tok.text in {"(", "[", "{"}:
            depth += 1
        elif tok.text in {")", "]", "}"}:
            depth -= 1
        if depth == 0 and tok.text == sep:
            out.append(cur)
            cur = []
            continue
        cur.append(tok)
    out.append(cur)
    return out


def _find_top(toks: list[Tok], text: str) -> int | None:
    depth = 0
    for i, tok in enumerate(toks):
        if tok.text in {"(", "[", "{"}:
            depth += 1
        elif tok.text in {")", "]", "}"}:
            depth -= 1
        elif depth == 0 and tok.text == text:
            return i
    return None


def _join(parts: list[str]) -> str:
    """拼表达式文本：该贴的贴（`a[0]`、`f(x)`、`a.b`），该留空的留空（`a + b`）。

    `not` 后面必须留空格：`not(x)` 在 Python 里是语法错误，而 `not (x)` 才对。
    """
    out = ""
    prev = ""
    for part in parts:
        if not out:
            out, prev = part, part
            continue
        if part in _NO_SPACE_BEFORE or prev in _NO_SPACE_AFTER:
            glue = ""
        elif part in {"(", "["} and _OPERAND_END.search(out) and prev not in _NO_GLUE_AFTER:
            # `a[0]` / `f(x)` 要贴：判据是"左边已经是一个操作数"，不是"右边是括号"，
            # 否则 `x = [1, 2]` 会被拼成 `x =[1, 2]`、`not (a)` 会被拼成 `not(a)`
            glue = ""
        else:
            glue = " "
        out += glue + part
        prev = part
    return out


def _py_number(text: str) -> str:
    """C/Java/Go 的数字后缀（`10L` / `1.5f` / `0xFFu`）Python 不认，去掉。"""
    if text.lower().startswith("0x"):
        return re.sub(r"[uUlL]+$", "", text)
    return re.sub(r"[fFuUlL]+$", "", text)


def _is_plain_string(toks: list[Tok]) -> bool:
    return bool(toks) and all(t.kind == "str" for t in toks)


def _string_body(toks: list[Tok]) -> str:
    """把字符串 token 的引号剥掉（相邻字面量拼起来）。"""
    out = ""
    for tok in toks:
        body = tok.text[1:-1]
        out += body.replace('\\"', '"').replace("\\n", "").replace("\\\\", "\\")
    return out


def _py_string(text: str) -> str:
    """文本 → Python 字符串字面量（统一用双引号，和界面上看到的一致）。"""
    escaped = text.replace("\\", "\\\\").replace('"', '\\"')
    return f'"{escaped}"'


#: scanf 的格式符 → 引擎类型
_SCAN_TYPES: tuple[tuple[str, str], ...] = (
    ("%d", "int"), ("%i", "int"), ("%u", "int"), ("%x", "int"), ("%o", "int"),
    ("%ld", "int"), ("%lld", "int"), ("%lu", "int"),
    ("%f", "float"), ("%lf", "float"), ("%Lf", "float"), ("%g", "float"), ("%e", "float"),
    ("%s", "str"), ("%c", "str"),
)


def _scan_type(fmt: str) -> str:
    """`"%d"` → ``int``。认不出当 ``any``，不猜。"""
    for marker, kind in _SCAN_TYPES:
        if marker in fmt:
            return kind
    return "any"


def _literal_value(toks: list[Tok]) -> Any:
    """单 token 字面量 → Python 值；否则 ``NO_DEFAULT``。"""
    toks = [t for t in toks if t.kind != "nl"]
    if len(toks) != 1:
        return NO_DEFAULT
    tok = toks[0]
    if tok.kind == "num":
        text = _py_number(tok.text)
        try:
            return int(text, 0) if not any(c in text for c in ".eE") else float(text)
        except ValueError:
            return NO_DEFAULT
    if tok.kind == "str":
        return _string_body([tok])
    if tok.text in {"true", "True"}:
        return True
    if tok.text in {"false", "False"}:
        return False
    return NO_DEFAULT


_INPUT_PATTERNS: tuple[tuple[str, str], ...] = (
    (r"readln\s*\(\s*\)\s*(?:!!?)?\s*", "str"),
    (r"readLine\s*\(\s*\)\s*(?:!!?)?\s*", "str"),
    (r"prompt\s*\(.*\)", "str"),
    (r"Console\.ReadLine\s*\(\s*\)", "str"),
    # `Integer.parseInt(readln())` / `Int64.parse(...)` / `int.Parse(Console.ReadLine())`
    (
        r"(?:int|Int32|Int64|Integer|long|Long)\s*\.\s*(?:parseInt|parse|Parse)"
        r"\s*\(\s*(?P<inner>.+)\s*\)",
        "int",
    ),
    (
        r"(?:double|Double|float|Float|decimal)\s*\.\s*(?:parse|Parse)"
        r"\s*\(\s*(?P<inner>.+)\s*\)",
        "float",
    ),
    # 构造式转换：Swift 的 `Int(readLine()!)`、Kotlin 的 `x.toInt()`
    (r"(?:Int|Int32|Int64|UInt|Long)\s*\(\s*(?P<inner>.+)\s*\)", "int"),
    # JS：`parseInt(prompt())` / `Number(prompt())` 在教材里都是"读个整数"，
    # 按 int 处理；真要小数就写 parseFloat，别指望它自己猜
    (r"parseInt\s*\(\s*(?P<inner>.+)\s*\)", "int"),
    (r"Number\s*\(\s*(?P<inner>.+)\s*\)", "int"),
    (r"(?:Double|Float)\s*\(\s*(?P<inner>.+)\s*\)", "float"),
    (r"parseFloat\s*\(\s*(?P<inner>.+)\s*\)", "float"),
    (r"[A-Za-z_]\w*\s*\.\s*toInt\s*\(\s*\)", "int"),
    (r"[A-Za-z_]\w*\s*\.\s*toDouble\s*\(\s*\)", "float"),
)


def _input_call_type(text: str) -> str | None:
    """`readln()` / `Integer.parseInt(readln())` 这类 → 输入类型。"""
    cleaned = text.strip()
    for pattern, kind in _INPUT_PATTERNS:
        match = re.fullmatch(pattern, cleaned)
        if not match:
            continue
        inner = match.groupdict().get("inner")
        if inner:
            # `int(x)` 里的 x 本身也得是输入，否则 `int("5")` 会被误判成输入
            if _input_call_type(inner) is None:
                return None
        return kind
    # Kotlin `readLine()!!.toInt()`（`!!` 已经被 _expr 丢掉，所以这里可选）
    kotlin = re.fullmatch(
        r"(?:readln|readLine)\s*\(\s*\)\s*(?:!!?\s*)?\.to(Int|Long|Double|Float)\s*\(\s*\)",
        cleaned,
    )
    if kotlin:
        return "int" if kotlin.group(1) in {"Int", "Long"} else "float"
    return None


# ---------------------------------------------------------------- 能力边界总览


class Blocker(NamedTuple):
    """一处「代码是合法的、但流程图表达不了」的写法。"""

    line: int
    code: str
    why: str
    how: str


#: 出现在 `]` 后面就等于"在改数组某一位"的操作符
_ARRAY_WRITE_OPS = frozenset({"=", "+=", "-=", "*=", "/=", "%=", "//="})

#: 无条件不支持的关键字 → (为什么画不出, 怎么改)。
#: 只收"十门语言都没有对应图元"的构造；依赖上下文的写法（`&n` 取地址、`cin >>`
#: 里的 `>>`）由解析器按上下文判断，不能在这里一刀切。
_HARD_KEYWORDS: dict[str, tuple[str, str]] = {
    "break": (
        "循环里提前跳出 —— 流程图的循环只有一条回边，没有「跳出去」这个动作",
        "把跳出条件并进 while / if 的条件里，或者用一个标志变量控制",
    ),
    "continue": (
        "跳过本轮、直接进入下一轮 —— 同样没有「跳转」这个动作",
        "把本轮剩下的步骤放进 `if (还能继续)` 里",
    ),
    "switch": (
        "多分支跳转 —— 流程图只有 if 的「是 / 否」两条出口",
        "改写成 if / else if 链，每一层还是一个判断框",
    ),
    "goto": ("任意跳转", "改写成顺序 + 循环"),
    "do": (
        "先做一遍再判断的循环",
        "改写成 while，并把这第一遍单独写一次（判断位置换了，不能直接套）",
    ),
    "sizeof": (
        "编译期算长度，运行时没有这个动作",
        "直接把长度写成数字，或者先算好赋给一个变量",
    ),
    "throw": ("抛异常", "把失败的分支写成 if，用返回值表示成功 / 失败"),
    "try": ("异常捕获", "把可能失败的分支写成 if，用返回值表示成功 / 失败"),
    "catch": ("异常捕获", "把可能失败的分支写成 if，用返回值表示成功 / 失败"),
    "finally": ("异常收尾", "把收尾步骤直接写在流程最后"),
    "defer": ("延迟执行", "把这段代码直接挪到函数末尾"),
}


def scan_blockers(source: str, toks: list[Tok], dialect: Dialect) -> list[Blocker]:
    """一次找出**所有**挡路的写法，而不是撞到第一处就报错。

    撞到第一处就抛，用户改完一行再粘一次又冒出一行 —— 这不叫排查，叫抽卡。
    而且第一处往往只是个解析漏洞，报出来的话跟用户真正想问的东西（"我代码
    明明是对的"）完全对不上。

    范围限定：**只扫会被读的部分** —— 入口函数、被调用的函数、顶层语句。
    没被调用的函数整段不进图，扫它只会制造噪音。
    """
    lines = (source or "").split("\n")
    parser = _Parser(toks, dialect)
    funcs = parser._find_functions()
    entry = _entry_name(parser, funcs)
    if entry is None:
        return []  # 连入口都定不下来（没有 main、又多个函数）：让解析器去解释
    calls = _call_sites(toks, funcs, parser)

    read_spans: list[tuple[int, int]] = []
    mute_spans: list[tuple[int, int]] = []
    for name, _params, open_idx, close_idx in funcs:
        end = parser._match_brace(open_idx)
        span = (_definition_start(toks, close_idx), end if end is not None else len(toks) - 1)
        if name == entry or name in calls:
            read_spans.append(span)
        else:
            mute_spans.append(span)

    def visible(idx: int) -> bool:
        if any(lo <= idx <= hi for lo, hi in mute_spans):
            return False
        return True

    found: dict[tuple[int, str], Blocker] = {}
    for i, tok in enumerate(toks):
        if tok.kind != "id" or tok.text == "" or not visible(i):
            continue
        hard = _HARD_KEYWORDS.get(tok.text)
        if hard is not None:
            why, how = hard
            found.setdefault(
                (tok.line, tok.text),
                Blocker(tok.line, _source_line(lines, tok.line), f"{tok.text}：{why}", how),
            )
            continue
        if _array_write_at(toks, i, dialect):
            found.setdefault(
                (tok.line, "array"),
                Blocker(
                    tok.line,
                    _source_line(lines, tok.line),
                    "原地改数组的某一格（下标赋值 `arr[i] = x`）—— "
                    "一个赋值框只给一个变量整体赋值，画不出「改第 j 个格子」",
                    "改成整份数组的赋值（`arr = [...]`），或者用两个临时变量交换",
                ),
            )

    for name, call_idx in calls.items():
        if name == entry:
            continue
        line = _definition_line(toks, funcs, name)
        found.setdefault(
            (line, name),
            Blocker(
                line,
                _source_line(lines, line),
                f"自定义函数 {name} 不会展开 —— 图只画入口那一层，"
                f"第 {toks[call_idx].line} 行的调用在图上没有对应的框，"
                "排序 / 计算的整段过程会从图里消失",
                "把函数体整段搬进 main；或者整份文件只留这一个函数，它就自动是入口。"
                "搬进去之后，函数体里被标出来的那几处也得一起改",
            ),
        )

    return _merge_same_kind(sorted(found.values(), key=lambda b: (b.line, b.why)))


def _merge_same_kind(items: list[Blocker]) -> list[Blocker]:
    """同一种写法只讲一遍。

    `arr[j] = x` 在排序里会出现好几行，逐行列出来只是噪音；把后面的行号并进
    第一条，用户既知道"是什么问题"，也知道"一共几处"。
    """
    first: dict[str, Blocker] = {}
    extra: dict[str, list[int]] = {}
    for blocker in items:
        if blocker.why in first:
            extra.setdefault(blocker.why, []).append(blocker.line)
        else:
            first[blocker.why] = blocker
    out: list[Blocker] = []
    for why, blocker in first.items():
        more = extra.get(why, [])
        if more:
            joined = "、".join(str(n) for n in more[:6])
            blocker = blocker._replace(why=f"{why}（第 {joined} 行还有同类写法）")
        out.append(blocker)
    return sorted(out, key=lambda b: b.line)


def _entry_name(parser: _Parser, funcs: list[tuple[str, list[Param], int, int]]) -> str | None:
    """这次会从哪儿开始读。``None`` = 定不下来（交给解析器报「没有 main」）。"""
    mains = [f[0] for f in funcs if parser._is_main(f[0])]
    if mains:
        return mains[0]
    if len(funcs) == 1 and parser._is_sole_definition(funcs[0][2]):
        return funcs[0][0]
    if funcs and parser._statements_after_last_function(funcs):
        return ""  # 顶层脚本：没有函数入口
    if not funcs:
        return ""
    return None


def _definition_start(toks: list[Tok], close_idx: int) -> int:
    """参数表的 `)` → 函数名前面那个位置（用来把整条定义标成"不读"）。"""
    depth = 0
    k = close_idx
    while k >= 0:
        if toks[k].text == ")":
            depth += 1
        elif toks[k].text == "(":
            depth -= 1
            if depth == 0:
                return max(0, k - 1)
        k -= 1
    return 0


def _call_sites(
    toks: list[Tok], funcs: list[tuple[str, list[Param], int, int]], parser: _Parser
) -> dict[str, int]:
    """函数名 → 第一次被调用的 token 下标。定义自己那一处不算调用。"""
    if not funcs:
        return {}
    own: dict[str, tuple[int, int]] = {}
    for name, _params, open_idx, close_idx in funcs:
        end = parser._match_brace(open_idx)
        own[name] = (_definition_start(toks, close_idx), end if end is not None else len(toks))
    out: dict[str, int] = {}
    for i, tok in enumerate(toks):
        if tok.kind != "id" or tok.text not in own:
            continue
        if i + 1 >= len(toks) or toks[i + 1].text != "(":
            continue
        lo, hi = own[tok.text]
        if lo <= i <= hi:
            continue  # 自己的定义 / 函数体内部
        out.setdefault(tok.text, i)
    return out


def _definition_line(toks: list[Tok], funcs: list[tuple[str, list[Param], int, int]], name: str) -> int:
    for func_name, _params, open_idx, _close in funcs:
        if func_name == name:
            return toks[open_idx].line
    return 1


def _array_write_at(toks: list[Tok], i: int, dialect: Dialect) -> bool:
    """``arr[j] = x`` / ``a[i] += 1``：读下标可以，写下标不行。"""
    j = i + 1
    if j >= len(toks) or toks[j].text != "[":
        return False
    while j < len(toks) and toks[j].text == "[":
        depth = 0
        while j < len(toks):
            if toks[j].text in {"[", "(", "{"}:
                depth += 1
            elif toks[j].text in {"]", ")", "}"}:
                depth -= 1
                if depth == 0:
                    j += 1
                    break
            j += 1
        else:
            return False
    if j >= len(toks) or toks[j].text not in _ARRAY_WRITE_OPS:
        return False
    # `int arr[3] = {…};` 里的 arr 是"被声明的名字"，不是"改数组"
    return not _declaration_before(toks, i, dialect)


def _declaration_before(toks: list[Tok], i: int, dialect: Dialect) -> bool:
    """从下标 i 往前找语句开头，判断这条语句是不是声明。"""
    k, depth = i - 1, 0
    while k >= 0:
        text = toks[k].text
        if text in {")", "]", "}"}:
            depth += 1
        elif text in {"(", "[", "{"}:
            if depth == 0:
                break
            depth -= 1
        elif depth == 0 and text == ";":
            break
        k -= 1
    first = k + 1
    while first < i and toks[first].kind == "nl":
        first += 1
    if first >= i:
        return False
    head = toks[first]
    return head.kind == "id" and (head.text in dialect.types or head.text in dialect.decl_words)


def _source_line(lines: list[str], lineno: int) -> str:
    text = lines[lineno - 1].strip() if 0 < lineno <= len(lines) else ""
    return text if len(text) <= 72 else text[:69] + "…"


def _blockers_message(blockers: list[Blocker]) -> str:
    """把一组 Blocker 拼成一条「不是你的代码错」的说明。

    没有行号（``line=None``）：这条报错本身已经是完整说明，不需要再挂某一行。
    """
    head = (
        f"这段代码本身没有语法问题 —— 是流程图表达不了下面这 {len(blockers)} 处。"
        "工具只画「开始 → 顺序 → 判断 → 循环 → 结束」这一套骨架，"
        "骨架外的写法只能报错，不会硬画一张看着像、跑起来不对的图。"
    )
    items = [
        f"· 第 {b.line} 行：{b.code}\n  为什么画不出：{b.why}\n  怎么改：{b.how}"
        for b in blockers
    ]
    tail = "改掉这几处再粘一次；也可以只粘贴能画的那一段（比如 main 里的输入输出流程）。"
    return "\n\n".join([head, "\n\n".join(items), tail])


def parse(source: str, dialect: Dialect) -> tuple[list[Any], list[Param], str]:
    """源码 → (中间语句, 入口参数, 图名)。"""
    if not (source or "").strip():
        raise CodeReadError(f"没有可转换的代码：先粘贴一段 {dialect.name} 代码。")
    toks = tokenize(source, dialect)
    blockers = scan_blockers(source, toks, dialect)
    if blockers:
        raise CodeReadError(_blockers_message(blockers))
    return _Parser(toks, dialect).parse_program()
