"""图逻辑诊断（A8）测试。

验收口径是"5 类错误全中，且合法图一个都不误报"：

| 编码 | 本文件覆盖 |
|---|---|
| E001 | 断路（非 END 无出边） |
| E002 | 不可达（死代码） |
| E003 | 分支缺出口 / 判断两侧同目标 / 流程图多出口 |
| E004 | 逃不出去的环 / 恒真 WHILE / 工作流成环 / 到不了 END |
| E005 | 语法错 / 变量未声明 / 赋值目标非法 / 循环变量非法 |

另外三条性质型断言，它们比"命中某个编码"更重要：

1. **只读**：诊断过程不执行用户表达式——`1 / 0` 不应报错；
2. **永不抛异常**：草稿图（结构都不合法）也必须能出诊断；
3. **与 Sxxx 不重叠**：严格合法的图上不会出现结构类问题。
"""

from __future__ import annotations

from pathlib import Path

import pytest

from engines.logic_validator import has_errors, summarize, validate_graph
from engines.types import Issue
from ir.flow_ir import FlowGraph, load_graph
from services import AppService

FIXTURES = Path(__file__).resolve().parent / "fixtures" / "ir"


def draft(
    nodes: list[dict],
    edges: list[dict],
    *,
    domain: str = "flowchart",
    variables: dict | None = None,
) -> FlowGraph:
    """构造一张**结构可能不合法**的图（模拟草稿 / LLM 输出 / 手绘识别结果）。

    A8 的调用场景正是这些：能进到 `FlowGraph` 说明字段级已经过关，
    结构问题交给 Sxxx，逻辑问题由本模块回答，所以这里跳过结构校验。
    """
    return FlowGraph.model_validate(
        {
            "domain": domain,
            "name": "draft",
            "nodes": nodes,
            "edges": edges,
            "variables": variables or {},
            "provenance": {"source": "manual"},
        },
        context={"skip_structure": True},
    )


def codes(issues: list[Issue]) -> list[str]:
    return [issue.code for issue in issues]


def find(issues: list[Issue], code: str) -> list[Issue]:
    return [issue for issue in issues if issue.code == code]


def linear_ok() -> FlowGraph:
    """START → PROCESS → OUTPUT → END，最干净的一张流程图。"""
    return draft(
        [
            {"id": "s", "kind": "START"},
            {"id": "p", "kind": "PROCESS", "params": {"assign": "x = 1"}},
            {"id": "o", "kind": "OUTPUT", "params": {"expr": "x"}},
            {"id": "e", "kind": "END"},
        ],
        [
            {"from": "s", "to": "p"},
            {"from": "p", "to": "o"},
            {"from": "o", "to": "e"},
        ],
    )


# ==================== 0. 合法图零误报 ====================


@pytest.mark.parametrize(
    "name", ["odd_even.flow.json", "sum_to_n.flow.json", "diamond_parallel.flow.json"]
)
def test_shipped_fixtures_are_clean(name: str) -> None:
    """仓库自带的三张验收样例必须一条问题都没有，否则诊断不可信。"""
    issues = validate_graph(load_graph(FIXTURES / name))
    assert issues == [], [(i.code, i.node_id, i.message) for i in issues]


def test_clean_graph_is_silent() -> None:
    assert validate_graph(linear_ok()) == []


def test_valid_while_loop_is_not_reported_as_dead_loop() -> None:
    """会退出的循环（False 边通往 END）不能判成死循环——宁漏不误。"""
    graph = draft(
        [
            {"id": "s", "kind": "START"},
            {"id": "init", "kind": "PROCESS", "params": {"assign": "i = 0"}},
            {"id": "w", "kind": "WHILE", "params": {"expr": "i < 3"}},
            {"id": "body", "kind": "PROCESS", "params": {"assign": "i = i + 1"}},
            {"id": "e", "kind": "END"},
        ],
        [
            {"from": "s", "to": "init"},
            {"from": "init", "to": "w"},
            {"from": "w", "to": "body", "label": "True", "type": "conditional"},
            {"from": "w", "to": "e", "label": "False", "type": "conditional"},
            {"from": "body", "to": "w"},
        ],
    )
    assert validate_graph(graph) == []


# ==================== 1. E001 断路 ====================


def test_e001_node_without_out_edge() -> None:
    graph = draft(
        [
            {"id": "s", "kind": "START"},
            {"id": "p", "kind": "PROCESS", "params": {"assign": "x = 1"}},
            {"id": "e", "kind": "END"},
        ],
        [{"from": "s", "to": "p"}, {"from": "p", "to": "e"}],
    )
    # 把 p→e 这条边去掉，p 就成了断头路
    graph.edges.pop()
    issues = find(validate_graph(graph), "E001")
    assert [i.node_id for i in issues] == ["p"]
    assert issues[0].severity == "error"
    assert "没有出边" in issues[0].message
    assert issues[0].suggestion  # 必须给出"该怎么改"


