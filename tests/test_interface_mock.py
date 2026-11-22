"""``MockAppService`` 的契约测试（C）。

这一组测试守的是**唯一一条铁律**：Mock 与真实服务的方法签名必须完全一致。
签名一歪，D9 联调那天就会出现"页面调了个参数，真实服务不认识"的事故，
而且现场很难改。所以用反射把它钉死。

另外验证"能真则真，不能则演"的降级策略确实生效：
``validate`` / ``execute`` 走真实引擎，生成类方法在后端未实现时不抛栈。
"""

from __future__ import annotations

import inspect

import pytest

from interface.mock_service import MockAppService
from ir.flow_ir import Domain, FlowGraph, load_graph
from services import AppService, GenerationError
from storage import project_store as store

#: 界面只允许调这些方法，多一个少一个都算破坏契约
PUBLIC_METHODS = (
    "create_from_text",
    "create_from_image",
    "create_from_code",
    "validate",
    "execute",
    "implement",
    "generate_code",
    "generate_tests",
    "save_project",
    "load_project",
)


def _shape(func) -> list[tuple[str, object, object]]:
    """把签名压成可比较的形态：名字、参数种类、默认值。"""
    return [
        (p.name, p.kind.name, p.default)
        for p in inspect.signature(func).parameters.values()
    ]


@pytest.mark.parametrize("method", PUBLIC_METHODS)
def test_mock_signature_matches_app_service(method: str) -> None:
    """逐方法比对签名（含 ``*`` 之后的关键字参数与默认值）。"""
    assert _shape(getattr(AppService, method)) == _shape(getattr(MockAppService, method))


def test_mock_exposes_exactly_the_contract_methods() -> None:
    """Mock 不能自己加公开方法：页面只要用了，真实服务就接不住。"""
    public = {
        name
        for name in vars(MockAppService)
        if not name.startswith("_") and callable(getattr(MockAppService, name, None))
    }
    assert public <= set(PUBLIC_METHODS), f"多出来的公开方法：{sorted(public - set(PUBLIC_METHODS))}"


def test_create_from_text_returns_valid_graph() -> None:
    graph = MockAppService().create_from_text("输入整数 n，判断奇偶后输出", Domain.FLOWCHART)
    assert isinstance(graph, FlowGraph)
    assert graph.domain is Domain.FLOWCHART
    assert graph.provenance.source == "text"
    # 关键词命中样例图，应该真有判断分支
    assert any(node.kind.value == "CONDITION" for node in graph.nodes)


def test_create_from_text_falls_back_to_minimal_graph() -> None:
    """没命中任何关键词时也要给一张能跑的图，而不是空图或异常。"""
    graph = MockAppService().create_from_text("随便说点什么", Domain.FLOWCHART)
    assert len(graph.nodes) >= 3
    assert graph.start_node is not None


def test_create_from_workflow_domain_uses_workflow_nodes() -> None:
    graph = MockAppService().create_from_text("并行审批后汇总", Domain.WORKFLOW)
    assert graph.domain is Domain.WORKFLOW
    kinds = {node.kind.value for node in graph.nodes}
    assert "WHILE" not in kinds and "FOR" not in kinds


def test_create_from_image_marks_needs_review_and_inferred_edges() -> None:
    """手绘通道必须返回"待校正 + 含推断边"的图，否则校正页永远测不到。"""
    graph = MockAppService().create_from_image(b"fake-bytes", Domain.FLOWCHART)
    assert graph.provenance.needs_review is True
    assert graph.provenance.confidence < 0.6
    assert any(getattr(edge, "inferred", None) for edge in graph.edges)


def test_create_from_image_rejects_empty_payload() -> None:
    with pytest.raises(ValueError, match="图片"):
        MockAppService().create_from_image(b"", Domain.FLOWCHART)


def test_validate_delegates_to_real_engine() -> None:
    """正常图的真实诊断不该报 error（说明确实是真引擎在跑，不是瞎编）。"""
    graph = MockAppService().create_from_text("累加 1 到 n", Domain.FLOWCHART)
    issues = MockAppService().validate(graph)
    assert isinstance(issues, list)
    assert [i for i in issues if i.severity == "error"] == []


def test_execute_returns_real_event_stream() -> None:
    graph = MockAppService().create_from_text("累加 1 到 n", Domain.FLOWCHART)
    result = MockAppService().execute(graph, {"n": 5})
    assert result.success is True
    assert result.steps == len(result.events) > 0
    # 事件必须按 step 升序，回放页依赖这个顺序
    assert [e.step for e in result.events] == sorted(e.step for e in result.events)
    assert result.outputs


def test_execute_falls_back_when_backend_raises() -> None:
    """后端没就绪时要给"演示事件流"，不能让页面空着或抛栈。"""

    class Broken(AppService):
        def execute(self, graph, inputs=None, *, subflows=None):  # noqa: ANN001, ANN201
            raise NotImplementedError("还没做")

    service = MockAppService(backend=Broken())
    graph = MockAppService().create_from_text("累加 1 到 n", Domain.FLOWCHART)
    result = service.execute(graph, {"n": 3})
    assert result.events, "降级也必须给事件流"
    assert "演示数据" in result.events[0].message


