"""执行引擎包：flowchart 解释器、workflow DAG 调度器、诊断、代码生成、测试生成。

注意：本包 ``__init__`` 刻意不做任何重导出，避免 import 时拉起重依赖。
按需直接 ``from engines.execution_engine import ProgramInterpreter``。
"""
