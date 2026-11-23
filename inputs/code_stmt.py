"""代码转图的**中间语句层**：语言无关的一层，夹在"某语言的语法树"和"IR 节点"之间。

## 为什么要多这一层

原来只有 Python 一条路，`ast` 走子直接产节点。加了 C / Java / Go / 仓颉之后
如果每个语言各写一套发射逻辑，拓扑规则（判断拆两路、循环体回边、return 接到
END、不可达语句跳过）就要维护 N 份 —— 而这几条是**全部语义所在**，抄错一份
就是"看着能画出图、跑出来是错的"。

所以分成三段：

    源码 ──词法/语法──▶ 中间语句（本模块）──发射──▶ IR 节点

- 前半段各语言自己写（Python 用 ``ast``，花括号语言用 ``code_brace``）；
- 后半段只有一份（``code_build.Builder``）；
- 本模块只定义"后半段需要知道什么"，因此故意做得很小。

## 约束

``expr`` / ``cond`` / ``range`` 里的字符串**必须是 Python 写法**：
表达式引擎（``engines.expression``）的白名单是按 Python 语法做的，
``&&`` 这种在翻译阶段就该换成 ``and``，不许漏到这里。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Final

__all__ = [
    "NO_DEFAULT",
    "Assign",
    "Declare",
    "For",
    "If",
    "Input",
    "Output",
    "Param",
    "Return",
    "While",
]


class _NoDefault:
    """字面量默认值的"没有"标记。

    不能用 ``None``：``x = None`` 是合法默认值，跟"源码里没给值"是两件事。
    """

    __slots__ = ()

    def __repr__(self) -> str:  # pragma: no cover - 只在调试里出现
        return "NO_DEFAULT"


NO_DEFAULT: Final = _NoDefault()


@dataclass(frozen=True, slots=True)
class Param:
    """函数参数 → INPUT 节点。

    没给 ``type`` 就是 ``any``。**不要**顺手补 ``default=None``：
    引擎会把 default 当初始值再按类型转，``int(None)`` 直接 InputError。
    """

    name: str
    type: str = "any"


@dataclass(frozen=True, slots=True)
class Assign:
    """一步赋值。``expr`` 是等号右边（不含变量名）。

    ``text`` 用于"整句本身就是合法赋值语句"的情况（``x += 1``）：
    引擎的赋值白名单认 ``+=``，拆成 ``x = x + 1`` 是多此一举。
    """

    var: str
    expr: str
    line: int
    #: 整句原文；给了就用它，忽略 ``var`` / ``expr``
    text: str | None = None
    #: 源码里显式写的类型（`int n = 5` 的 ``int``）；``None`` 表示让发射器按字面量推
    type: str | None = None
    #: 右边本身就是字面量时带上来，写进 ``variables[var]["default"]``
    literal: Any = NO_DEFAULT


@dataclass(frozen=True, slots=True)
class Declare:
    """只有声明、没有初始值（``int n;``）。

    不产节点：声明本身不是流程里的"一步"。但变量表要登记，否则
    ``n`` 会被当成未声明。
    """

    var: str
    type: str = "any"
    literal: Any = NO_DEFAULT
    line: int = 0


@dataclass(frozen=True, slots=True)
class Input:
    """从外部读一个值（``scanf`` / ``cin`` / ``Scanner`` / ``input()``）。"""

    var: str
    type: str = "any"
    line: int = 0


@dataclass(frozen=True, slots=True)
class Output:
    """打印一个值。"""

    expr: str
    line: int


@dataclass(frozen=True, slots=True)
class Return:
    """``return``：有值时降级成"输出 + 结束"，没值时直接跳到结束。"""

    expr: str | None
    line: int


@dataclass(frozen=True, slots=True)
class If:
    cond: str
    body: list[Any] = field(default_factory=list)
    orelse: list[Any] = field(default_factory=list)
    line: int = 0


@dataclass(frozen=True, slots=True)
class While:
    cond: str
    body: list[Any] = field(default_factory=list)
    line: int = 0


@dataclass(frozen=True, slots=True)
class For:
    """计数循环。``range`` 是一段 Python 的 ``range(...)`` 表达式。"""

    var: str
    range: str
    body: list[Any] = field(default_factory=list)
    line: int = 0
