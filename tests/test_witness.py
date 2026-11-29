"""补用例骨架的回归锁（B18 续 5）。

要钉住的四件事，每一件都是这条链路可能"看起来很成功"的地方：

1. **建议是真跑出来的**，不是按类型猜的：拿建议里的输入再执行一次，那条边必须在
   事件流里出现；
2. **期望永远是空的**：替用户把现有输出抄成 ``expect``，那条用例就永远会绿，
   等于自己给自己盖章；
3. **试不出来就说试不出来**：被前面的条件挡住的分支要进 ``unreached`` 并说清
   "这是图的问题"，绝不编一组"看着像能走到"的输入；
4. **跑挂的那组不能当建议**：它混进去只会让用户看到一片💥，而真正该改的是图。
"""

from __future__ import annotations

from engines.blueprint import prove
from engines.coverage import branches_of, trace_from_events
from engines.execution_engine import execute_graph
from engines.witness import MAX_ATTEMPTS, search, trial_inputs
from ir import parse_graph
from services import AppService


def _mk(nodes: list[dict], edges: list[dict], variables: dict | None = None) -> object:
    return parse_graph(
        {
            "schema_version": "1.0",
            "domain": "flowchart",
            "name": "测试图",
            "nodes": nodes,
            "edges": edges,
            "variables": variables or {},
            "provenance": {"source": "manual"},
        }
    )


def _register() -> object:
    """注册：密码够 6 位且用户名非空才算成功（就是 expand 出来的那种形状）。"""
    return _mk(
        [
            {"id": "start", "kind": "START"},
            {"id": "ask_u", "kind": "INPUT", "params": {"var": "user"}},
            {"id": "ask_p", "kind": "INPUT", "params": {"var": "pwd"}},
            {"id": "len_u", "kind": "PROCESS", "params": {"assign": "name_len = len(user)"}},
            {"id": "len_p", "kind": "PROCESS", "params": {"assign": "pwd_len = len(pwd)"}},
            {"id": "gate", "kind": "CONDITION",
             "params": {"expr": "pwd_len >= 6 and name_len >= 1"}},
            {"id": "good", "kind": "PROCESS", "params": {"assign": "msg = '注册成功'"}},
            {"id": "bad", "kind": "PROCESS", "params": {"assign": "msg = '密码太短'"}},
            {"id": "show", "kind": "OUTPUT", "params": {"expr": "msg"}},
            {"id": "end", "kind": "END"},
        ],
        [
            {"from": "start", "to": "ask_u"},
            {"from": "ask_u", "to": "ask_p"},
            {"from": "ask_p", "to": "len_u"},
            {"from": "len_u", "to": "len_p"},
            {"from": "len_p", "to": "gate"},
            {"from": "gate", "to": "good", "label": "True", "type": "conditional"},
            {"from": "gate", "to": "bad", "label": "False", "type": "conditional"},
            {"from": "good", "to": "show"},
            {"from": "bad", "to": "show"},
            {"from": "show", "to": "end"},
        ],
        {
            "user": {"type": "str", "default": ""},
            "pwd": {"type": "str", "default": ""},
            "name_len": {"type": "int", "default": 0},
            "pwd_len": {"type": "int", "default": 0},
            "msg": {"type": "str", "default": ""},
        },
    )


def _shadowed() -> object:
    """x >= 10 之后又问 x < 5 —— 那个 True 分支**任何输入都到不了**。"""
    return _mk(
        [
            {"id": "start", "kind": "START"},
            {"id": "ask", "kind": "INPUT", "params": {"var": "x"}},
            {"id": "first", "kind": "CONDITION", "params": {"expr": "x >= 10"}},
            {"id": "second", "kind": "CONDITION", "params": {"expr": "x < 5"}},
            {"id": "a", "kind": "PROCESS", "params": {"assign": "r = 1"}},
            {"id": "b", "kind": "PROCESS", "params": {"assign": "r = 2"}},
            {"id": "show", "kind": "OUTPUT", "params": {"expr": "r"}},
            {"id": "end", "kind": "END"},
        ],
        [
            {"from": "start", "to": "ask"},
            {"from": "ask", "to": "first"},
            {"from": "first", "to": "second", "label": "True", "type": "conditional"},
            {"from": "first", "to": "a", "label": "False", "type": "conditional"},
            {"from": "second", "to": "a", "label": "True", "type": "conditional"},
            {"from": "second", "to": "b", "label": "False", "type": "conditional"},
            {"from": "a", "to": "show"},
            {"from": "b", "to": "show"},
            {"from": "show", "to": "end"},
        ],
        {"x": {"type": "int", "default": 0}, "r": {"type": "int", "default": 0}},
    )


