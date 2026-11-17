"""子流程执行（A6）—— `SUBFLOW` 节点与 ``tool="subflow"`` 共用的实现。

## 子图从哪来

`SUBFLOW` 节点只写 ``params: {"ref": "xxx"}``，**不负责加载**——加载是调用方的事：

```python
AppService().execute(workflow, inputs, subflows={"xxx": sub_graph})
```

这样引擎不碰文件系统，也不依赖 C 的项目存储方案（C8 还没定）。
等 C8 完成后，界面把加载好的图从 ``subflows`` 传进来即可，引擎不用改。

## 输入与输出

- 输入：``params["inputs"]`` 是个字典，值为 ``"$变量名"`` 时从当前上下文取值，
  否则当字面量（与 GitHub Actions 的 ``${{ }}`` 思路一致，但更简单）。
- 输出：子图的 ``outputs`` 原样返回；若给了 ``params["output_var"]``，
  再整体写入当前变量环境，方便后续节点用 ``result.xxx`` 之类继续处理。
"""

from __future__ import annotations

from typing import Any

from engines.errors import NodeExecutionError
from ir.flow_ir import Node
from ir.registry import ExecutionContext

#: 子流程嵌套上限（防止 A → B → A 的循环引用把进程拖死）
MAX_SUBFLOW_DEPTH = 10


def run_subflow(node: Node, ctx: ExecutionContext) -> dict[str, Any]:
    """执行子图并返回其 ``outputs``。失败抛 `NodeExecutionError`（消息带节点 id）。"""
    ref = node.params.get("ref") or node.params.get("flow_id")
    if not isinstance(ref, str) or not ref.strip():
        raise NodeExecutionError(
            f"节点 {node.id}(SUBFLOW) 缺少参数 ref|flow_id；当前 params 为 "
            f"{sorted(node.params) or '<空>'}"
        )
    ref = ref.strip()

    subflows = getattr(ctx, "subflows", None) or {}
    graph = subflows.get(ref)
    if graph is None:
        available = "、".join(sorted(subflows)) or "<无>"
        raise NodeExecutionError(
            f"节点 {node.id}(SUBFLOW) 找不到子流程 {ref!r}。"
            f"请通过 execute(..., subflows={{...}}) 传入（当前已提供：{available}）"
        )

    depth = int(getattr(ctx, "depth", 0))
    if depth >= MAX_SUBFLOW_DEPTH:
        raise NodeExecutionError(
            f"子流程嵌套超过 {MAX_SUBFLOW_DEPTH} 层（节点 {node.id}）："
            "疑似循环引用，请检查 subflows 的引用关系"
        )

    raw_inputs = node.params.get("inputs") or node.params.get("args") or {}
    if not isinstance(raw_inputs, dict):
        raise NodeExecutionError(
            f"节点 {node.id}(SUBFLOW) 的 inputs 必须是字典，当前为 {type(raw_inputs).__name__}"
        )
    inputs = {name: _resolve(value, ctx, node.id) for name, value in raw_inputs.items()}

    from engines.dispatch import run_graph  # 延迟 import：避免 dispatch ↔ handler 循环

    result = run_graph(graph, inputs, subflows=subflows, depth=depth + 1)
    if not result.success:
        raise NodeExecutionError(
            f"节点 {node.id}(SUBFLOW) 的子流程 {ref!r} 执行失败：{result.error}"
        )

    outputs = dict(result.outputs)
    output_var = node.params.get("output_var") or node.params.get("var")
    if isinstance(output_var, str) and output_var.strip():
        ctx.variables[output_var.strip()] = dict(outputs)
    return outputs


def _resolve(value: Any, ctx: ExecutionContext, node_id: str) -> Any:
    """``"$n"`` → 取变量 n；其他值原样当字面量。"""
    if isinstance(value, str) and value.startswith("$"):
        name = value[1:].strip()
        if not name:
            raise NodeExecutionError(
                f"节点 {node_id}(SUBFLOW) 的 inputs 里有空的 $ 引用"
            )
        if name not in ctx.variables:
            available = "、".join(sorted(ctx.variables)) or "<无>"
            raise NodeExecutionError(
                f"节点 {node_id}(SUBFLOW) 的 inputs 引用变量 {name!r} 不存在"
                f"（当前变量：{available}）"
            )
        return ctx.variables[name]
    return value


__all__ = ["MAX_SUBFLOW_DEPTH", "run_subflow"]
