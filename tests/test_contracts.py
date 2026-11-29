"""对外契约测试 —— 把"不许漂"的几件事钉死。

三条铁律里有两条是纯纪律性的（接口不改名、跨模块只走门面），平台拦不住，
只能靠测试。这个文件就是那道拦网：

1. `AppService` 的**方法签名与参数名**是 C 的 Mock 与前端页面对齐的依据，
   改了就是全链路返工，所以逐参数断言；
2. A9 之后门面**没有任何"未实现"方法**了，所以这条反过来守：谁再往公开方法里塞
   `raise NotImplementedError`，测试立刻红——而不是等演示当天页面弹栈才发现；
3. `ir` 包的惰性重导出（PEP 562）不能悄悄失效：失效时 `from ir import FlowGraph`
   会在不同 Python 版本上表现不一致。
"""

from __future__ import annotations

import ast
import inspect
import textwrap

import pytest

import ir
from ir.flow_ir import Domain, FlowGraph
from services import AppService

# ==================== 门面签名冻结 ====================

#: 方法名 → (参数名序列, 仅关键字参数集合)
EXPECTED_SIGNATURES: dict[str, tuple[list[str], set[str]]] = {
    "create_from_text": (["self", "text", "domain"], set()),
    "create_from_image": (["self", "image_bytes", "domain"], set()),
    "create_from_code": (["self", "source", "domain", "language"], set()),
    "validate": (["self", "graph"], set()),
    "execute": (["self", "graph", "inputs", "subflows", "on_event"],
                {"subflows", "on_event"}),
    # B15：`language` 是后加的可选参数（默认 python），旧调用 `generate_code(graph)`
    # 仍然逐字可用，所以只追加名字、不动已有顺序。加语言的人只碰 code_targets。
    "generate_code": (["self", "graph", "language"], set()),
    "generate_tests": (["self", "graph"], set()),
    # 往返一致性门禁（B15）：`language` 与 generate_code 同款，默认 python。
    # 它验的是"两侧是否互为逆运算"，与 generate_code 的签名保持一致才好在页面上并排用。
    "check_roundtrip": (["self", "graph", "language"], set()),
    # 最小复现（B16）：`inputs` 可选 —— 只有"静态诊断干净、只有跑挂了"时才需要它。
    # 不给也能用（诊断类问题占绝大多数），所以放在最后且带默认值。
    "minimize": (["self", "graph", "inputs"], set()),
    # 自动出题 / 判题（B17）：`count` 是 keyword-only —— 它是"出几道"这种调参，
    # 不该让调用方靠位置去猜；`grade_quiz` 三个参数都是必需的。
    "build_quiz": (["self", "graph", "count"], {"count"}),
    "grade_quiz": (["self", "graph", "question", "answer"], set()),
    # 功能块展开与可实现性验证（B18）：`inputs` 可选 —— 不给就自己挑试跑值。
    # `cases` 是后加的多条验收用例，keyword-only 且排在最后：它是"多跑几组"这种
    # 扩展用法，不该让单条调用（`prove(graph, inputs, expect)`）被迫多写一个 None。
    "realize": (["self", "graph"], set()),
    "prove": (["self", "graph", "inputs", "expect", "cases"], {"cases"}),
    # 用例文件（B18 续）：`graph_name` 只进注释字段，keyword-only —— 它是"写给人看的
    # 抬头"，不该挤在必填位置；读写两个方法都是路径第一参数，和 save_project 一族同形。
    "load_cases": (["self", "path"], set()),
    "save_cases": (["self", "path", "cases", "graph_name"], {"graph_name"}),
    # 补用例骨架（B18 续 5）：`cases` 是"先拿已有用例算已走过的分支"，可选；
    # `limit` keyword-only —— 它是"最多试多少组"这种调参，跟 build_quiz 的 `count` 同形。
    "suggest_cases": (["self", "graph", "cases", "limit"], {"limit"}),
    "save_project": (["self", "graph", "name"], set()),
    "load_project": (["self", "project_id"], set()),
}


@pytest.mark.parametrize(("method", "expected"), EXPECTED_SIGNATURES.items())
def test_app_service_signature_is_frozen(
    method: str, expected: tuple[list[str], set[str]]
) -> None:
    params = inspect.signature(getattr(AppService, method)).parameters
    names, keyword_only = expected

    assert list(params) == names
    assert {name for name, p in params.items() if p.kind is p.KEYWORD_ONLY} == keyword_only


def test_execute_inputs_is_optional() -> None:
    """A6 之后 `inputs` 变可选，旧调用 `execute(graph)` 必须仍然可用。"""
    params = inspect.signature(AppService.execute).parameters
    assert params["inputs"].default is None


# ==================== 门面已全部接线（A9） ====================

#: 到 A9 为止，门面**不该再有**任何"未实现"的方法。留成空集合而不是删掉，
#: 是为了让下一个人加方法时有个显式的落点：要么实现它，要么往这里加一行并说明等谁。
PENDING: dict[str, tuple] = {}