def _exact(value: int) -> object:
    """`len(s) == N` —— 只有**正好那个长度**才走得到 True 分支。"""
    return _mk(
        [
            {"id": "start", "kind": "START"},
            {"id": "ask", "kind": "INPUT", "params": {"var": "s"}},
            {"id": "gate", "kind": "CONDITION", "params": {"expr": f"len(s) == {value}"}},
            {"id": "hit", "kind": "PROCESS", "params": {"assign": "msg = '正好'"}},
            {"id": "miss", "kind": "PROCESS", "params": {"assign": "msg = '不对'"}},
            {"id": "show", "kind": "OUTPUT", "params": {"expr": "msg"}},
            {"id": "end", "kind": "END"},
        ],
        [
            {"from": "start", "to": "ask"},
            {"from": "ask", "to": "gate"},
            {"from": "gate", "to": "hit", "label": "True", "type": "conditional"},
            {"from": "gate", "to": "miss", "label": "False", "type": "conditional"},
            {"from": "hit", "to": "show"},
            {"from": "miss", "to": "show"},
            {"from": "show", "to": "end"},
        ],
        {"s": {"type": "str", "default": ""}, "msg": {"type": "str", "default": ""}},
    )


def _always_crash() -> object:
    """不管你给什么，进判断之前就先抛类型错误 —— 没有一个输入是能用的。"""
    return _mk(
        [
            {"id": "start", "kind": "START"},
            {"id": "ask", "kind": "INPUT", "params": {"var": "n"}},
            {"id": "boom", "kind": "PROCESS", "params": {"assign": "r = n + 'x'"}},
            {"id": "gate", "kind": "CONDITION", "params": {"expr": "n >= 1"}},
            {"id": "hit", "kind": "PROCESS", "params": {"assign": "msg = '大'"}},
            {"id": "miss", "kind": "PROCESS", "params": {"assign": "msg = '小'"}},
            {"id": "show", "kind": "OUTPUT", "params": {"expr": "msg"}},
            {"id": "end", "kind": "END"},
        ],
        [
            {"from": "start", "to": "ask"},
            {"from": "ask", "to": "boom"},
            {"from": "boom", "to": "gate"},
            {"from": "gate", "to": "hit", "label": "True", "type": "conditional"},
            {"from": "gate", "to": "miss", "label": "False", "type": "conditional"},
            {"from": "hit", "to": "show"},
            {"from": "miss", "to": "show"},
            {"from": "show", "to": "end"},
        ],
        {"n": {"type": "int", "default": 0}, "r": {"type": "str", "default": ""},
         "msg": {"type": "str", "default": ""}},
    )


# ==================== 核心：建议是真跑出来的 ====================


def test_suggested_inputs_really_walk_that_branch() -> None:
    """这是整件事的立身之本：拿建议里的输入再跑一次，那条边必须真的被踩到。

    做不到这一点，整个功能就退化成"按类型瞎给一个值"，而用户是拿它去补用例的。
    """
    graph = _register()
    found = search(graph, cases=[{"inputs": {"user": "alice", "pwd": "abcdefgh"}}])
    assert len(found.suggestions) == 1
    item = found.suggestions[0]
    result = execute_graph(graph, item.inputs)
    trace = trace_from_events(1, result.events, result.events_truncated)
    assert (item.branch.node_id, item.branch.target) in trace.edges
    assert item.actual == "密码太短"  # 它现在跑出什么，也照实写在建议上


