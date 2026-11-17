"""控制流节点的 handler（A4 填充）。

签名统一为 ``(node: Node, ctx: ExecutionContext) -> Any``，返回值即节点产出：

- 普通节点返回产出值（可为 None）；
- 分支节点（`CONDITION` / `WHILE` / `FOR`）**返回 bool**，由解释器按 True/False 选出边。

handler 只做"单节点语义"，**不决定下一步去哪**——路由、`max_steps`、事件流都在解释器里。
"""

from __future__ import annotations

from typing import Any

from ir.flow_ir import Node, NodeKind
from ir.registry import ExecutionContext, Handler


def handle_start(node: Node, ctx: ExecutionContext) -> Any:
    """起点：无操作，只作为入边锚点。"""
    return None


def handle_end(node: Node, ctx: ExecutionContext) -> Any:
    """终点：无操作，解释器见到 END 即终止并汇总 outputs。

    若 `node.params` 里给了 `expr`，A4 可选择把它也计入 outputs（当前留空）。
    """
    return None


def handle_input(node: Node, ctx: ExecutionContext) -> Any:
    """输入：把外部输入写入变量环境，返回写入的值。

    约定（A4 实现时遵循）：
    1. 变量名取 ``node.params["var"]``（或 ``name``）；
    2. 优先取 ``ctx.inputs[var]``；
    3. 缺失时取图里 ``variables[var]["default"]``；
    4. 都没有 → 报错说明"缺少输入 X"，不要静默给 None。
    """
    raise NotImplementedError("A4 待实现：INPUT handler（见上方 docstring 的四条约定）")


def handle_output(node: Node, ctx: ExecutionContext) -> Any:
    """输出：求值 ``params["expr"]``，返回结果由解释器收进 ``ExecutionResult.outputs``。"""
    raise NotImplementedError("A4 待实现：OUTPUT handler（求值 expr 并作为产出返回）")


def handle_process(node: Node, ctx: ExecutionContext) -> Any:
    """处理：执行赋值语句 ``params["assign"]``（兼容 ``expr`` / ``code``）。"""
    raise NotImplementedError("A4 待实现：PROCESS handler（调用 ctx.assign 执行赋值）")


def handle_condition(node: Node, ctx: ExecutionContext) -> bool:
    """条件判断：求值 ``params["expr"]``，返回 bool。解释器据此选 True/False 边。"""
    raise NotImplementedError("A4 待实现：CONDITION handler（ctx.evaluate 求值后转 bool）")


def handle_while(node: Node, ctx: ExecutionContext) -> bool:
    """条件循环：求值循环条件并返回 bool。

    **不要在这里做循环**——每轮由解释器回到本节点重新求值，
    这样才能产生逐步事件、才能被 `max_steps` 兜住死循环。
    """
    raise NotImplementedError("A4 待实现：WHILE handler（只返回条件 bool，循环由解释器驱动）")


def handle_for(node: Node, ctx: ExecutionContext) -> Any:
    """计数循环：初始化迭代器并取当前元素。

    建议实现方式：首次进入时把 `iter`（如 ``range(1, n+1)``）求值成列表存入
    ``ctx.variables["__for_<node.id>__"]``，之后每轮 next 一次；耗尽时返回哨兵值，
    由解释器判定走 False 边。具体协议由 A4 统一，此处只约束"handler 不自己循环"。
    """
    raise NotImplementedError("A4 待实现：FOR handler（迭代状态交由解释器驱动）")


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
