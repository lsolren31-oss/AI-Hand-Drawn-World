"""代码 → 流程图（B14）：**多语言门面**。

这是"手绘 / 文字 → 图"的**反方向**：把已经写好的代码还原成一张流程图，
好让同一套 IR 继续走执行回放、逻辑诊断、代码生成这三条链路。

## 三条流水线，一个出口

    源码 ──▶ 中间语句（inputs/code_stmt.py）──▶ IR 节点（inputs/code_build.py）

- **Python** 走标准库 ``ast``（``inputs/code_python.py``），精确、不打折；
- **花括号语言**（C / C++ / Java / Go / 仓颉 / JS / C# / Rust / Kotlin / Swift）
  走自写的词法 + 递归下降子集解析（``inputs/code_brace.py``），语言差异全在
  ``inputs/code_dialects.py`` 的表里；
- 后半段**只有一份**：判断怎么拆两路、循环体怎么回边、``return`` 怎么接到 END，
  这些就是全部语义，抄错一份就是"看着能画、跑出来是错的"。

## 只做"教学子集"，读不懂就报错

流程图 IR 能表达的是**控制流骨架**：顺序、判断、循环、输入输出。没有对象、
没有模块、没有异常传播。所以只认这些写法：

| 源码 | 图上的节点 |
|---|---|
| 变量声明 / 赋值 / `+=` / `++` | `PROCESS` |
| `if / else if / else` | `CONDITION` + 两条出边 `True` / `False` |
| `while` | `WHILE`，体末回边 |
| 计数 `for` | `FOR`（一律折成 `range(...)`） |
| `printf` / `cout <<` / `System.out.println` / `fmt.Println` / `print` | `OUTPUT` |
| `scanf` / `cin >>` / `sc.nextInt()` / `fmt.Scan` / `readln()` | `INPUT` |
| `return 值` | `OUTPUT` + 结束 |

**刻意不支持**：`break` / `continue`（IR 里没有"跳转"）、`switch`、`try`、
`do/while`、类、函数式、指针算术、位运算、三目运算符。表达式层面还受
``engines.expression`` 的白名单约束（没有属性访问、没有 f-string），
越界同样报错并指到行号。

**为什么不"猜着画"**：一张看起来完整、语义却错的图，比一句"第 7 行不支持"
危险得多——用户会拿着它去执行、去演示。源码是精确的，读不懂就说明真读不懂。

## 已知取舍

- `return` 在流程图里没有对应语义，被降级成"输出 + 结束"。
- `Provenance.source` 是 D1 冻结的 ``Literal["text","sketch","canvas","manual"]``，
  没有 ``code`` 取值，这里复用 ``manual``（"人手提供的结构"）。等 IR v2 再加。
- 表达式只做**语法翻译**（``&&``→``and``），不做语义翻译：``a / b`` 在 C 里是
  整除、在 Python 里是真除，这里保持原样，不偷偷改程序的意思。
"""

from __future__ import annotations

from typing import Any

from inputs import code_brace, code_dialects, code_python
from inputs.code_build import Builder, CodeReadError
from inputs.code_stmt import Param
from ir import Domain, FlowGraph

__all__ = ["CodeReadError", "to_graph"]

#: ``language`` 参数里表示"Python"的写法
_PYTHON_ALIASES = frozenset({"python", "py", "python3", "py3"})


def to_graph(
    source: str,
    domain: Domain = Domain.FLOWCHART,
    language: str | None = None,
) -> FlowGraph:
    """源码 → ``FlowGraph``（结构已校验、位置已排版）。

    - ``language``：``None`` / ``"auto"`` 时自动判断；也可以写 ``python``、
      ``c``、``cpp``、``java``、``go``、``cangjie``（别名见
      ``inputs/code_dialects._ALIASES``）。
    - 只在 ``flowchart`` 域工作：工作流是任务编排（并行 / 人工审批 / 重试），
      普通代码里推不出这些语义，硬转会造出一张只有顺序边的假工作流。
    """
    if domain is not Domain.FLOWCHART:
        raise CodeReadError(
            "代码转流程图只支持「流程图」输出类型。"
            "工作流是任务编排（并行、人工审批、重试），普通代码里没有这些语义。"
        )
    if not (source or "").strip():
        raise CodeReadError("没有可转换的代码：先把源码粘进来。")

    stmts, params, name = _parse(source, language)
    return Builder(name).build(stmts, params)


def _parse(source: str, language: str | None) -> tuple[list[Any], list[Param], str]:
    """按语言分派到对应的读取器。"""
    chosen = (language or "auto").strip().lower()
    if chosen in {"auto", "自动", ""}:
        if code_dialects.looks_like_python(source):
            return code_python.parse(source)
        dialect = code_dialects.detect(source)
        if dialect is not None:
            return code_brace.parse(source, dialect)
        # 两边都不像：先按 Python 试一把（合法的一行式 Python 会命中），
        # 真不行再报"请选语言"——那条信息比一句 SyntaxError 有用得多
        try:
            return code_python.parse(source)
        except CodeReadError:
            raise code_dialects.resolve(None, source) from None

    if chosen in _PYTHON_ALIASES:
        return code_python.parse(source)
    return code_brace.parse(source, code_dialects.resolve(chosen, source))
