"""工具适配器（A7）：http / delay / subflow 等外部动作的受控封装。

每个适配器实现统一签名::

    def __call__(node: Node, ctx: dict[str, Any]) -> Any

由 ``engines/workflow_scheduler`` 按 ``node.params["tool"]`` 查表调用。
"""
