"""文字描述 → IR 规划（C）。**纯函数，不依赖 Streamlit**，mock 与测试都可直接调用。

## 为什么要单独一个模块

mock 最初的做法是"整句话里出现某个关键词就返回那张样例图"：::

    _TEXT_RECIPES = ((("偶数", "奇数", "奇偶", "判断"), "odd_even"), ...)

于是 ``可以画出来圆，圆的面积，面积公式是：面积 = 3.14*r*r`` 里出现了一个
"判断"以外的字也好、只是凑巧带了"判断"也好，整句话就被劫持成「判断奇偶数」。
用户看到的图和他说的话毫无关系 —— 这不是"识别不准"，是**根本没读**。

这里改成先做**结构化解析**：把 ``变量 = 表达式`` 抽出来，按
「输入 → 计算 → 输出」拼一张真图。抽不到赋值语句才退回样例剧本。

## 解析规则（刻意保守）

- 只认 ``名字 = 表达式``，名字必须满足 Python 标识符规则（中文名合法，``面积`` OK）
- 全角符号先归一化：``＝ ＊ × ÷ － ＋ （ ）``
- 表达式在中文标点处截断（``，。；：``）
- 表达式里出现、但没被赋过值的名字 = **输入变量**
- 输出节点取最后一个被赋值的变量

支持的输入示例::

    可以画出来圆，圆的面积，面积公式是：面积 = 3.14*r*r
    单价 = 100
    总价 = 单价 * 数量
    y＝（x＋1）×2

不支持的（会退回样例剧本或最小模板）：纯散文、循环/分支的自然语言描述
（"如果…否则…" 需要真正的控制流解析，属于 A 组的 parser 范围）。
"""

from __future__ import annotations

import ast
import keyword
import re
from typing import Any, Final

from ir.flow_ir import Domain, FlowGraph, parse_graph

__all__ = [
    "build_plan_payload",
    "extract_assignments",
    "free_variables",
    "normalize",
    "plan_from_text",
    "referenced_names",
]

#: 表达式在这些字符处截断（中文标点 + 换行）
_TERMINATORS: Final[str] = "，,。;；\n\r\t、：:"

#: 全角 → 半角（用户手打公式几乎不会切输入法）
_TRANS: Final[dict[int, str]] = str.maketrans(
    {
        "＝": "=",
        "＋": "+",
        "－": "-",
        "＊": "*",
        "×": "*",
        "✕": "*",
        "÷": "/",
        "／": "/",
        "（": "(",
        "）": ")",
        "［": "[",
        "］": "]",
        "，": ",",
        "％": "%",
    }
)

#: 表达式里这些名字不算"输入变量"（字面量 / 白名单函数 / 关键字）
_NOT_VARIABLES: Final[frozenset[str]] = frozenset(
    {
        "True",
        "False",
        "None",
        "and",
        "or",
        "not",
        "in",
        "is",
        "if",
        "else",
        # engines.expression.SAFE_FUNCTIONS 的白名单
        "abs",
        "all",
        "any",
        "bool",
        "float",
        "int",
        "len",
        "max",
        "min",
        "range",
        "round",
        "sorted",
        "str",
        "sum",
    }
)

#: 标识符切片（ASCII 名 + 中文名都会命中；不以数字开头，所以 3.14 不会被切出来）
_IDENT: Final[re.Pattern[str]] = re.compile(r"[A-Za-z_\u4e00-\u9fff][\w\u4e00-\u9fff]*")

#: 横向步长 / 纵向间距，和 components.graph_svg 的节点尺寸配套
_STEP_X: Final[float] = 200.0
_STEP_Y: Final[float] = 104.0
_MID_Y: Final[float] = 150.0


# ---------------------------------------------------------------- 文本处理


def normalize(text: str) -> str:
    """全角转半角 + 去零宽字符。**不改中文标点**，它们是截断依据。"""
    return (text or "").translate(_TRANS).replace("\u200b", "")


def _parsable(expr: str) -> bool:
    """能不能当 Python 表达式解析（借 stdlib 的语法规则，不引 engines）。"""
    try:
        ast.parse(expr, mode="eval")
    except SyntaxError:
        return False
    return True


def _trim_to_expression(expr: str) -> str | None:
    """把尾巴上的中文说明削掉：``i + 1 累加`` → ``i + 1``。

    削到最后一个能解析的前缀为止；一个都解析不了就当这句话没有赋值。
    """
    if _parsable(expr):
        return expr
    parts = expr.split()
    while parts:
        parts.pop()
        candidate = " ".join(parts).strip()
        if candidate and _parsable(candidate):
            return candidate
    return None


def _is_word_char(ch: str) -> bool:
    return ch.isalnum() or ch == "_" or "\u4e00" <= ch <= "\u9fff"


