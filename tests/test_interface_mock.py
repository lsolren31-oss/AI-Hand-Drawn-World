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
    "check_roundtrip",
    "minimize",
    "build_quiz",
    "grade_quiz",
    "realize",
    "prove",
    "load_cases",
    "save_cases",
    "suggest_cases",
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


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("判断素数", "prime"),
        ("累加 1 到 n", "sum_to_n"),
        ("求阶乘", "factorial"),
        # 下面三条是"数据结构视图"那几张图。侧栏的「载入样例」下拉撤掉之后，
        # 文字通道是它们唯一的界面入口 —— 认不出来，回放页的栈/堆/链表就再也看不到了。
        ("括号匹配", "stack_bracket"),
        ("大顶堆插入", "heap_insert"),
        ("链表遍历", "linked_max"),
    ],
)
def test_text_recipes_reach_every_sample_graph(text: str, expected: str) -> None:
    from interface.mock_service import _FLOWCHART_RECIPES, _match_recipe  # noqa: PLC0415

    assert _match_recipe(text, _FLOWCHART_RECIPES) == expected


def test_every_recipe_has_a_fixture_to_load() -> None:
    """套路表里写了名字、fixtures 里没这张图 —— 那是"点了就报错"的定时炸弹。"""
    from interface.mock_service import _TEXT_RECIPES, _load_fixture  # noqa: PLC0415

    for recipe in _TEXT_RECIPES:
        graph = _load_fixture(recipe.name)
        assert graph.nodes, f"{recipe.name} 的样例图是空的"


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


def test_check_roundtrip_delegates_to_real_gate() -> None:
    """真门禁就绪时原样透传：默认服务下 ``sum_to_n`` 的往返必须真的通过。"""
    service = MockAppService()
    graph = service.create_from_text("累加 1 到 n", Domain.FLOWCHART)
    result = service.check_roundtrip(graph, "python")

    assert result.status == "pass"
    assert result.lines > 0 and result.skeleton
    assert service.degradation_count == 0, "这条本来就是本地计算，不该走降级"


def test_check_roundtrip_degrades_to_skipped_never_to_pass() -> None:
    """后端炸了只能返回「没验成」。

    给这条检查编一个 ``pass`` 比不检查更危险：页面会显示"一致"，
    而实际上根本没人比过——这正是这门禁要防的那类静默错误。
    """

    class Broken(AppService):
        def check_roundtrip(self, graph, language="python"):  # noqa: ANN001, ANN201
            raise RuntimeError("门面挂了")

    service = MockAppService(backend=Broken())
    graph = MockAppService().create_from_text("累加 1 到 n", Domain.FLOWCHART)
    result = service.check_roundtrip(graph, "python")

    assert result.status == "skipped"
    assert "门面降级" in result.skip_reason
    assert result.ok, "跳过不算红，但也不算验过（页面会显示「没验成」）"
    assert service.degradation_count == 1


def test_minimize_degrades_to_none_not_to_a_made_up_graph() -> None:
    """缩图挂了只能说"没缩出来"。

    这里编一张小图当结果是**有害**的：用户会拿这个子图去改代码，
    编出来的图会把他带到与真正病灶无关的地方去。
    """

    class Broken(AppService):
        def minimize(self, graph, inputs=None):  # noqa: ANN001, ANN201
            raise RuntimeError("门面挂了")

    service = MockAppService(backend=Broken())
    graph = MockAppService().create_from_text("累加 1 到 n", Domain.FLOWCHART)
    assert service.minimize(graph) is None
    assert service.degradation_count == 1


def test_grade_quiz_degrades_to_not_graded_never_to_correct() -> None:
    """判题器挂了不能算学生答对 —— 那等于骗人。"""

    class Broken(AppService):
        def grade_quiz(self, graph, question, answer):  # noqa: ANN001, ANN201
            raise RuntimeError("门面挂了")

    service = MockAppService(backend=Broken())
    graph = MockAppService().create_from_text("累加 1 到 n", Domain.FLOWCHART)
    question = service.build_quiz(graph).questions[0]
    verdict = service.grade_quiz(graph, question, "随便写")

    assert verdict.ok is False
    assert "门面降级" in verdict.detail
    assert service.degradation_count == 1


