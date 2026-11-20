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


class _ServiceExecutor:
    """把 ``AppService.execute`` 适配成 ``test_generator`` 期望的 ``.run(graph, inputs)``。

    只做签名适配，不含任何业务逻辑 —— 测试用例执行必须走和真实执行完全相同的路径，
    否则"测试过了但跑不起来"这类事故就会从这里长出来。
    """

    def __init__(self, service: AppService) -> None:
        self._service = service

    def run(self, graph: FlowGraph, inputs: dict | None = None):
        return self._service.execute(graph, inputs or {})


class AppService:
    """界面层唯一入口。

    C 的并行开发姿势：D2 先写 ``interface/mock_service.py`` 提供同名类，
    页面全部基于本类接口开发；D9 只改一行 import 即可切到真实实现。
    """

    # ---------- 输入 → IR ----------
    def create_from_text(self, text: str, domain: Domain) -> FlowGraph:
        """文字描述 → FlowGraph。

        实现于 B3/B4：走 LLM 结构化输出（``inputs/text_adapter.py``），
        无 key 时自动回落缓存 / 兜底模板，断网也能演示。

        异常语义：``TextAdapterError`` 表示"这句话既没被模型读懂、也没命中模板"，
        调用方（界面）应把它当成"需要人补"的提示，而不是崩溃。
        """
        from inputs.text_adapter import to_graph  # 延迟 import：门面保持轻量

        return to_graph(text, domain)

    def create_from_image(self, image_bytes: bytes, domain: Domain) -> FlowGraph:
        """手绘图片 → FlowGraph（``provenance.needs_review`` 通常为 True）。

        实现于 B12：先走 CV（离线），CV 明确失败且配了 VLM 时才走视觉模型。
        """
        from inputs.sketch_adapter import to_graph  # 延迟 import：门面保持轻量

        return to_graph(image_bytes, domain)

    # ---------- 校验 / 执行 ----------
    def validate(self, graph: FlowGraph) -> list[Issue]:
        """逻辑诊断，返回问题列表（空列表 = 通过）。

        实现于 A8：结构问题（Sxxx）在构造 ``FlowGraph`` 时就抛异常了，
        所以这里只管"能不能跑通"（Exxx）。**永不抛异常**，
        界面可以无脑调用后直接渲染 `Issue` 列表。
        """
        from engines.logic_validator import validate_graph  # 延迟 import：门面保持轻量

        return validate_graph(graph)

    def execute(
        self,
        graph: FlowGraph,
        inputs: dict | None = None,
        *,
        subflows: dict[str, FlowGraph] | None = None,
    ) -> ExecutionResult:
        """执行图，返回带完整事件流的执行结果。

        实现于 A4/A6：按 ``graph.domain`` 分派到 flowchart 解释器或 workflow 调度器。
        结构性错误（domain 不支持、节点未注册）会抛异常；运行期错误
        （表达式写错、缺输入、工具调用失败）返回 ``success=False`` 并保留事件流。

        ``subflows`` 是 A6 新增的**可选**参数：``SUBFLOW`` 节点按 ``params["ref"]``
        从里面取子图。不传时子流程节点会明确报"找不到子流程"，
        不会静默跳过——C 的 mock 只需镜像这个关键字参数。
        """
        from engines.dispatch import run_graph  # 延迟 import：门面保持轻量

        return run_graph(graph, inputs or {}, subflows=subflows)

    # ---------- 生成 ----------
    def generate_code(self, graph: FlowGraph) -> str:
        """生成可运行的 Python 代码文本。

        实现于 B5/B6：flowchart 走结构化代码生成（顺序 / if-else / while / for），
        workflow 生成编排脚本（并行、汇合、重试交给受控执行器）。
        """
        from engines.code_generator import generate  # 延迟 import：门面保持轻量

        return generate(graph)

    def generate_tests(self, graph: FlowGraph) -> TestReport:
        """自动生成测试用例并跑完，返回测试报告（实现于 B7）。"""
        from engines.test_generator import run_and_verify  # 延迟 import：门面保持轻量

        return run_and_verify(graph, _ServiceExecutor(self))

    # ---------- 存储 ----------
    def save_project(self, graph: FlowGraph, name: str) -> str:
        """保存项目，返回 project_id。"""
        raise _todo("C8", "成员 C")

    def load_project(self, project_id: str) -> FlowGraph:
        """按 project_id 加载项目。"""
        raise _todo("C8", "成员 C")
