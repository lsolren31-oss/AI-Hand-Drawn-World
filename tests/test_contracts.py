"""对外契约测试 —— 把"不许漂"的几件事钉死。

三条铁律里有两条是纯纪律性的（接口不改名、跨模块只走门面），平台拦不住，
只能靠测试。这个文件就是那道拦网：

1. `AppService` 的**方法签名与参数名**是 C 的 Mock 与前端页面对齐的依据，
   改了就是全链路返工，所以逐参数断言；
2. 尚未实现的方法必须抛 `NotImplementedError` 并在消息里写明任务号与负责人——
   否则调用方只会看到一句"没实现"，不知道该等谁；
3. `ir` 包的惰性重导出（PEP 562）不能悄悄失效：失效时 `from ir import FlowGraph`
   会在不同 Python 版本上表现不一致。
"""

from __future__ import annotations

import inspect

import pytest

import ir
from ir.flow_ir import Domain, FlowGraph
from services import AppService

# ==================== 门面签名冻结 ====================

#: 方法名 → (参数名序列, 仅关键字参数集合)
EXPECTED_SIGNATURES: dict[str, tuple[list[str], set[str]]] = {
    "create_from_text": (["self", "text", "domain"], set()),
    "create_from_image": (["self", "image_bytes", "domain"], set()),
    "validate": (["self", "graph"], set()),
    "execute": (["self", "graph", "inputs", "subflows"], {"subflows"}),
    "generate_code": (["self", "graph"], set()),
    "generate_tests": (["self", "graph"], set()),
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


# ==================== 未实现方法的提示语 ====================

#: 尚未实现的方法 → 调用参数。B / C 落地后请删除对应行（这条契约就到期了）。
PENDING: dict[str, tuple] = {
    "save_project": (None, "t"),
    "load_project": ("p1",),
}


@pytest.mark.parametrize("method", PENDING)
def test_pending_methods_name_the_owner(method: str) -> None:
    """未实现 ≠ 静默返回 None：消息里要有任务号与负责人，调用方才知道该等谁。"""
    with pytest.raises(NotImplementedError) as excinfo:
        getattr(AppService(), method)(*PENDING[method])

    message = str(excinfo.value)
    assert "任务" in message
    assert "负责人" in message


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