def test_e001_end_node_is_exempt() -> None:
    """END 本来就没有出边，不能报。"""
    assert find(validate_graph(linear_ok()), "E001") == []


# ==================== 2. E002 不可达 ====================


def test_e002_orphan_node_is_a_warning() -> None:
    graph = draft(
        [
            {"id": "s", "kind": "START"},
            {"id": "p", "kind": "PROCESS", "params": {"assign": "x = 1"}},
            {"id": "orphan", "kind": "PROCESS", "params": {"assign": "y = 2"}},
            {"id": "e", "kind": "END"},
        ],
        [
            {"from": "s", "to": "p"},
            {"from": "p", "to": "e"},
            {"from": "orphan", "to": "e"},
        ],
    )
    issues = find(validate_graph(graph), "E002")
    assert [i.node_id for i in issues] == ["orphan"]
    # 死代码不影响运行，只提示，不拦执行
    assert issues[0].severity == "warning"
    assert "不可达" in issues[0].message


def test_e002_start_is_always_reachable() -> None:
    assert [i.node_id for i in find(validate_graph(linear_ok()), "E002")] == []


# ==================== 3. E003 出口异常 ====================


def test_e003_branch_missing_false_exit() -> None:
    """草稿图常见：True 画了、False 还没连。"""
    graph = draft(
        [
            {"id": "s", "kind": "START"},
            {"id": "c", "kind": "CONDITION", "params": {"expr": "x > 1"}},
            {"id": "a", "kind": "PROCESS", "params": {"assign": "x = 1"}},
            {"id": "e", "kind": "END"},
        ],
        [
            {"from": "s", "to": "c"},
            {"from": "c", "to": "a", "label": "True", "type": "conditional"},
            {"from": "a", "to": "e"},
        ],
    )
    issues = find(validate_graph(graph), "E003")
    assert [i.node_id for i in issues] == ["c"]
    assert issues[0].severity == "error"
    assert "缺少 False 出口" in issues[0].message


def test_e003_both_branches_to_same_target_is_warning() -> None:
    """结构合法但判断没意义——这类问题 Sxxx 管不着，正是 A8 的价值。"""
    graph = draft(
        [
            {"id": "s", "kind": "START"},
            {"id": "c", "kind": "CONDITION", "params": {"expr": "x > 1"}},
            {"id": "a", "kind": "PROCESS", "params": {"assign": "x = 1"}},
            {"id": "e", "kind": "END"},
        ],
        [
            {"from": "s", "to": "c"},
            {"from": "c", "to": "a", "label": "True", "type": "conditional"},
            {"from": "c", "to": "a", "label": "False", "type": "conditional"},
            {"from": "a", "to": "e"},
        ],
    )
    issues = find(validate_graph(graph), "E003")
    assert [i.node_id for i in issues] == ["c"]
    assert issues[0].severity == "warning"
    assert "没有区分作用" in issues[0].message


def test_e003_flowchart_node_with_two_exits() -> None:
    """流程图里 PROCESS 多出口，解释器会在 `_route` 处直接失败，必须提前拦住。"""
    graph = draft(
        [
            {"id": "s", "kind": "START"},
            {"id": "p", "kind": "PROCESS", "params": {"assign": "x = 1"}},
            {"id": "a", "kind": "END"},
            {"id": "b", "kind": "END"},
        ],
        [
            {"from": "s", "to": "p"},
            {"from": "p", "to": "a"},
            {"from": "p", "to": "b"},
        ],
    )
    issues = find(validate_graph(graph), "E003")
    assert [i.node_id for i in issues] == ["p"]
    assert issues[0].severity == "error"
    assert "只有 CONDITION/WHILE/FOR 能多出口" in issues[0].message


def test_e003_parallel_fanout_is_legal_in_workflow() -> None:
    """工作流的 PARALLEL 就是靠多出口分发，不能报。"""
    graph = draft(
        [
            {"id": "s", "kind": "START"},
            {"id": "fan", "kind": "PARALLEL"},
            {"id": "a", "kind": "WAIT", "params": {"ms": 10}},
            {"id": "b", "kind": "WAIT", "params": {"ms": 10}},
            {"id": "join", "kind": "JOIN"},
            {"id": "e", "kind": "END"},
        ],
        [
            {"from": "s", "to": "fan"},
            {"from": "fan", "to": "a"},
            {"from": "fan", "to": "b"},
            {"from": "a", "to": "join", "type": "join", "join_key": "g"},
            {"from": "b", "to": "join", "type": "join", "join_key": "g"},
            {"from": "join", "to": "e"},
        ],
        domain="workflow",
    )
    assert find(validate_graph(graph), "E003") == []


