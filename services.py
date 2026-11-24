"""服务门面 —— 前后端唯一接缝（A 负责，A9 已整合完毕）。

界面层（成员 C）只认本文件的 ``AppService``，不直接 import 任何后端内部模块。
签名与《Sketch2World 三人分工与接口契约》第 4.5 节完全一致，**签名不得变更**。

契约要点：

- 所有方法都必须能在不联网、无 key 的情况下被 import（不在模块级 import 重依赖）。
- 方法内部再 import 具体实现，避免某个模块损坏时门面整体不可用。
- ``NotImplementedError`` 的历史语义已随 A9 结束：现在**没有任何方法**属于"未实现"。
  剩下的失败都带具体语义（见下），界面按类型区分处理，不要一律降级成演示数据。

## 异常语义（A9 明确了这一层，界面据此决定"报错"还是"降级"）

| 异常 | 含义 | 界面该做什么 |
|---|---|---|
| ``TextAdapterError`` | 这句话既没被模型读懂、也没命中模板 | 提示"说得更具体"或转人工建图 |
| ``GenerationError`` | 生成阶段做不了（如 workflow 暂不支持测试生成） | **展示原话**，不要伪造演示数据 |
| ``ValueError`` / ``FileNotFoundError`` | ``load_project`` 的 id 非法 / 存档不存在 | 提示存档丢失或已删除 |
| 运行期错误 | ``execute`` 返回 ``success=False`` + 完整事件流 | 定位到具体节点，不抛栈 |

``create_from_*`` 之外的执行/校验方法**永不抛运行期异常**：用户数据问题走返回值，
只有"调用方用错了"（domain 不支持、节点未注册）才炸。
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from engines.errors import GenerationError
from engines.types import ExecutionResult, Issue, TestReport
from ir.flow_ir import Domain, FlowGraph

if TYPE_CHECKING:  # 只为类型注解；运行时保持门面轻量（不在模块级拉起 engines 全家）
    from engines.implementer import ImplementReport

__all__ = ["AppService", "GenerationError"]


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

    def create_from_code(
        self, source: str, domain: Domain, language: str | None = None
    ) -> FlowGraph:
        """源码 → FlowGraph（B14，**不联网、不调模型**）。

        支持 Python（标准库 ``ast``）与十门花括号语言（C / C++ / Java / Go /
        仓颉 / JS / C# / Rust / Kotlin / Swift，自写子集解析）。``language``
        传 ``None`` / ``"auto"`` 时自动判断。

        只做 flowchart 域的教学子集：顺序、赋值、``if/else``、``while``、
        计数 ``for``、输入、输出。表达式还受 ``engines.expression`` 白名单约束。

        异常语义：``CodeReadError`` 表示"这段代码里有流程图表达不了的东西"，
        **不是缺陷而是能力边界**——message 已带行号与原因，界面原话展示，
        不要降级成"生成一张差不多的图"，那比报错危险。
        """
        from inputs.code_reader import to_graph  # 延迟 import：门面保持轻量

        return to_graph(source, domain, language)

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
    def generate_code(self, graph: FlowGraph, language: str = "python") -> str:
        """生成可运行的代码文本（默认 Python）。

        实现于 B5/B6：flowchart 走结构化代码生成（顺序 / if-else / while / for），
        workflow 生成编排脚本（并行、汇合、重试交给受控执行器）。

        ``language`` 支持 ``python`` / ``c`` / ``cpp`` / ``java`` / ``javascript``；
        workflow 只支持 Python（编排脚本要 import 本项目的执行器）。

        返回值保证是**可编译**的代码（Python 出门前过 ``compile()``），但不保证业务
        正确 —— 正确性由 ``generate_tests`` 与 A4 解释器交叉验证。
        """
        from engines.code_generator import generate  # 延迟 import：门面保持轻量

        return generate(graph, language)

    def generate_tests(self, graph: FlowGraph) -> TestReport:
        """自动生成测试用例并跑完，返回测试报告（实现于 B7）。

        期望值由**代码生成路径**独立算出，实际值由**A4 解释器**跑出，两者不一致即失败 ——
        所以这个报告本身就是"B 的生成器与 A 的引擎语义一致"的证据（A9 联调口径）。

        异常语义：workflow 域暂不支持逐用例测试，抛 ``GenerationError``
        （具体是 ``engines.test_generator.TestGenError``）。
        **这是能力边界，不是缺陷**，界面必须原话展示，
        不能像 ``NotImplementedError`` 那样降级成演示报告 —— 那等于给用户看假数据。
        """
        from engines.test_generator import run_and_verify  # 延迟 import：门面保持轻量

        return run_and_verify(graph, _ServiceExecutor(self))

    def implement(self, graph: FlowGraph) -> tuple[FlowGraph, ImplementReport]:
        """把图上的文字补成可执行语句，返回（新图, 补全报告）。

        实现于 B13（``engines/implementer.py``）：**规则优先**（`S = S - 1`、`i++`、
        `面积 <- 3.14*r*r` 这类直接认，不联网），规则认不出的才批量问模型。

        异常语义：**永不抛**。模型没配 key、调用超时、输出不合规，都只会让对应节点
        保留占位，原因写在报告的 ``error`` 里 —— 补全是增强步骤，不该让"出图"这条
        主链路陪着一起失败。调用方据此决定是"提示可人工改"还是"直接展示"。
        """
        from engines.implementer import implement as run  # 延迟 import：门面保持轻量

        return run(graph)

    # ---------- 存储 ----------
    def save_project(self, graph: FlowGraph, name: str) -> str:
        """保存项目，返回 ``project_id``（形如 ``p_20261120_215755_9f3a``）。

        实现于 C8（``storage.project_store``）：文件系统即唯一真相，不维护索引文件。
        落盘内容是 ``graph.to_dict()``，``name`` 为空时沿用 ``graph.name``。

        异常语义：只可能在存档目录不可写时抛 ``OSError`` —— 此时必须让用户知道
        "没存上"，**不能静默返回一个 id**，否则用户会以为工作保住了。
        """
        from storage import project_store  # 延迟 import：门面保持轻量

        return project_store.save(graph, name)

    def load_project(self, project_id: str) -> FlowGraph:
        """按 ``project_id`` 加载项目（严格校验）。

        异常语义：
        - ``ValueError``：id 形状不合法（防路径穿越，不允许随手拼字符串）；
        - ``FileNotFoundError``：存档不存在（被删 / 换机器 / 目录换了）；
        - ``pydantic.ValidationError``：存档内容被手改坏。

        草稿（画到一半、结构不完整的图）不走这里，用
        ``storage.project_store.load_soft`` 拿原始 payload —— 严格解析会把草稿直接打死。
        """
        from storage import project_store  # 延迟 import：门面保持轻量

        return project_store.load(project_id)
