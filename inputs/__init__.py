"""输入通道包（B 负责）：文字 / 手绘 / 代码 → FlowGraph。

对外契约（D1 冻结）::

    to_graph(text: str, domain: Domain) -> FlowGraph
    to_graph(image_bytes: bytes, domain: Domain) -> FlowGraph

代码通道（B14）另有一条，多一个可选的语言参数::

    inputs.code_reader.to_graph(source, domain, language=None) -> FlowGraph

    language 为 None / "auto" 时按特征词自动判断；Python 走标准库 ``ast``，
    其余九门花括号语言走 ``code_brace`` 的子集解析。语言差异全在
    ``code_dialects`` 一张表里 —— 加语言 = 加一行数据。
"""