def test_suggestion_never_carries_an_expectation() -> None:
    """期望必须留空。抄一份现有输出进去，那条用例就永远会绿 —— 自己给自己盖章。"""
    found = search(_register(), cases=[{"inputs": {"user": "alice", "pwd": "abcdefgh"}}])
    case = found.cases[0]
    assert case["expect"] == ""
    assert case["inputs"]["pwd"] != ""
    assert "False" in case["label"]  # 抬头说清它为什么被造出来


def test_suggestion_mentions_what_it_prints_now() -> None:
    """期望留空，但"现在跑出来什么"要照实给：用户得看着它决定该写什么。"""
    item = search(_register(), cases=[{"inputs": {"user": "alice", "pwd": "abcdefgh"}}]).suggestions[0]
    assert "密码太短" in item.note
    assert "抄进期望" in item.note


# ==================== 边界：试值要试到点上 ====================


def test_exact_length_branch_is_reached_through_boundary_values() -> None:
    """`len(s) == 9` 这种条件，按类型的固定几档值全试不到 —— 必须照图里的数字造边界值。"""
    found = search(_exact(9))
    true_branch = next(item for item in found.suggestions if item.branch.label == "True")
    assert len(true_branch.inputs["s"]) == 9


def test_int_boundary_comes_from_the_number_in_the_expression() -> None:
    """`n == 15` 里的 15 不在默认候选里，得从表达式身上读出来。"""
    graph = _mk(
        [
            {"id": "start", "kind": "START"},
            {"id": "ask", "kind": "INPUT", "params": {"var": "n"}},
            {"id": "gate", "kind": "CONDITION", "params": {"expr": "n == 15"}},
            {"id": "hit", "kind": "PROCESS", "params": {"assign": "r = 1"}},
            {"id": "miss", "kind": "PROCESS", "params": {"assign": "r = 0"}},
            {"id": "show", "kind": "OUTPUT", "params": {"expr": "r"}},
            {"id": "end", "kind": "END"},
        ],
        [
            {"from": "start", "to": "ask"},
            {"from": "ask", "to": "gate"},
            {"from": "gate", "to": "hit", "label": "True", "type": "conditional"},
            {"from": "gate", "to": "miss", "label": "False", "type": "conditional"},
            {"from": "hit", "to": "show"},
            {"from": "miss", "to": "show"},
            {"from": "show", "to": "end"},
        ],
        {"n": {"type": "int", "default": 0}, "r": {"type": "int", "default": 0}},
    )
    found = search(graph)
    assert any(item.inputs["n"] == 15 for item in found.suggestions)


def test_trial_value_is_tried_first() -> None:
    """第一组候选就是试跑值：它已经走过的那条分支，建议里就该是它自己。"""
    graph = _register()
    found = search(graph)
    taken = {item.branch.label: item.inputs for item in found.suggestions}
    assert taken["True"] == trial_inputs(graph)


# ==================== 诚实：试不出来就说试不出来 ====================


def test_branch_shadowed_by_an_earlier_condition_is_reported_unreached() -> None:
    """`x >= 10` 之后问 `x < 5`：这个 True 分支任何输入都到不了。

    必须进 ``unreached`` 并被指成"图的问题"，而不是随便给一组输入糊过去。
    """
    found = search(_shadowed())
    assert [item.label for item in found.unreached] == ["True"]
    assert "图的问题" in found.advice
    # 另外三条分支都得给出真建议，不能因为一条走不到就整块作废
    assert len(found.suggestions) == 3


def test_limit_stops_the_search_and_says_so() -> None:
    """撞到上限和"试遍了都走不到"不是一回事，界面上要能分清。"""
    found = search(_shadowed(), limit=1)
    assert found.attempts == 1
    assert found.exhausted is True
    assert "上限" in found.advice


def test_default_limit_is_enough_for_a_two_branch_graph() -> None:
    found = search(_register())
    assert found.attempts < MAX_ATTEMPTS
    assert found.exhausted is False


def test_crashing_inputs_are_never_suggested() -> None:
    """跑挂的那组当建议最误导：用户拿去跑只看到💥，而该改的其实是图。"""
    found = search(_always_crash())
    assert found.suggestions == ()
    assert found.crashed > 0
    assert "跑挂" in found.advice