def extract_assignments(text: str) -> list[tuple[str, str]]:
    """抽出所有 ``变量 = 表达式``，保持出现顺序。

    不用正则硬啃，是因为要排除 ``==`` / ``>=`` / ``!=`` 这些比较运算符 ——
    手写一个字符扫描比嵌套 lookbehind 好读，也好改。
    """
    src = normalize(text)
    found: list[tuple[str, str]] = []
    i = 0
    while i < len(src):
        if src[i] != "=":
            i += 1
            continue

        prev = src[i - 1] if i else ""
        nxt = src[i + 1] if i + 1 < len(src) else ""
        # ==  /  >=  /  <=  /  !=  /  +=  —— 都不是赋值
        if prev in "=<>!+-*/%" or nxt in "=<>":
            i += 1
            continue

        # 往回找变量名
        j = i - 1
        while j >= 0 and src[j] in " \t":
            j -= 1
        k = j
        while k >= 0 and _is_word_char(src[k]):
            k -= 1
        var = src[k + 1 : j + 1]

        # 往后取表达式，到中文标点/换行为止
        f = i + 1
        while f < len(src) and src[f] in " \t":
            f += 1
        e = f
        while e < len(src) and src[e] not in _TERMINATORS:
            e += 1
        expr = src[f:e].strip().rstrip("。.")

        if var.isidentifier() and not keyword.iskeyword(var) and expr:
            trimmed = _trim_to_expression(expr)
            if trimmed:
                found.append((var, trimmed))
        i = e if e > i else i + 1
    return found


def referenced_names(expression: str) -> list[str]:
    """表达式里引用到的变量名（去掉字面量、白名单函数和关键字）。"""
    names: list[str] = []
    for token in _IDENT.findall(expression or ""):
        if token in _NOT_VARIABLES or token in names:
            continue
        if keyword.iskeyword(token):
            continue
        names.append(token)
    return names


def free_variables(assignments: list[tuple[str, str]]) -> list[str]:
    """表达式里用到、但全程没被赋过值的名字（= 需要用户输入的量）。"""
    assigned = {var for var, _ in assignments}
    names: list[str] = []
    for _, expr in assignments:
        for token in referenced_names(expr):
            if token not in assigned and token not in names:
                names.append(token)
    return names


# ---------------------------------------------------------------- 拼图


def build_plan_payload(text: str) -> dict[str, Any] | None:
    """把一句描述拼成 IR JSON dict；解析不出赋值语句时返回 ``None``。"""
    assignments = extract_assignments(text)
    if not assignments:
        return None

    free = free_variables(assignments)
    nodes: list[dict[str, Any]] = [
        {"id": "start", "kind": "START", "label": "开始", "position": {"x": 0.0, "y": _MID_Y}}
    ]
    edges: list[dict[str, Any]] = []
    variables: dict[str, Any] = {}

    # ---- 输入层：多个输入纵向排开，都从 START 出发
    tails: list[str] = ["start"] if not free else []
    for idx, name in enumerate(free, start=1):
        node_id = f"in{idx}"
        offset = idx - (len(free) + 1) / 2
        nodes.append(
            {
                "id": node_id,
                "kind": "INPUT",
                "label": f"输入 {name}",
                "params": {"var": name},
                "position": {"x": _STEP_X, "y": _MID_Y + offset * _STEP_Y},
            }
        )
        variables[name] = {"type": "float", "default": 3.0}
        edges.append({"from": "start", "to": node_id})
        tails.append(node_id)

    # ---- 计算层：按出现顺序串成链
    col = 2 if free else 1
    for idx, (var, expr) in enumerate(assignments, start=1):
        node_id = f"calc{idx}"
        statement = f"{var} = {expr}"
        nodes.append(
            {
                "id": node_id,
                "kind": "PROCESS",
                "label": statement,
                "params": {"assign": statement},
                "position": {"x": _STEP_X * col, "y": _MID_Y},
            }
        )
        for tail in tails:
            edges.append({"from": tail, "to": node_id})
        tails = [node_id]
        col += 1

    # ---- 输出层
    final_var = assignments[-1][0]
    nodes.append(
        {
            "id": "out",
            "kind": "OUTPUT",
            "label": f"输出 {final_var}",
            "params": {"expr": final_var},
            "position": {"x": _STEP_X * col, "y": _MID_Y},
        }
    )
    for tail in tails:
        edges.append({"from": tail, "to": "out"})
    nodes.append(
        {
            "id": "end",
            "kind": "END",
            "label": "结束",
            "position": {"x": _STEP_X * (col + 1), "y": _MID_Y},
        }
    )
    edges.append({"from": "out", "to": "end"})

    title = f"{final_var} = {assignments[-1][1]}"[:32]
    return {
        "schema_version": "1.0",
        "domain": Domain.FLOWCHART.value,
        "name": title,
        "nodes": nodes,
        "edges": edges,
        "variables": variables,
        "provenance": {"source": "text", "confidence": 0.88, "needs_review": False},
    }


def plan_from_text(text: str, *, domain: Domain = Domain.FLOWCHART) -> FlowGraph | None:
    """解析成功返回一张可跑的图，失败返回 ``None``（由调用方决定降级策略）。"""
    if domain is not Domain.FLOWCHART:
        # 工作流是任务编排，不是赋值链；硬套只会拼出一张假工作流
        return None
    payload = build_plan_payload(text)
    if payload is None:
        return None
    return parse_graph(payload)
