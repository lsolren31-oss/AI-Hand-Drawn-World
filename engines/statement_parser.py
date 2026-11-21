"""图上文字 → 可执行语句（**规则优先，不联网**）。

这一层解决的是"框里写的字到底算不算一条语句"。手绘图上的字有三类：

1. **能直接认的伪代码**：`S = S - 1`、`total += i`、`i++`、`面积 <- 3.14 * r * r`、
   `S < 0?` —— 归一化后就是合法 Python，不该为它花一次模型调用；
2. **说明性文字**：`得到一个方案`、`失败的尝试` —— 规则不可能猜出对应的赋值，
   交给模型（`engines.implementer`）；
3. **外部函数调用**：`going_down(S-1)` —— **本模块一律不认**，见下。

## 为什么不把 `going_down(S-1)` 当成调用

`engines.expression` 的执行白名单只允许 20 个内置函数，用户自定义函数一律拒绝
（拒绝的理由见该模块文档：属性链能翻出任意代码）。所以就算生成
`step7 = going_down(S - 1)`，执行也会报"不允许调用 going_down"。

要真跑起来，只有两条路：① 放开白名单（等于开门）；② 把递归展开成图上已有的步骤
——原图本来就把 `S-1`/`S-2`/`S-3` 三步画开了。这里选 ②：识别成
`S = S - 1` 这类赋值，模型兜底时也被要求只产出赋值语句。**代价**是"调用"这个
语义没保住，收益是生成的程序自包含、能跑、不会 NameError。

## 中文与手写习惯的归一化

`＝`→`=`、`←`/`<-`→`=`、`≥`/`≤`/`≠`/`×`/`÷`、`i++`/`i--`、判断里的单个 `=`
（`S=0?` 是"等于"不是赋值）。归一化放在这一层，**执行内核只认一种语法**
（与 docs/已知边界.md §2.1 #5 的口径一致）。
"""

from __future__ import annotations

import re
from dataclasses import dataclass

__all__ = [
    "ParsedStatement",
    "declare_names",
    "infer_default",
    "is_placeholder_assign",
    "iter_names",
    "looks_like_call",
    "normalize_condition",
    "parse_assignment",
    "parse_condition",
]

#: 手写判断里的单个 `=` 是"等于"：`S=0?` → `S == 0`。负向断言保住 `>=` `<=` `!=` `==`。
_SINGLE_EQUAL = re.compile(r"(?<![<>=!])=(?!=)")

#: 中文 / 手写符号 → Python 运算符
_SYMBOLS = {
    "＝": "=", "≥": ">=", "≤": "<=", "≠": "!=", "×": "*", "÷": "//", "＋": "+",
    "－": "-", "＊": "*", "／": "/", "（": "(", "）": ")",
}

#: 自增自减：纸上写 `i++` 的人不会写 `i += 1`
_STEP_RE = re.compile(r"^\s*([A-Za-z_]\w*)\s*(\+\+|--)\s*$")

#: 箭头赋值：`面积 <- 3.14*r*r`、`x ⇐ 1`
_ARROW_RE = re.compile(r"^\s*([A-Za-z_\u4e00-\u9fff][\w\u4e00-\u9fff]*)\s*(?:<-|←|⇐|<--)\s*(.+)$")

#: 赋值 / 增强赋值：目标可以是中文名（手写常用），值不能为空
_ASSIGN_RE = re.compile(
    r"^\s*([A-Za-z_\u4e00-\u9fff][\w\u4e00-\u9fff]*)\s*(\+=|-=|\*=|/=|//=|%=|\*\*=|=)\s*(\S.*)$"
)

#: 像函数调用：`going_down(S-1)`、`f(x)`。规则层**不认**，专门识别出来给调用方解释。
_CALL_RE = re.compile(r"^\s*[A-Za-z_]\w*\s*\(.*\)\s*$")

#: 条件里必须出现的比较 / 算术运算符；一个都没有就不算条件（`S=0` 归一成 `S==0` 后仍有）
_COND_OPS = re.compile(r"[<>=!%+\-*/]")


@dataclass(frozen=True)
class ParsedStatement:
    """一条归一化后的语句。

    ``text`` 是可直接写进 IR `params` 的文本（赋值语句或条件表达式），
    ``note`` 说明规则做了什么改动（给"补全报告"用，用户看得见）。
    """

    text: str
    note: str = ""


def _strip_noise(text: str) -> str:
    """去掉句末问号与装饰性标点，统一符号。判断要保留问号前的表达式，故只去尾部。"""
    cleaned = text or ""
    for src, dst in _SYMBOLS.items():
        cleaned = cleaned.replace(src, dst)
    cleaned = cleaned.strip()
    # 尾部的 ？? 。. 都是纸上的标点，不是语法
    return cleaned.rstrip("？?。.、,，；;：")


def normalize_condition(text: str) -> str:
    """把判断框里的字归一成表达式（`S=0?` → `S==0`）。"""
    expr = _strip_noise(text)
    return _SINGLE_EQUAL.sub("==", expr)


