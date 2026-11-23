"""语言方言表：一门语言"长什么样"全写在这里，解析器只看表。

## 为什么用表而不是每门语言一个解析器

C / C++ / Java / Go / 仓颉 / JS / C# / Rust / Kotlin / Swift 的**控制流骨架是同一个**：
`if (cond) { ... }`、`while`、计数 `for`、花括号块。真正变的只有四件事：

1. 语句怎么结束（`;` 还是换行）；
2. 怎么声明变量（`int n = 5` / `var n int` / `let n = 5`）；
3. 怎么打印（`printf` / `cout <<` / `System.out.println` / `fmt.Println` / `print`）；
4. 怎么读输入（`scanf` / `cin >>` / `Scanner` / `fmt.Scan` / `readln`）。

所以写**一个**子集解析器 + 一张表，加语言 = 加一行数据。这也是这份表存在的
唯一理由：解析器里不许出现"如果是 Java 就……"这种分支。

## 加一门新语言要填什么

- ``types``：类型关键字 → 引擎类型（``int`` / ``float`` / ``str`` / ``bool`` / ``any``）；
- ``print_calls`` / ``print_chain``：输出写法；``input_calls``：输入写法；
- ``stmt_end``：``";"`` 表示必须分号，``""`` 表示换行即结束。

填完先跑 ``tests/test_code_brace.py`` 里那组参数化样例，再加一份自己的。
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Final

__all__ = ["DIALECTS", "Dialect", "detect", "get", "names", "resolve"]


@dataclass(frozen=True, slots=True)
class Dialect:
    """一门语言的"方言特征"。解析器只读这些字段。"""

    key: str
    name: str
    #: 类型关键字 → 引擎类型。带修饰词（`unsigned int`）时取最后一个命中的词。
    types: dict[str, str] = field(default_factory=dict)
    #: 声明前缀关键字（`let` / `var` / `const` / `auto` / `val`）：出现即认为是声明
    decl_words: tuple[str, ...] = ("const", "static", "final", "let", "var", "val", "auto", "mut")
    #: 语句结束符：`;` 必需，或空串（换行即结束）
    stmt_end: str = ";"
    #: 直接调用的打印函数名
    print_calls: tuple[str, ...] = ("print", "println")
    #: `printf(fmt, ...)` 这类需要解析格式串的写法
    printf_style: bool = False
    #: 链式输出写法：`cout << x << endl`
    print_chain: tuple[str, ...] = ()
    #: 点号打印：`System.out.println(x)` / `fmt.Println(x)` / `console.log(x)`
    print_dotted: tuple[str, ...] = ()
    #: 读输入的函数名（括号调用）
    input_calls: tuple[str, ...] = ("input",)
    #: `cin >> n` 这类链式读入
    input_chain: tuple[str, ...] = ()
    #: 后缀读入：`sc.nextInt()` / `readLine()`
    input_suffixes: tuple[str, ...] = ()
    #: `range` 写法：`0..n`（含）、`0..<n`（不含）、`0 until n`
    inclusive_range: bool = True
    #: 主函数名（区分大小写之外的写法见 detect）
    main_names: tuple[str, ...] = ("main",)
    #: 函数参数是"名字 类型"（Go）还是"类型 名字"（C 系）
    param_name_first: bool = False
    #: 有这些关键字的行整行跳过（import / package / using …）
    skip_lines: tuple[str, ...] = ()


_C_TYPES: Final = {
    "int": "int", "long": "int", "short": "int", "unsigned": "int", "signed": "int",
    "size_t": "int", "ssize_t": "int", "int8_t": "int", "int16_t": "int",
    "int32_t": "int", "int64_t": "int", "uint8_t": "int", "uint16_t": "int",
    "uint32_t": "int", "uint64_t": "int", "uint": "int", "double": "float",
    "float": "float", "char": "str", "bool": "bool", "void": "any",
    "auto": "any", "string": "str", "String": "str",
}

_JAVA_TYPES: Final = {
    "int": "int", "long": "int", "short": "int", "byte": "int", "double": "float",
    "float": "float", "char": "str", "boolean": "bool", "String": "str",
    "var": "any", "void": "any", "Integer": "int", "Double": "float",
}

_GO_TYPES: Final = {
    "int": "int", "int8": "int", "int16": "int", "int32": "int", "int64": "int",
    "uint": "int", "uint8": "int", "uint32": "int", "uint64": "int",
    "float32": "float", "float64": "float", "string": "str", "bool": "bool",
    "rune": "str", "byte": "int",
}

#: 仓颉（Cangjie）：`Int64` / `Float64` / `Bool` / `String` / `Rune`
_CANGJIE_TYPES: Final = {
    "Int8": "int", "Int16": "int", "Int32": "int", "Int64": "int",
    "UInt8": "int", "UInt16": "int", "UInt32": "int", "UInt64": "int",
    "Float16": "float", "Float32": "float", "Float64": "float",
    "String": "str", "Bool": "bool", "Rune": "str", "Unit": "any",
}

_RUST_TYPES: Final = {
    "i8": "int", "i16": "int", "i32": "int", "i64": "int", "u8": "int",
    "u16": "int", "u32": "int", "u64": "int", "isize": "int", "usize": "int",
    "f32": "float", "f64": "float", "bool": "bool", "char": "str",
    "String": "str", "str": "str",
}

DIALECTS: Final[dict[str, Dialect]] = {
    "c": Dialect(
        key="c",
        name="C",
        types=_C_TYPES,
        decl_words=("const", "static", "unsigned", "signed", "register"),
        print_calls=("printf", "puts", "putchar"),
        printf_style=True,
        input_calls=("scanf", "getchar"),
        print_dotted=(),
        skip_lines=("include", "define", "pragma", "ifndef", "endif"),
    ),
    "cpp": Dialect(
        key="cpp",
        name="C++",
        types={**_C_TYPES, "string": "str", "auto": "any"},
        decl_words=("const", "static", "constexpr", "unsigned", "signed"),
        print_calls=("printf", "puts"),
        printf_style=True,
        print_chain=("cout", "std::cout", "cerr"),
        input_chain=("cin", "std::cin"),
        input_calls=("scanf",),
        skip_lines=("include", "define", "pragma", "using", "namespace"),
    ),
    "java": Dialect(
        key="java",
        name="Java",
        types=_JAVA_TYPES,
        decl_words=("final", "static", "public", "private", "protected"),
        print_calls=(),
        print_dotted=("System.out.println", "System.out.print", "System.out.printf"),
        input_suffixes=("nextInt", "nextLong", "nextDouble", "nextFloat", "next", "nextLine"),
        skip_lines=("import", "package"),
    ),
    "go": Dialect(
        key="go",
        name="Go",
        types=_GO_TYPES,
        decl_words=("var", "const"),
        stmt_end="",
        print_calls=(),
        print_dotted=("fmt.Println", "fmt.Print", "fmt.Printf"),
        input_calls=("fmt.Scan", "fmt.Scanln", "fmt.Scanf"),
        skip_lines=("package", "import"),
        main_names=("main",),
        param_name_first=True,
    ),
    "cangjie": Dialect(
        key="cangjie",
        name="仓颉",
        types=_CANGJIE_TYPES,
        decl_words=("let", "var", "const", "public", "private", "static"),
        # 仓颉的分号可省；`;` 也认，所以按"换行即结束"处理最宽容
        stmt_end="",
        print_calls=("print", "println"),
        input_calls=("readln", "readLine"),
        skip_lines=("import", "package", "macro", "extend"),
    ),
    "javascript": Dialect(
        key="javascript",
        name="JavaScript",
        types={
            "let": "any", "var": "any", "const": "any", "number": "float",
            "string": "str", "boolean": "bool",
        },
        decl_words=("let", "var", "const"),
        print_calls=(),
        print_dotted=("console.log", "console.info"),
        input_calls=("prompt",),
        inclusive_range=False,
        main_names=(),
    ),
    "csharp": Dialect(
        key="csharp",
        name="C#",
        types={**_JAVA_TYPES, "decimal": "float", "var": "any", "string": "str"},
        decl_words=("const", "static", "readonly"),
        print_calls=(),
        print_dotted=("Console.WriteLine", "Console.Write"),
        input_calls=("Console.ReadLine", "Console.Read"),
        skip_lines=("using", "namespace"),
        main_names=("Main",),
    ),
    "rust": Dialect(
        key="rust",
        name="Rust",
        types=_RUST_TYPES,
        decl_words=("let", "mut", "const"),
        stmt_end="",
        print_calls=(),
        # `println!("{}", x)` 走宏调用，单独一支
        print_dotted=("println!", "print!", "eprintln!"),
        inclusive_range=False,
        skip_lines=("use", "mod", "extern"),
    ),
    "kotlin": Dialect(
        key="kotlin",
        name="Kotlin",
        types={
            "Int": "int", "Long": "int", "Double": "float", "Float": "float",
            "String": "str", "Boolean": "bool", "var": "any", "val": "any",
        },
        decl_words=("val", "var"),
        stmt_end="",
        print_calls=("println", "print"),
        input_calls=("readLine",),
        # Kotlin 的 `1..n` 含右端（要靠 `until` 才不含）
        skip_lines=("import", "package"),
    ),
    "swift": Dialect(
        key="swift",
        name="Swift",
        types={
            "Int": "int", "Double": "float", "Float": "float", "String": "str",
            "Bool": "bool",
        },
        decl_words=("let", "var", "mutating"),
        stmt_end="",
        print_calls=("print",),
        input_calls=("readLine",),
        inclusive_range=False,
        skip_lines=("import",),
        main_names=(),
    ),
}

#: 别名 → 方言 key。用户在下拉里、在 ``--lang`` 里写什么都尽量认。
_ALIASES: Final[dict[str, str]] = {
    "c": "c", "c99": "c", "c11": "c", "clang": "c",
    "cpp": "cpp", "c++": "cpp", "cxx": "cpp", "cc": "cpp",
    "java": "java",
    "go": "go", "golang": "go",
    "cangjie": "cangjie", "cj": "cangjie", "仓颉": "cangjie",
    "js": "javascript", "javascript": "javascript", "node": "javascript",
    "ts": "javascript", "typescript": "javascript",
    "cs": "csharp", "c#": "csharp", "csharp": "csharp", "dotnet": "csharp",
    "rs": "rust", "rust": "rust",
    "kt": "kotlin", "kotlin": "kotlin",
    "swift": "swift", "ios": "swift",
}

#: 自动识别用的特征词。命中越多越像这门语言。
_SIGNALS: Final[dict[str, tuple[str, ...]]] = {
    "c": ("#include", "printf(", "scanf(", "int main(", "stdlib.h", "void main"),
    "cpp": ("#include <iostream>", "std::cout", "cout <<", "cin >>", "using namespace std"),
    "java": ("public class", "System.out.", "public static void main", "import java."),
    "go": ("package main", "func main()", "fmt.Print", "fmt.Scan", ":="),
    "cangjie": ("func main", "let ", "Int64", "println(", "readln("),
    "javascript": ("console.log", "function ", "const ", "let ", "=>"),
    "csharp": ("using System", "Console.Write", "namespace ", "static void Main"),
    "rust": ("fn main()", "println!", "let mut", "use std::"),
    "kotlin": ("fun main", "val ", "var ", "readLine()"),
    "swift": ("import Foundation", "func ", "let ", "guard let"),
}


def names() -> list[Dialect]:
    """界面上要展示的语言列表（按表里的顺序）。"""
    return list(DIALECTS.values())


def get(key: str) -> Dialect | None:
    return DIALECTS.get(_ALIASES.get((key or "").strip().lower(), ""))


def detect(source: str) -> Dialect | None:
    """按特征词猜语言。猜不出返回 ``None``，由调用方决定报什么错。

    **故意不猜 Python**：Python 走的是 ``ast``，识别不靠特征词。混进来只会
    让"`let x = 1` 到底是 JS 还是 Kotlin"这种歧义扩散到解析阶段。
    """
    text = source or ""
    best: tuple[int, str] | None = None
    for key, signals in _SIGNALS.items():
        score = sum(1 for sig in signals if sig in text)
        if score and (best is None or score > best[0]):
            best = (score, key)
    if best is None:
        return None
    dialect = DIALECTS.get(best[1])
    # 只有一个特征词时别硬猜：`let x = 1` 一门语言都不像
    return dialect if best[0] >= 2 or _only_one_is_decisive(text, best[1]) else None


def _only_one_is_decisive(text: str, key: str) -> bool:
    """单一特征就足以定性的语言（有独占关键字的那些）。"""
    exclusive = {
        "go": ("package main", "func main()"),
        "rust": ("fn main()", "println!"),
        "csharp": ("Console.Write",),
        "java": ("System.out.",),
        "cpp": ("std::cout", "cout <<"),
        # Swift 脚本跟 Kotlin / JS 长得几乎一样，只有这几个词是它独有的
        "swift": ("import Foundation", "guard let"),
    }
    return any(sig in text for sig in exclusive.get(key, ()))


def resolve(language: str | None, source: str) -> Dialect:
    """把用户选的语言（或 ``auto`` / ``None``）定成一份方言。

    解析不出来就报错，**不偷偷按 C 解析**：按错的语法读一遍源码，报出来的
    是一堆"第 3 行少了分号"这种噪声，用户会以为是自己的代码有问题。
    """
    from inputs.code_build import CodeReadError  # 局部 import：本模块不依赖 IR

    if language and language.strip().lower() not in {"auto", "自动", ""}:
        dialect = get(language)
        if dialect is None:
            raise CodeReadError(
                f"不认识的语言 {language!r}。可选：{', '.join(d.name for d in names())}"
            )
        return dialect

    dialect = detect(source)
    if dialect is None:
        raise CodeReadError(
            "没能判断这段代码是什么语言。请在上面的「语言」里选一下 —— "
            f"目前支持 {', '.join(d.name for d in names())}。"
        )
    return dialect


def looks_like_python(source: str) -> bool:
    """粗判 Python：有缩进块、没有分号结尾、没有花括号块。

    只用来给"自动识别"排序，不参与 Python 解析（那条路走 ``ast``）。
    """
    text = source or ""
    if not text.strip():
        return False
    has_brace_block = bool(re.search(r"\)\s*\{", text)) or bool(re.search(r"^\s*\{\s*$", text, re.M))
    has_semicolon_end = bool(re.search(r";\s*$", text, re.M))
    has_python_block = bool(re.search(r"^\s*(if|for|while|def|else|elif)\b.*:\s*$", text, re.M))
    return has_python_block or not (has_brace_block or has_semicolon_end)
