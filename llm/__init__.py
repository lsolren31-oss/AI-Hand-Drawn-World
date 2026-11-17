"""LLM 封装包（B 负责）：客户端、schema、prompt。

``client.py`` 负责统一超时 / 重试 / 日志，key 从环境变量读（经 ``config.get_settings()``）；
``prompts/`` 存放 few-shot 样例（.md / .txt / .json）。
"""