def test_build_quiz_degrades_by_raising_not_by_inventing_a_paper() -> None:
    """出不了题就抛，不能编一份"看起来像题"的假卷子。

    假卷子最坏：学生答对了判错、答错了判对，而且看上去一切正常。
    """

    class Broken(AppService):
        def build_quiz(self, graph, *, count=3):  # noqa: ANN001, ANN201
            raise RuntimeError("门面挂了")

    service = MockAppService(backend=Broken())
    graph = MockAppService().create_from_text("累加 1 到 n", Domain.FLOWCHART)
    with pytest.raises(RuntimeError):
        service.build_quiz(graph)
    assert service.degradation_count == 1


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


def test_realize_degrades_to_none_not_to_a_fake_expansion() -> None:
    """展开挂了只能说"没展开"，不能编一张图——用户会拿它去跑、去出码。"""

    class Broken(AppService):
        def realize(self, graph):  # noqa: ANN001, ANN201
            raise RuntimeError("门面挂了")

    service = MockAppService(backend=Broken())
    graph = MockAppService().create_from_text("累加 1 到 n", Domain.FLOWCHART)
    assert service.realize(graph) is None
    assert service.degradation_count == 1


def test_prove_degrades_to_not_verified_never_to_realizable() -> None:
    """编一个"可实现"是这条链路最坏的失败方式：用户会以为想法验过了。"""

    class Broken(AppService):
        def prove(self, graph, inputs=None):  # noqa: ANN001, ANN201
            raise RuntimeError("门面挂了")

    service = MockAppService(backend=Broken())
    graph = MockAppService().create_from_text("累加 1 到 n", Domain.FLOWCHART)
    proof = service.prove(graph)

    assert proof.ok is False
    assert proof.verdict == "没验成"
    assert "门面降级" in proof.detail
    assert service.degradation_count == 1


def test_load_cases_degrades_by_raising_not_to_an_empty_list() -> None:
    """空列表在调用方看来是"这个文件里没有用例"，而真实原因是后端挂了。

    两者对用户的意义完全相反：一个让他去改文件，一个让他去查服务。
    """

    class Broken(AppService):
        def load_cases(self, path):  # noqa: ANN001, ANN201
            raise RuntimeError("门面挂了")

    service = MockAppService(backend=Broken())
    with pytest.raises(RuntimeError):
        service.load_cases("x.cases.json")
    assert service.degradation_count == 1


def test_save_cases_degrades_by_raising_not_by_faking_a_path() -> None:
    """返回一个假路径最坏：用户以为用例存下来了，关掉页面就没了。"""

    class Broken(AppService):
        def save_cases(self, path, cases, *, graph_name=""):  # noqa: ANN001, ANN201
            raise RuntimeError("门面挂了")

    service = MockAppService(backend=Broken())
    with pytest.raises(RuntimeError):
        service.save_cases("x.cases.json", [])
    assert service.degradation_count == 1


def test_suggest_cases_degrades_by_raising_not_to_an_empty_found() -> None:
    """返回一个空的 ``Found`` 最坏：页面会写"每条分支都走过了"，而真相是后端没跑起来。

    那不只是少给几条建议 —— 它把"没验过"说成了"不用验"，正是这条链路一直在防的事。
    """

    class Broken(AppService):
        def suggest_cases(self, graph, cases=None, *, limit=60):  # noqa: ANN001, ANN201
            raise RuntimeError("门面挂了")

    service = MockAppService(backend=Broken())
    with pytest.raises(RuntimeError):
        service.suggest_cases(None)
    assert service.degradation_count == 1


def test_execute_lets_user_cancellation_through() -> None:
    """用户点「■ 停止」不是故障：不许被兜底成"演示结果 + 一条降级记录"。

    ``MockAppService.execute`` 的兜底是 ``except Exception``，而取消就是个 Exception ——
    不显式放行的话，界面会收到一份"执行失败：ExecutionCancelled"的假结果，
    还会把降级计数 +1，看起来像引擎坏了。
    """
    from engines.errors import ExecutionCancelled
    from ir.flow_ir import load_graph

    service = MockAppService(backend=AppService())
    graph = load_graph("tests/fixtures/ir/sum_to_n.flow.json")

    def stop(event):  # noqa: ANN001, ARG001
        raise ExecutionCancelled("用户已停止")

    with pytest.raises(ExecutionCancelled):
        service.execute(graph, {"n": 3}, on_event=stop)
    assert service.degradation_count == 0
