"""控制流节点的 handler（A4 实现）。

签名统一为 ``(node: Node, ctx: ExecutionContext) -> Any``，返回值即节点产出：

- 普通节点返回产出值（可为 None）；
- 分支节点（`CONDITION` / `WHILE` / `FOR`）**返回 bool**，由解释器按 True/False 选出边。

handler 只做"单节点语义"，**不决定下一步去哪**——路由、`max_steps`、事件流都在
解释器（`engines/execution_engine.py`）里。这条边界必须守住，否则循环没法被
`max_steps` 兜住，也产生不出逐步事件。

错误处理约定：handler 内部把 `ExpressionError` / `AssignmentError` 统一包成
`NodeExecutionError`，消息里带节点 id —— 解释器只负责把它转成 failed 事件，
不用再猜是哪个节点出的问题。
"""

from __future__ import annotations

from typing import Any

from engines.context import INTERNAL_PREFIX
from engines.errors import (
    ExpressionError,
    MissingInputError,
    NodeExecutionError,
)
from engines.expression import evaluate, run_assignment
from ir.flow_ir import Node, NodeKind
from ir.registry import ExecutionContext, Handler

#: FOR 循环迭代状态在 variables 里的键前缀（用完即删）
_FOR_KEY_PREFIX = f"{INTERNAL_PREFIX}for_"

#: FOR 迭代的可迭代对象最长长度（防止 ``range(1, 10**9)`` 直接撑爆内存）
_MAX_ITER_ITEMS = 100_000

_MISSING = object()


# ==================== 工具 ====================


def _param(node: Node, *keys: str) -> Any:
    """按顺序取第一个存在的参数（用于 ``expr|value``、``var|name`` 这类别名）。"""
    for key in keys:
        if key in node.params:
            return node.params[key]
    return _MISSING


def _require_text(node: Node, name: str, value: Any) -> str:
    """参数必须是非空字符串，否则给出"该怎么写"的报错。"""
    if value is _MISSING:
        raise NodeExecutionError(
            f"节点 {node.id}({node.kind.value}) 缺少参数 {name}；"
            f"当前 params 为 {sorted(node.params) or '<空>'}"
        )
    if not isinstance(value, str):
        raise NodeExecutionError(
            f"节点 {node.id}({node.kind.value}) 的参数 {name} 必须是字符串，"
            f"当前是 {type(value).__name__}：{value!r}"
        )
    text = value.strip()
    if not text:
        raise NodeExecutionError(f"节点 {node.id}({node.kind.value}) 的参数 {name} 是空字符串")
    return text


def _eval(node: Node, ctx: ExecutionContext, expression: str) -> Any:
    """求值并包装错误，让消息里一定能看到节点 id。"""
    try:
        return evaluate(expression, ctx.variables)
    except ExpressionError as exc:
        raise NodeExecutionError(f"节点 {node.id}({node.kind.value}) 求值失败：{exc}") from exc


def _cond(node: Node, ctx: ExecutionContext) -> bool:
    """求值分支条件并转 bool（``expr`` / ``cond`` 两个别名都支持）。"""
    expression = _require_text(node, "expr|cond", _param(node, "expr", "cond"))
    return bool(_eval(node, ctx, expression))


# ==================== 端点 ====================


def handle_start(node: Node, ctx: ExecutionContext) -> Any:
    """起点：无操作，只作为入边锚点。"""
    return None


def handle_end(node: Node, ctx: ExecutionContext) -> Any:
    """终点：无操作。若给了 ``expr``，解释器会把它计入 outputs（见执行引擎）。"""
    return None


# ==================== 输入 / 输出 ====================


def handle_input(node: Node, ctx: ExecutionContext) -> Any:
    """输入：把值写入变量环境，返回写入的值。

    取值顺序（写在 A3 docstring 里的四条约定）：
    1. ``ctx.inputs[var]`` —— 外部传入（优先级最高，可覆盖默认值）；
    2. ``ctx.variables[var]`` —— 图里声明的 ``default``（构造上下文时已放好）；
    3. 都没有 → `MissingInputError`，**不静默给 None**。
    """
    var = _require_text(node, "var|name", _param(node, "var", "name"))

    if var in ctx.inputs:
        value = ctx.inputs[var]
    elif var in ctx.variables:
        value = ctx.variables[var]
    else:
        raise MissingInputError(
            f"节点 {node.id}(INPUT) 缺少输入 {var!r}：请在执行时提供该输入，"
            f"或在图的 variables 里为 {var!r} 声明 default"
        )

    ctx.variables[var] = value
    return value


