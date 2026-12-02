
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
    text: str | None = None
    type: str | None = None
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