def test_generate_code_returns_text_without_raising() -> None:
    """B5/B6 接上之后生成的是真代码（``def solve`` + 真实语句），不再是骨架。"""
    graph = MockAppService().create_from_text("判断奇偶", Domain.FLOWCHART)
    code = MockAppService().generate_code(graph)
    assert isinstance(code, str) and "def solve" in code
    assert "尚未就绪" not in code


def test_generate_tests_returns_structured_report() -> None:
    graph = MockAppService().create_from_text("判断奇偶", Domain.FLOWCHART)
    report = MockAppService().generate_tests(graph)
    assert report.total == report.passed + report.failed
    assert report.details
    assert all({"case", "actual", "ok"} <= set(row) for row in report.details)


def test_generate_tests_does_not_fake_a_report_for_unsupported_domain() -> None:
    """workflow 没有逐用例测试 —— 这是**能力边界**，不是"后端还没跟上"。

    所以 Mock 必须原样抛出 ``GenerationError``，让页面显示真话；
    一旦被降级成脚本报告，演示现场被问"这条为什么失败"就只能答"我编的"。
    """
    graph = MockAppService().create_from_text("并行审批后汇总", Domain.WORKFLOW)
    with pytest.raises(GenerationError):
        MockAppService().generate_tests(graph)


# ---------------------------------------------------------------- 降级可观测


def test_degradation_is_recorded_and_surfaced() -> None:
    """降级必须记账：**静默换数据来源等于骗人**。

    演示时文字通道如果悄悄从"模型理解"退回"关键词剧本"，观众看到的是
    "模型读懂了这句话"，实际是"命中了内置样例"。所以每次兜底都要留痕，
    并且带上通道名与异常类型，页面才敢如实显示。
    """

    class Broken(AppService):
        def create_from_text(self, text, domain):  # noqa: ANN001, ANN201
            raise RuntimeError("模型超时")

    service = MockAppService(backend=Broken())
    assert service.degradation_count == 0
    assert service.is_mock is False

    graph = service.create_from_text("累加 1 到 n", Domain.FLOWCHART)
    assert graph.nodes, "降级也要给一张能跑的图，不能返回空"

    assert service.degradation_count == 1
    assert service.is_mock is True
    entry = service.degradations[-1]
    assert "文字通道" in entry
    assert "RuntimeError" in entry


def test_real_path_records_nothing() -> None:
    """真的走通时不许留降级记录，否则"真实引擎"角标永远不敢亮。"""
    service = MockAppService()
    service.validate(load_graph("tests/fixtures/ir/odd_even.flow.json"))

    assert service.degradation_count == 0
    assert service.degradations == []
    assert service.is_mock is False


def test_degradation_log_is_bounded() -> None:
    """一次演示几十次调用，记录不能无限长（新的在后，旧的丢）。"""

    class Broken(AppService):
        def validate(self, graph):  # noqa: ANN001, ANN201
            raise RuntimeError("诊断炸了")

    service = MockAppService(backend=Broken())
    graph = load_graph("tests/fixtures/ir/odd_even.flow.json")
    for _ in range(MockAppService._DEGRADATION_KEEP + 5):
        service.validate(graph)

    assert service.degradation_count == MockAppService._DEGRADATION_KEEP + 5
    assert len(service.degradations) == MockAppService._DEGRADATION_KEEP


def test_save_and_load_project_roundtrip(tmp_path, monkeypatch) -> None:
    """存取往返走真实 storage（不是假的），并把存档根目录指到 tmp。"""
    monkeypatch.setattr(store, "root", lambda: tmp_path)

    service = MockAppService()
    graph = service.create_from_text("判断奇偶", Domain.FLOWCHART)
    project_id = service.save_project(graph, "奇偶判断")

    assert project_id.startswith("p_")
    assert project_id.isascii()

    loaded = service.load_project(project_id)
    assert loaded.name == "奇偶判断"
    assert len(loaded.nodes) == len(graph.nodes)
    assert [e.from_ for e in loaded.edges] == [e.from_ for e in graph.edges]


def test_skeleton_code_is_honest_and_compiles() -> None:
    """代码生成失败时的兜底骨架：可编译、不留 TODO、明说"这不是成品"。

    走到这条路说明真生成炸了。如果导出的文件看起来像成品，用户会拿它去调业务逻辑；
    而真正的原因在报告页的报错里。文件里出现 "TODO" 还会让人以为项目没做完。
    """

    class Broken(AppService):
        def generate_code(self, graph):  # noqa: ANN001, ANN201
            raise RuntimeError("模拟生成失败")

    graph = load_graph("tests/fixtures/ir/odd_even.flow.json")
    code = MockAppService(backend=Broken()).generate_code(graph)

    compile(code, "<skeleton>", "exec")
    assert "TODO" not in code
    assert "骨架" in code
    assert "不是可执行结果" in code
    assert "请先看报告页的报错" in code