# ==================== 4. E004 死循环 ====================


def test_e004_cycle_that_cannot_reach_end() -> None:
    """两个真实出口、都绕回循环头 —— 结构全合法，但永远到不了 END。"""
    graph = draft(
        [
            {"id": "s", "kind": "START"},
            {"id": "c", "kind": "CONDITION", "params": {"expr": "n > 0"}},
            {"id": "w", "kind": "WHILE", "params": {"expr": "i < 3"}},
            {"id": "p1", "kind": "PROCESS", "params": {"assign": "x = 1"}},
            {"id": "p2", "kind": "PROCESS", "params": {"assign": "y = 2"}},
            {"id": "e", "kind": "END"},
        ],
        [
            {"from": "s", "to": "c"},
            {"from": "c", "to": "e", "label": "True", "type": "conditional"},
            {"from": "c", "to": "w", "label": "False", "type": "conditional"},
            {"from": "w", "to": "p1", "label": "True", "type": "conditional"},
            {"from": "w", "to": "p2", "label": "False", "type": "conditional"},
            {"from": "p1", "to": "w"},
            {"from": "p2", "to": "w"},
        ],
        variables={"n": {"type": "int", "default": 1}, "i": {"type": "int", "default": 0}},
    )
    issues = find(validate_graph(graph), "E004")
    assert len(issues) == 1  # 同一片环路只报一次
    assert issues[0].severity == "error"
    assert "死循环" in issues[0].message
    for node in ("w", "p1", "p2"):
        assert node in issues[0].message


def test_e004_while_true_literal() -> None:
    graph = draft(
        [
            {"id": "s", "kind": "START"},
            {"id": "w", "kind": "WHILE", "params": {"expr": "True"}},
            {"id": "p", "kind": "PROCESS", "params": {"assign": "x = 1"}},
            {"id": "e", "kind": "END"},
        ],
        [
            {"from": "s", "to": "w"},
            {"from": "w", "to": "p", "label": "True", "type": "conditional"},
            {"from": "w", "to": "e", "label": "False", "type": "conditional"},
            {"from": "p", "to": "w"},
        ],
    )
    issues = find(validate_graph(graph), "E004")
    assert [i.node_id for i in issues] == ["w"]
    assert "恒为真" in issues[0].message


def test_e004_workflow_cycle_is_rejected() -> None:
    """工作流是 DAG：A→B→A 结构校验拦不住（只拦自环），必须由 A8 报出来。"""
    graph = draft(
        [
            {"id": "s", "kind": "START"},
            {"id": "a", "kind": "WAIT", "params": {"ms": 10}},
            {"id": "b", "kind": "WAIT", "params": {"ms": 10}},
            {"id": "e", "kind": "END"},
        ],
        [
            {"from": "s", "to": "a"},
            {"from": "a", "to": "b"},
            {"from": "b", "to": "a"},
            {"from": "b", "to": "e"},
        ],
        domain="workflow",
    )
    issues = find(validate_graph(graph), "E004")
    assert len(issues) == 1
    assert "工作流不允许环" in issues[0].message


def test_e004_no_path_to_end() -> None:
    """所有分支都往回绕，一个 END 也到不了。"""
    graph = draft(
        [
            {"id": "s", "kind": "START"},
            {"id": "p", "kind": "PROCESS", "params": {"assign": "x = 1"}},
            {"id": "e", "kind": "END"},
        ],
        [{"from": "s", "to": "p"}, {"from": "p", "to": "s"}],
    )
    issues = find(validate_graph(graph), "E004")
    assert any("到不了任何 END" in i.message for i in issues)


# ==================== 5. E005 表达式错误 ====================


def test_e005_syntax_error_in_condition() -> None:
    graph = draft(
        [
            {"id": "s", "kind": "START"},
            {"id": "c", "kind": "CONDITION", "params": {"expr": "x >"}},
            {"id": "e", "kind": "END"},
        ],
        [
            {"from": "s", "to": "c"},
            {"from": "c", "to": "e", "label": "True", "type": "conditional"},
            {"from": "c", "to": "s", "label": "False", "type": "conditional"},
        ],
    )
    issues = find(validate_graph(graph), "E005")
    assert [i.node_id for i in issues] == ["c"]
    assert "语法错误" in issues[0].message