def test_nothing_missing_means_nothing_to_say() -> None:
    """两分支都被走过时不要硬凑几条出来 —— 那正是"用例越多越好"的坏建议。"""
    found = search(
        _register(),
        cases=[
            {"inputs": {"user": "alice", "pwd": "abcdefgh"}},
            {"inputs": {"user": "alice", "pwd": "abc"}},
        ],
    )
    assert found.empty
    assert found.attempts == 0
    assert found.summary == "没有要补的分支"


def test_partial_case_inputs_are_filled_with_trial_values() -> None:
    """只给一个变量的用例，其余仍按试跑值 —— 不这样，"已走过"会被算错。

    这条用例只写了 ``pwd``；``user`` 用试跑值 ``demo123``（非空），所以 True 分支
    其实已经被走过，缺的只有 False 那条。
    """
    found = search(_register(), cases=[{"inputs": {"pwd": "abcdefgh"}}])
    assert [item.branch.label for item in found.suggestions] == ["False"]


def test_skip_avoids_recomputing_coverage() -> None:
    """已经知道走通了哪条边时，别再跑一遍用例。"""
    graph = _register()
    walked = branches_of(graph)[0]
    found = search(graph, skip={(walked.node_id, walked.target)})
    assert [item.branch.label for item in found.suggestions] == ["False"]


def test_limit_is_forced_to_at_least_one() -> None:
    """``limit=0`` 不该变成"一组都不试然后说没有建议"。"""
    found = search(_register(), limit=0)
    assert found.attempts == 1


# ==================== 门面：搜索在展开后的图上做 ====================


def test_facade_searches_the_expanded_graph() -> None:
    """用户给的是「注册」这种功能图，覆盖是在展开后的图上算的 —— 建议必须对得上。"""
    graph = parse_graph(
        {
            "schema_version": "1.0",
            "domain": "flowchart",
            "name": "注册",
            "nodes": [
                {"id": "s", "kind": "START"},
                {"id": "p", "kind": "PROCESS", "params": {"assign": "step1 = '注册：密码至少 6 位'"}},
                {"id": "e", "kind": "END"},
            ],
            "edges": [{"from": "s", "to": "p"}, {"from": "p", "to": "e"}],
            "provenance": {"source": "manual"},
        }
    )
    proof = prove(graph)
    missing = {item.name for item in proof.coverage.missing}
    found = AppService().suggest_cases(graph, cases=[{"inputs": {"user": "a", "pwd": "abcdefgh"}}])
    assert {item.branch.name for item in found.suggestions} == missing


def test_suggested_cases_run_as_only_ran_not_passed() -> None:
    """把建议原样丢回去跑：状态只能是「跑通」（没验结果），绝不能被算成「通过」。"""
    graph = _register()
    found = search(graph, cases=[{"inputs": {"user": "alice", "pwd": "abcdefgh"}}])
    proof = prove(graph, cases=found.cases)
    assert [item.status for item in proof.cases] == ["跑通"]
    assert proof.verdict == "可实现"  # 退回三段结论，不冒充"已验证"


def test_suggestion_marks_itself_as_made_by_the_machine() -> None:
    """建议用例要自带 ``origin = witness``：看板靠它把"补的"和"自己想的"分开算。"""
    found = search(_register(), cases=[{"inputs": {"user": "alice", "pwd": "abcdefgh"}}])
    assert found.cases[0]["origin"] == "witness"


def test_cases_from_witness_land_in_the_borrowed_column() -> None:
    """补出来的用例拿去跑，看板上必须落在"靠补的"那一栏，不能算成用户自己写的。"""
    graph = _register()
    found = search(graph, cases=[{"inputs": {"user": "alice", "pwd": "abcdefgh"}}])
    proof = prove(
        graph,
        cases=[{"inputs": {"user": "alice", "pwd": "abcdefgh"}, "expect": "注册成功"}, *found.cases],
    )
    assert proof.coverage.dashboard == {"mine": 1, "borrowed": 1, "trial_only": 0, "missing": 0}
    assert "其中 1 条只靠补出来的用例走到" in proof.coverage.summary