def parse_condition(text: str) -> ParsedStatement | None:
    """判断框文字 → 条件表达式；不像条件的返回 None。"""
    expr = normalize_condition(text)
    if not expr or not _COND_OPS.search(expr):
        return None
    note = "" if expr == (text or "").strip() else f"归一化为 {expr}"
    return ParsedStatement(expr, note)


def parse_assignment(text: str) -> ParsedStatement | None:
    """处理框文字 → 赋值语句；认不出返回 None（由模型兜底）。

    刻意 **不** 把纯表达式（`S-1`）猜成 `S = S-1`：猜错目标变量会静默改掉
    另一个变量的值，比留空更糟。
    """
    cleaned = _strip_noise(text)
    if not cleaned:
        return None

    step = _STEP_RE.match(cleaned)
    if step:
        name, op = step.group(1), step.group(2)
        assign = f"{name} {'+=' if op == '++' else '-='} 1"
        return ParsedStatement(assign, f"`{cleaned}` → `{assign}`")

    arrow = _ARROW_RE.match(cleaned)
    if arrow:
        target, value = arrow.group(1), arrow.group(2).strip()
        return ParsedStatement(f"{target} = {value}", f"`<-` 改为 `=`：`{target} = {value}`")

    match = _ASSIGN_RE.match(cleaned)
    if match:
        target, op, value = match.group(1), match.group(2), match.group(3).strip()
        if not value:
            return None
        # 处理框里写出 `S == 0` 是"比较"不是赋值，PROCESS 求值不了比较，
        # 硬当赋值会变成语法错——放弃，交给模型判断这一步到底干什么。
        if "==" in cleaned:
            return None
        assign = f"{target} {op} {value}"
        note = "" if assign == cleaned else f"归一化为 `{assign}`"
        return ParsedStatement(assign, note)

    return None


def looks_like_call(text: str) -> bool:
    """是否像外部函数调用（`going_down(S-1)`）——用来给用户一句人话解释。"""
    return bool(_CALL_RE.match(_strip_noise(text)))


#: 识别阶段的占位赋值：目标名是 `stepN`，右值是原文（`step2 = '得到一个方案'`）
_PLACEHOLDER_TARGET = re.compile(r"^\s*(step\d+)\s*=")


def is_placeholder_assign(text: str) -> bool:
    """是否是占位赋值——它语法合法但一步真计算都没有，界面要单独提示。"""
    return bool(_PLACEHOLDER_TARGET.match(text or ""))


#: 标识符（允许中文名：手写图里 `面积 = ...` 很常见）
_IDENT = re.compile(r"[A-Za-z_\u4e00-\u9fff][\w\u4e00-\u9fff]*")

#: 字符串字面量（含 f/r/b 前缀）：扫名字前先剔除，否则 `step = '得到一个方案'`
#: 会把中文内容当变量名。f-string 里的占位符也一并不认——白名单本来就不支持 f-string。
_LITERAL = re.compile(r"[fFrRbB]?'[^']*'|[fFrRbB]?\"[^\"]*\"")

#: 不该被当成变量的名字：字面量、关键字、内置函数
_NOT_VARIABLES = frozenset(
    "True False None and or not if else in is "
    "abs all any bool dict float int len list max min print range round set sorted str sum tuple".split()
)

#: 新变量的默认值（按右值形态猜，猜不到按整数）
_DEFAULTS: dict[str, object] = {"int": 0, "float": 0.0, "str": "", "bool": False}


def iter_names(text: str) -> list[str]:
    """列出语句/表达式里**像变量**的名字（剔掉字符串内容与内置名，保持出现顺序）。

    代码生成要据此判断"哪些变量是被读取的"——`step2 = '得到一个方案'` 里的中文
    是字符串内容、不是变量，不剔掉就会凭空多出一个函数参数。
    """
    seen: list[str] = []
    for name in _IDENT.findall(_LITERAL.sub("''", text or "")):
        if name in _NOT_VARIABLES or name in seen:
            continue
        seen.append(name)
    return seen


def declare_names(text: str, variables: dict[str, dict]) -> list[str]:
    """把语句里读到、但没声明的名字补进变量表（原地修改，返回新增的名字）。

    手绘图上**没有"声明变量"的地方**：`S=0?` 里的 S 是从外部进来的。
    E005 会把"用了没声明的变量"判成错误，不补的话一张读得完全正确的图也过不了校验。
    识别阶段拿不到类型，一律按整数 0 占位，用户在校正页能看到并改。
    """
    added: list[str] = []
    for name in iter_names(text):
        if name in variables:
            continue
        variables[name] = {"type": "int", "default": 0}
        added.append(name)
    return added



def infer_default(value_text: str) -> dict:
    """按右值形态猜一个变量声明（`'x'` → 文本、`1.5` → 小数、`True` → 是/否）。"""
    value = (value_text or "").strip()
    if len(value) >= 2 and value[0] in "'\"" and value[-1] == value[0]:
        kind = "str"
    elif value in ("True", "False"):
        kind = "bool"
    elif re.fullmatch(r"-?\d+\.\d*", value):
        kind = "float"
    else:
        kind = "int"
    return {"type": kind, "default": _DEFAULTS[kind]}