def test_e005_undeclared_variable_suggests_typo() -> None:
    graph = draft(
        [
            {"id": "s", "kind": "START"},
            {"id": "p", "kind": "PROCESS", "params": {"assign": "total = totl + 1"}},
            {"id": "e", "kind": "END"},
        ],
        [{"from": "s", "to": "p"}, {"from": "p", "to": "e"}],
        variables={"total": {"type": "int", "default": 0}},
    )
    issues = find(validate_graph(graph), "E005")
    assert [i.node_id for i in issues] == ["p"]
    assert "未声明" in issues[0].message
    assert "total" in issues[0].message  # 给出"是否想用"的提示


def test_e005_rejects_white_list_violation() -> None:
    """白名单外语法（方法调用 / 属性访问）必须在执行前报出来。"""
    graph = draft(
        [
            {"id": "s", "kind": "START"},
            {"id": "p", "kind": "PROCESS", "params": {"assign": "x = 'abc'.upper()"}},
            {"id": "e", "kind": "END"},
        ],
        [{"from": "s", "to": "p"}, {"from": "p", "to": "e"}],
    )
    issues = find(validate_graph(graph), "E005")
    assert [i.node_id for i in issues] == ["p"]
    assert "方法调用" in issues[0].message or "不支持" in issues[0].message


def test_e005_rejects_illegal_assignment_target() -> None:
    """链式赋值 / 元组解包都不支持，提示里要说清怎么写。"""
    graph = draft(
        [
            {"id": "s", "kind": "START"},
            {"id": "p", "kind": "PROCESS", "params": {"assign": "a = b = 1"}},
            {"id": "e", "kind": "END"},
        ],
        [{"from": "s", "to": "p"}, {"from": "p", "to": "e"}],
    )
    issues = find(validate_graph(graph), "E005")
    assert [i.node_id for i in issues] == ["p"]
    assert "赋值目标" in issues[0].message


def test_e005_rejects_augmented_assign_on_unknown_name() -> None:
    graph = draft(
        [
            {"id": "s", "kind": "START"},
            {"id": "p", "kind": "PROCESS", "params": {"assign": "ghost += 1"}},
            {"id": "e", "kind": "END"},
        ],
        [{"from": "s", "to": "p"}, {"from": "p", "to": "e"}],
    )
    assert [i.node_id for i in find(validate_graph(graph), "E005")] == ["p"]


def test_e005_rejects_bad_for_variable() -> None:
    graph = draft(
        [
            {"id": "s", "kind": "START"},
            {"id": "f", "kind": "FOR", "params": {"var": "1i", "iter": "range(3)"}},
            {"id": "p", "kind": "PROCESS", "params": {"assign": "x = 1"}},
            {"id": "e", "kind": "END"},
        ],
        [
            {"from": "s", "to": "f"},
            {"from": "f", "to": "p", "label": "True", "type": "conditional"},
            {"from": "f", "to": "e", "label": "False", "type": "conditional"},
            {"from": "p", "to": "f"},
        ],
    )
    issues = find(validate_graph(graph), "E005")
    assert [i.node_id for i in issues] == ["f"]
    assert "循环变量" in issues[0].message


def test_e005_accepts_for_loop_reference_to_loop_var() -> None:
    """`i` 由 FOR 自己写入，`i * 2` 不应被判成未声明变量。"""
    graph = draft(
        [
            {"id": "s", "kind": "START"},
            {"id": "f", "kind": "FOR", "params": {"var": "i", "iter": "range(3)"}},
            {"id": "p", "kind": "PROCESS", "params": {"assign": "total = i * 2"}},
            {"id": "e", "kind": "END"},
        ],
        [
            {"from": "s", "to": "f"},
            {"from": "f", "to": "p", "label": "True", "type": "conditional"},
            {"from": "f", "to": "e", "label": "False", "type": "conditional"},
            {"from": "p", "to": "f"},
        ],
        variables={"total": {"type": "int", "default": 0}},
    )
    assert find(validate_graph(graph), "E005") == []


# ==================== 6. 性质：只读 / 不抛异常 / 编码不重叠 ====================


def test_diagnosis_never_executes_expressions() -> None:
    """`1 / 0` 静态看完全合法，诊断阶段不得求值（否则会误报也违反只读原则）。"""
    graph = draft(
        [
            {"id": "s", "kind": "START"},
            {"id": "p", "kind": "PROCESS", "params": {"assign": "x = 1 / 0"}},
            {"id": "e", "kind": "END"},
        ],
        [{"from": "s", "to": "p"}, {"from": "p", "to": "e"}],
    )
    assert validate_graph(graph) == []