def _raises_not_implemented(func) -> bool:
    """AST 级判定：这个函数体内有没有 ``raise NotImplementedError`` / ``_todo(...)``。

    不能用 ``"NotImplementedError" in source`` —— docstring 里解释"不再抛
    NotImplementedError"会被自己误伤（踩过）。只认真正的 raise 语句。
    """
    tree = ast.parse(textwrap.dedent(inspect.getsource(func)))
    for node in ast.walk(tree):
        if isinstance(node, ast.Raise) and node.exc is not None:
            target = node.exc.func if isinstance(node.exc, ast.Call) else node.exc
            if isinstance(target, ast.Name) and target.id == "NotImplementedError":
                return True
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
            if node.func.id == "_todo":
                return True
    return False


def test_no_public_method_still_raises_not_implemented() -> None:
    """A9 收尾铁律：8 个公开方法一个都不能再是"未实现"。

    比 PENDING 更狠——PENDING 是人工登记的，登记漏了照样绿；
    这条直接逐个方法查源码，谁也躲不过。
    """
    offenders = [name for name in EXPECTED_SIGNATURES if _raises_not_implemented(getattr(AppService, name))]
    assert not offenders, f"仍有未实现的门面方法：{offenders}"


def test_pending_registry_is_empty() -> None:
    """PENDING 一旦非空，说明有人在门面上留了窟窿——必须同步说明等谁，不能偷偷留。"""
    assert PENDING == {}, f"仍有未实现方法，请补齐或写明负责人：{sorted(PENDING)}"


def test_input_channels_are_actually_wired() -> None:
    """B3/B4、B12 已交付：两条输入通道不能再抛 NotImplementedError。

    这里只验"接线通不通"，不验模型质量 —— 夹具把 key 清空了，
    所以走下去的是"缓存/模板"降级分支，离线、确定、毫秒级。
    """
    service = AppService()

    graph = service.create_from_text("输入n，累加1到n求和并输出total", Domain.FLOWCHART)
    assert graph.nodes and graph.domain is Domain.FLOWCHART

    with pytest.raises(Exception) as excinfo:  # noqa: PT011 - 只要不是 NotImplementedError
        service.create_from_image(b"\x89PNG", Domain.FLOWCHART)
    assert not isinstance(excinfo.value, NotImplementedError)

    # B14：反向通道（代码 → 图）也走同一个门面，且完全不联网。
    # 十门语言走同一个入口，语言靠第三个参数点（不传 = 自动判断）。
    from_code = service.create_from_code("n = 3\nprint(n * 2)\n", Domain.FLOWCHART)
    assert [node.kind.value for node in from_code.nodes][0] == "START"
    assert any(node.kind.value == "OUTPUT" for node in from_code.nodes)


def test_generation_is_actually_wired() -> None:
    """B5/B6、B7 已经交付：generate_code / generate_tests 不能再抛 NotImplementedError。"""
    graph = FlowGraph.model_validate(
        {
            "domain": "flowchart",
            "name": "面积",
            "nodes": [
                {"id": "s", "kind": "START"},
                {"id": "i", "kind": "INPUT", "params": {"var": "r"}},
                {"id": "c", "kind": "PROCESS", "params": {"assign": "面积 = 3.14*r*r"}},
                {"id": "o", "kind": "OUTPUT", "params": {"expr": "面积"}},
                {"id": "e", "kind": "END"},
            ],
            "edges": [
                {"from": "s", "to": "i"},
                {"from": "i", "to": "c"},
                {"from": "c", "to": "o"},
                {"from": "o", "to": "e"},
            ],
            "variables": {"r": {"type": "float", "default": 1.0}},
            "provenance": {"source": "manual"},
        }
    )
    service = AppService()

    code = service.generate_code(graph)
    assert "def solve(" in code and "面积 = 3.14*r*r" in code

    report = service.generate_tests(graph)
    assert report.total == report.passed + report.failed > 0


def test_validate_and_execute_are_actually_wired() -> None:
    """这两个已经交付（A8 / A4+A6），不能再抛 NotImplementedError。"""
    service = AppService()
    graph = FlowGraph.model_validate(
        {
            "domain": "flowchart",
            "name": "wired",
            "nodes": [{"id": "s", "kind": "START"}, {"id": "e", "kind": "END"}],
            "edges": [{"from": "s", "to": "e"}],
            "provenance": {"source": "manual"},
        }
    )

    assert service.validate(graph) == []
    assert service.execute(graph).success is True


# ==================== ir 惰性重导出 ====================


def test_ir_package_reexports_core_types() -> None:
    from ir import FlowGraph as Reexported

    assert Reexported is FlowGraph
    assert ir.NodeKind.START.value == "START"


def test_ir_getattr_caches_resolved_symbol() -> None:
    """解析过一次就写回 globals()，后续访问不再走 `__getattr__`。"""
    ir.__dict__.pop("EdgeType", None)
    _ = ir.EdgeType
    assert "EdgeType" in ir.__dict__


def test_ir_unknown_attribute_raises() -> None:
    with pytest.raises(AttributeError, match="has no attribute"):
        _ = ir.NotARealThing


def test_ir_dir_lists_every_export() -> None:
    listed = dir(ir)
    assert listed == sorted(listed)
    assert {"FlowGraph", "NodeKind", "check_structure"} <= set(listed)