def handle_output(node: Node, ctx: ExecutionContext) -> Any:
    """输出：求值 ``expr``（或直接取 ``value``），返回值由解释器收进 outputs。"""
    raw = _param(node, "expr", "value")
    if raw is _MISSING:
        raise NodeExecutionError(
            f"节点 {node.id}(OUTPUT) 缺少参数 expr|value；当前 params 为 "
            f"{sorted(node.params) or '<空>'}"
        )
    # 非字符串参数视为字面量（例如 JSON 里写 "value": 42）
    return _eval(node, ctx, raw) if isinstance(raw, str) else raw


# ==================== 计算 ====================


def handle_process(node: Node, ctx: ExecutionContext) -> Any:
    """处理：执行赋值语句，返回被赋的值（多条赋值时返回 ``{名字: 值}``）。"""
    statement = _require_text(node, "assign|expr|code", _param(node, "assign", "expr", "code"))
    try:
        updated = run_assignment(statement, ctx.variables)
    except ExpressionError as exc:  # 含 AssignmentError 子类
        raise NodeExecutionError(f"节点 {node.id}(PROCESS) 赋值失败：{exc}") from exc

    if len(updated) == 1:
        return next(iter(updated.values()))
    return updated


# ==================== 分支 ====================


def handle_condition(node: Node, ctx: ExecutionContext) -> bool:
    """条件判断：求值后返回 bool，解释器据此选 True/False 边。"""
    return _cond(node, ctx)


def handle_while(node: Node, ctx: ExecutionContext) -> bool:
    """条件循环：**只返回条件 bool，不在 handler 里循环**。

    每轮由解释器回到本节点重新求值，这样才能逐步出事件、才能被 `max_steps` 兜住。
    """
    return _cond(node, ctx)


def handle_for(node: Node, ctx: ExecutionContext) -> bool:
    """计数循环：首次进入求值 ``iter``（或 ``range``）并把游标置 0，此后每次返回 bool。

    语义（与 `WHILE` 对称）：True 边进循环体，循环体末尾回到本节点继续下一轮；
    迭代耗尽返回 False 并**删除内部状态**，这样同一个 FOR 节点再次进入时是全新一轮
    （嵌套 / 重入场景不会串状态）。

    迭代状态存 ``ctx.variables["__s2w_for_<id>"] = {"items": [...], "index": n}``，
    快照时由 `StateContext.snapshot()` 过滤掉，界面看不到。
    """
    var = _require_text(node, "var", _param(node, "var"))
    source = _param(node, "iter", "range")
    if source is _MISSING:
        raise NodeExecutionError(
            f"节点 {node.id}(FOR) 缺少参数 iter|range（如 `range(1, n+1)`）"
        )

    key = f"{_FOR_KEY_PREFIX}{node.id}"
    state = ctx.variables.get(key)

    if state is None:
        items = _materialize(node, ctx, source)
        state = {"items": items, "index": 0}
        ctx.variables[key] = state

    if state["index"] >= len(state["items"]):
        del ctx.variables[key]
        return False

    ctx.variables[var] = state["items"][state["index"]]
    state["index"] += 1
    return True


def _materialize(node: Node, ctx: ExecutionContext, source: Any) -> list[Any]:
    """把 ``iter`` 参数求值成列表（一次性展开，便于按下标推进与回看长度）。"""
    if isinstance(source, int):  # "range": 5 视为 range(5)，手写 JSON 更省事
        return list(range(source))
    if not isinstance(source, str):
        raise NodeExecutionError(
            f"节点 {node.id}(FOR) 的参数 iter|range 必须是字符串表达式或整数，"
            f"当前是 {type(source).__name__}"
        )

    value = _eval(node, ctx, source)
    if isinstance(value, int):
        value = range(value)
    try:
        items = list(value)
    except TypeError:
        raise NodeExecutionError(
            f"节点 {node.id}(FOR) 的 iter 表达式 {source!r} 求值结果不可迭代"
            f"（得到 {type(value).__name__}: {value!r}）"
        ) from None

    if len(items) > _MAX_ITER_ITEMS:
        raise NodeExecutionError(
            f"节点 {node.id}(FOR) 的迭代次数 {len(items)} 超过上限 {_MAX_ITER_ITEMS}，"
            "请缩小范围后再跑"
        )
    return items


#: kind → handler。新增控制流节点时在此登记。
HANDLERS: dict[NodeKind, Handler] = {
    NodeKind.START: handle_start,
    NodeKind.END: handle_end,
    NodeKind.INPUT: handle_input,
    NodeKind.OUTPUT: handle_output,
    NodeKind.PROCESS: handle_process,
    NodeKind.CONDITION: handle_condition,
    NodeKind.WHILE: handle_while,
    NodeKind.FOR: handle_for,
}