def test_never_raises_on_broken_draft() -> None:
    """连 START 都没有的图也必须能出诊断，不能炸。"""
    graph = draft([{"id": "p", "kind": "PROCESS"}], [])
    issues = validate_graph(graph)  # 不抛异常即为通过
    assert isinstance(issues, list)
    assert "E001" in codes(issues)


def test_only_exxx_codes_are_produced() -> None:
    """Sxxx 归结构校验，本模块只产出 Exxx——两套编码不能串味。"""
    graph = draft([{"id": "p", "kind": "PROCESS", "params": {"assign": "x = 1"}}], [])
    assert all(issue.code.startswith("E") for issue in validate_graph(graph))


def test_issues_are_sorted_by_code_then_node() -> None:
    graph = draft(
        [
            {"id": "s", "kind": "START"},
            {"id": "orphan", "kind": "PROCESS", "params": {"assign": "y = 2"}},
            {"id": "p", "kind": "PROCESS", "params": {"assign": "x = 1"}},
            {"id": "e", "kind": "END"},
        ],
        [{"from": "s", "to": "p"}, {"from": "p", "to": "e"}],
    )
    issues = validate_graph(graph)
    keys = [(issue.code, issue.node_id or "") for issue in issues]
    assert keys == sorted(keys)


def test_every_issue_is_renderable() -> None:
    """C 的诊断报告页直接渲染 Issue：四个字段都不能是空的。"""
    graph = draft([{"id": "p", "kind": "PROCESS"}], [])
    for issue in validate_graph(graph):
        assert issue.code.startswith("E")
        assert issue.severity in {"error", "warning"}
        assert issue.message and issue.node_id is not None


# ==================== 8. 一张坏图命中全部 5 类 ====================


def test_all_five_codes_on_one_broken_graph() -> None:
    """A8 验收口径："5 类错误全中"。

    这张图是给演示准备的"什么都错"的样本：表达式写错、循环没有出口、
    变量拼错、还有一个孤儿节点。它也是 C 的诊断报告页最好的联调素材。
    """
    graph = draft(
        [
            {"id": "start", "kind": "START"},
            {"id": "cond", "kind": "CONDITION", "params": {"expr": "n >"}},
            {"id": "loop", "kind": "WHILE", "params": {"expr": "i < n"}},
            {"id": "body", "kind": "PROCESS", "params": {"assign": "ttl = tt + 1"}},
            {"id": "orphan", "kind": "OUTPUT", "params": {"expr": "total"}},
            {"id": "end", "kind": "END"},
        ],
        [
            {"from": "start", "to": "cond"},
            {"from": "cond", "to": "loop", "label": "True", "type": "conditional"},
            {"from": "cond", "to": "end", "label": "False", "type": "conditional"},
            {"from": "loop", "to": "body", "label": "True", "type": "conditional"},
            {"from": "loop", "to": "body", "label": "False", "type": "conditional"},
            {"from": "body", "to": "loop"},
        ],
        variables={"n": {"type": "int", "default": 3}},
    )
    issues = validate_graph(graph)
    assert set(codes(issues)) == {"E001", "E002", "E003", "E004", "E005"}
    # 有 error 就说明这张图不该被执行，界面据此禁用"运行"按钮
    assert has_errors(issues) is True


# ==================== 9. 门面接入（A9 的一部分） ====================


def test_app_service_validate_delegates() -> None:
    service = AppService()
    assert service.validate(load_graph(FIXTURES / "sum_to_n.flow.json")) == []


def test_app_service_reports_issues_for_broken_graph() -> None:
    issues = AppService().validate(draft([{"id": "p", "kind": "PROCESS"}], []))
    assert "E001" in codes(issues)


# ==================== 8. 摘要工具 ====================


def test_summarize_and_has_errors() -> None:
    none: list[Issue] = []
    assert summarize(none) == "通过（无问题）"
    assert has_errors(none) is False

    graph = draft(
        [
            {"id": "s", "kind": "START"},
            {"id": "orphan", "kind": "WAIT", "params": {"ms": 1}},
            {"id": "e", "kind": "END"},
        ],
        [{"from": "s", "to": "e"}, {"from": "orphan", "to": "e"}],
        domain="workflow",
    )
    issues = validate_graph(graph)
    assert [i.code for i in issues] == ["E002"]  # 只有一条警告，没有 error
    assert summarize(issues) == "0 个错误 / 1 个警告"
    assert has_errors(issues) is False

    broken = validate_graph(draft([{"id": "p", "kind": "PROCESS"}], []))
    assert has_errors(broken) is True
    assert summarize(broken).startswith("1 个错误")
