"""服务门面 —— 前后端唯一接缝（A 负责，A9）。

界面层（成员 C）只认本文件的 ``AppService``，不直接 import 任何后端内部模块。
当前为 **A1 骨架**：签名与文档第 4.5 节完全一致，方法体抛 ``NotImplementedError``。
实现在 A3~A9 逐步补齐，**签名不得变更**。

契约要点：
- 所有方法都必须能在不联网、无 key 的情况下被 import（不在模块级 import 重依赖）。
- 方法内部再 import 具体实现，避免 A/B 模块尚未就绪时门面整体不可用。
"""

from __future__ import annotations

from engines.types import ExecutionResult, Issue, TestReport
from ir.flow_ir import Domain, FlowGraph

__all__ = ["AppService"]


def _todo(task: str, owner: str) -> NotImplementedError:
    """构造统一的"未实现"异常，明确告诉调用方该等谁。"""
    return NotImplementedError(f"尚未实现（任务 {task}，负责人：{owner}）")


class AppService:
    """界面层唯一入口。

    C 的并行开发姿势：D2 先写 ``interface/mock_service.py`` 提供同名类，
    页面全部基于本类接口开发；D9 只改一行 import 即可切到真实实现。
    """

    # ---------- 输入 → IR ----------
    def create_from_text(self, text: str, domain: Domain) -> FlowGraph:
        """文字描述 → FlowGraph。"""
        raise _todo("B3 / B4", "成员 B")

    def create_from_image(self, image_bytes: bytes, domain: Domain) -> FlowGraph:
        """手绘图片 → FlowGraph（``provenance.needs_review`` 通常为 True）。"""
        raise _todo("B12", "成员 B")

    # ---------- 校验 / 执行 ----------
    def validate(self, graph: FlowGraph) -> list[Issue]:
        """逻辑诊断，返回问题列表（空列表 = 通过）。"""
        raise _todo("A8", "成员 A")

    def execute(self, graph: FlowGraph, inputs: dict) -> ExecutionResult:
        """执行图，返回带完整事件流的执行结果。

        实现于 A4：委派 ``engines.execution_engine.execute_graph``。
        结构性错误（workflow 域、节点未注册）会抛异常；运行期错误
        （表达式写错、缺输入）返回 ``success=False`` 并保留事件流。
        """
        from engines.execution_engine import execute_graph  # 延迟 import：门面保持轻量

        return execute_graph(graph, inputs or {})

    # ---------- 生成 ----------
    def generate_code(self, graph: FlowGraph) -> str:
        """生成可运行的 Python 代码文本。"""
        raise _todo("B5 / B6", "成员 B")

    def generate_tests(self, graph: FlowGraph) -> TestReport:
        """自动生成测试用例并跑完，返回测试报告。"""
        raise _todo("B7", "成员 B")

    # ---------- 存储 ----------
    def save_project(self, graph: FlowGraph, name: str) -> str:
        """保存项目，返回 project_id。"""
        raise _todo("C8", "成员 C")

    def load_project(self, project_id: str) -> FlowGraph:
        """按 project_id 加载项目。"""
        raise _todo("C8", "成员 C")
