"""输入通道包（B 负责）：文字 / 手绘 → FlowGraph。

对外契约（D1 冻结）::

    to_graph(text: str, domain: Domain) -> FlowGraph
    to_graph(image_bytes: bytes, domain: Domain) -> FlowGraph
"""
