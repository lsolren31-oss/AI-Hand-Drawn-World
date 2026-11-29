"""分支覆盖的回归锁（B18 续）。

要钉住的五件事：

1. **覆盖是"执行器自己记的"**：用事件里的 `next_node` 还原走过的边，不靠二次执行、
   也不靠在表达式里埋点；
2. **没走到的分支必须点名**：只报一个百分比等于没说 —— 用户要的是"哪条路没验"；
3. **空 traces 返回空覆盖，不是"全覆盖"**：这是最危险的一种默认值；
4. **被截断的事件流不许当准数**：`truncated` 要跟着一起报出来；
5. **名字要说人话**：节点没有 label 时用它的表达式（`pwd_len >= 6`），不是 `f_n0_ok`。
"""

from __future__ import annotations

from types import SimpleNamespace

from engines.coverage import (
    ORIGIN_TRIAL,
    ORIGIN_USER,
    ORIGIN_WITNESS,
    TRIAL,
    RunTrace,
    analyze,
    branches_of,
    trace_from_events,
)
from ir import parse_graph


def _graph() -> object:
    """n >= 3 ? "大" : "小" —— 一个最小可用的二分支流程图。"""
    return parse_graph(
        {
            "schema_version": "1.0",
            "domain": "flowchart",
            "name": "大小",
            "nodes": [
                {"id": "start", "kind": "START"},
                {"id": "ask", "kind": "INPUT", "params": {"var": "n"}},
                {"id": "gate", "kind": "CONDITION", "params": {"expr": "n >= 3"}},
                {"id": "big", "kind": "PROCESS", "params": {"assign": "msg = '大'"}},
                {"id": "small", "kind": "PROCESS", "params": {"assign": "msg = '小'"}},
                {"id": "show", "kind": "OUTPUT", "params": {"expr": "msg"}},
                {"id": "end", "kind": "END"},
            ],
            "edges": [
                {"from": "start", "to": "ask"},
                {"from": "ask", "to": "gate"},
                {"from": "gate", "to": "big", "label": "True", "type": "conditional"},
                {"from": "gate", "to": "small", "label": "False", "type": "conditional"},
                {"from": "big", "to": "show"},
                {"from": "small", "to": "show"},
                {"from": "show", "to": "end"},
            ],
            "variables": {"n": {"type": "int", "default": 0}, "msg": {"type": "str", "default": ""}},
            "provenance": {"source": "manual"},
        }
    )


def _events(pairs: list[tuple[str, str | None]]) -> list[SimpleNamespace]:
    """把 (当前节点, 下一步) 压成事件对象 —— 只带 coverage 需要的两个字段。"""
    return [SimpleNamespace(node_id=node, next_node=nxt) for node, nxt in pairs]


def _big_run(index: int = 1) -> RunTrace:
    return trace_from_events(
        index,
        _events(
            [
                ("start", "ask"),
                ("ask", "gate"),
                ("gate", "big"),
                ("big", "show"),
                ("show", "end"),
                ("end", None),
            ]
        ),
    )


# ---------------------------------------------------------------- 路径还原


def test_trace_uses_next_node_and_dedupes_repeats() -> None:
    """循环会把同一条边记很多次，覆盖只关心"走到过没有"。"""
    events = _events([("a", "b"), ("b", "a"), ("a", "b"), ("b", None)])
    trace = trace_from_events(7, events)
    assert trace.index == 7
    assert trace.edges == (("a", "b"), ("b", "a"))
    assert trace.visited == ("a", "b")


def test_trace_keeps_the_truncation_flag() -> None:
    """事件流被截断过就要记下来 —— 拿失真的数字下结论比没数字更糟。"""
    trace = trace_from_events(1, _events([("a", "b")]), truncated=True)
    assert trace.truncated is True


# ---------------------------------------------------------------- 对齐


def test_no_traces_means_no_coverage_not_full_coverage() -> None:
    """没有运行就没有覆盖。返回"全覆盖"是最危险的默认值。"""
    coverage = analyze(_graph(), [])
    assert coverage.branches == ()
    assert coverage.covered == 0
    assert coverage.total == 0
    assert coverage.complete is False, "空覆盖不能被当成齐全"


def test_missing_branch_is_named_not_just_counted() -> None:
    """只走 True 分支时，False 分支要被点名 —— 百分比帮不了用户。"""
    coverage = analyze(_graph(), [_big_run()])
    assert coverage.total == 2
    assert coverage.covered == 1
    assert coverage.percent == 50
    missing = coverage.missing
    assert len(missing) == 1
    assert missing[0].label == "False"
    assert "False" in coverage.advice
    assert "一条用例都没走过" in coverage.advice


def test_branch_name_uses_the_expression_not_the_node_id() -> None:
    """节点没有 label 时用表达式：`判断 n >= 3 的 False 分支`。

    说"判断 gate 的 False 分支"用户还得回图里去找 gate 是哪个框。
    """
    coverage = analyze(_graph(), [_big_run()])
    assert "n >= 3" in coverage.branches[0].name
    assert "gate" not in coverage.branches[0].name


def test_taken_by_records_which_case_walked_it() -> None:
    """被哪几条用例走过要说清：同一条分支容易被好几条用例重复覆盖。"""
    small = trace_from_events(
        2,
        _events(
            [
                ("start", "ask"),
                ("ask", "gate"),
                ("gate", "small"),
                ("small", "show"),
                ("show", "end"),
            ]
        ),
    )
    coverage = analyze(_graph(), [_big_run(1), small])
    assert coverage.complete is True
    by_label = {item.label: item for item in coverage.branches}
    assert by_label["True"].who == "第 1 条"
    assert by_label["False"].who == "第 2 条"
    assert "每条分支都至少走过一次" in coverage.advice


def test_never_visited_excludes_start_and_end() -> None:
    """start/end 一定会被走到，把它们列进"没走到"只会让名单莫名其妙。"""
    coverage = analyze(_graph(), [_big_run()])
    assert "start" not in coverage.never_visited
    assert "end" not in coverage.never_visited
    assert "small" in coverage.never_visited


def test_linear_graph_has_no_branches() -> None:
    """线性流程没有分支：覆盖这块不该硬凑出一个 0/0 的百分比。"""
    graph = parse_graph(
        {
            "schema_version": "1.0",
            "domain": "flowchart",
            "name": "直线",
            "nodes": [
                {"id": "start", "kind": "START"},
                {"id": "work", "kind": "PROCESS", "params": {"assign": "x = 1"}},
                {"id": "end", "kind": "END"},
            ],
            "edges": [
                {"from": "start", "to": "work"},
                {"from": "work", "to": "end"},
            ],
            "variables": {"x": {"type": "int", "default": 0}},
            "provenance": {"source": "manual"},
        }
    )
    coverage = analyze(graph, [trace_from_events(1, _events([("start", "work"), ("work", "end")]))])
    assert coverage.branches == ()
    assert "没有分支" in coverage.summary
    assert coverage.complete is True


def test_while_node_counts_as_branches() -> None:
    """循环的两个出口（继续 / 退出）同样要覆盖 —— 循环体一次都没进去也是常见坑。"""
    graph = parse_graph(
        {
            "schema_version": "1.0",
            "domain": "flowchart",
            "name": "循环",
            "nodes": [
                {"id": "start", "kind": "START"},
                {"id": "init", "kind": "PROCESS", "params": {"assign": "i = 0"}},
                {"id": "loop", "kind": "WHILE", "params": {"expr": "i < 3"}},
                {"id": "body", "kind": "PROCESS", "params": {"assign": "i = i + 1"}},
                {"id": "end", "kind": "END"},
            ],
            "edges": [
                {"from": "start", "to": "init"},
                {"from": "init", "to": "loop"},
                {"from": "loop", "to": "body", "label": "True", "type": "conditional"},
                {"from": "body", "to": "loop"},
                {"from": "loop", "to": "end", "label": "False", "type": "conditional"},
            ],
            "variables": {"i": {"type": "int", "default": 0}},
            "provenance": {"source": "manual"},
        }
    )
    loop_taken = trace_from_events(
        1,
        _events(
            [
                ("start", "init"),
                ("init", "loop"),
                ("loop", "body"),
                ("body", "loop"),
                ("loop", "end"),
            ]
        ),
    )
    coverage = analyze(graph, [loop_taken])
    assert coverage.total == 2
    assert coverage.complete is True
    assert coverage.branches[0].kind == "循环"


def test_truncated_runs_mark_the_whole_coverage() -> None:
    """一条用例被截断，这次覆盖数字就不可信 —— 标在整体上，别藏在某一行里。"""
    coverage = analyze(_graph(), [RunTrace(index=1, truncated=True)])
    assert coverage.truncated is True


def test_trial_run_is_labelled_as_trial() -> None:
    """"系统试跑"要有个名字，否则界面上"第 0 条用例"会让人以为编号错了。"""
    coverage = analyze(_graph(), [_big_run(TRIAL)])
    assert coverage.branches[0].who == "试跑"
    assert coverage.branches[0].taken is True


def test_branches_of_lists_fork_points_without_any_run_data() -> None:
    """补用例那一步要的是"图上一共有哪些分支"，而那时还没有任何运行数据。

    所以分支清单必须能脱离 traces 单独取 —— 拿 ``analyze(graph, [])`` 顶替是不行的，
    它在空 traces 时按设计返回空覆盖。
    """
    listed = branches_of(_graph())
    assert [item.label for item in listed] == ["True", "False"]
    assert all(item.taken_by == () for item in listed)


def test_analyze_reports_the_same_branches_as_branches_of() -> None:
    """两条路必须给出同一份清单，否则界面上的 ⬜ 和补出来的建议会对不上号。"""
    graph = _graph()
    keys = [(item.node_id, item.target) for item in branches_of(graph)]
    covered = [(item.node_id, item.target) for item in analyze(graph, [_big_run()]).branches]
    assert covered == keys


# ---------------------------------------------------------------- 覆盖看板：这条分支是谁走到的
#
# `分支 4/4 走到` 和"4 条都是我自己想的"不是一回事：补出来的用例是机器为了踩到那条边
# 挑的输入。混在一行里说，用户会以为覆盖是自己想全的。


def _by(index: int, target: str, origin: str) -> RunTrace:
    """一条走完整条路径的 trace，标好是谁挑的输入。

    走完整条（而不是只给一条边）是因为 ``complete`` 还要求"没有框被漏掉" ——
    只造一条边的话，那些没被 visited 的框会让它永远不齐全。
    """
    rest = [("big", "show")] if target == "big" else [("small", "show")]
    return trace_from_events(
        index,
        _events([("start", "ask"), ("ask", "gate"), ("gate", target), *rest,
                 ("show", "end"), ("end", None)]),
        origin=origin,
    )


def test_branch_walked_only_by_a_suggested_case_is_borrowed() -> None:
    coverage = analyze(_graph(), [_by(1, "big", ORIGIN_WITNESS), _by(2, "small", ORIGIN_USER)])
    assert [item.label for item in coverage.borrowed] == ["True"]
    assert [item.label for item in coverage.mine] == ["False"]
    assert coverage.dashboard == {"mine": 1, "borrowed": 1, "trial_only": 0, "missing": 0}


def test_users_own_case_wins_when_both_walked_the_same_branch() -> None:
    """自己写的用例也走过这条分支，就算自己的 —— 补的那条只是重复劳动。"""
    coverage = analyze(_graph(), [_by(1, "big", ORIGIN_WITNESS), _by(2, "big", ORIGIN_USER)])
    assert [item.label for item in coverage.mine] == ["True"]
    assert coverage.borrowed == ()


def test_trial_only_branch_is_neither_mine_nor_borrowed() -> None:
    """只被试跑走过的分支单独一栏：既不是你想的，也不是补的。"""
    coverage = analyze(_graph(), [_by(TRIAL, "big", ORIGIN_TRIAL)])
    assert [item.label for item in coverage.trial_only] == ["True"]
    assert coverage.mine == () and coverage.borrowed == ()


def test_missing_branch_is_not_counted_as_borrowed() -> None:
    coverage = analyze(_graph(), [_by(1, "big", ORIGIN_WITNESS)])
    assert [item.label for item in coverage.missing] == ["False"]
    assert coverage.dashboard["missing"] == 1


def test_summary_admits_how_many_branches_were_merely_borrowed() -> None:
    """summary 里要带着这句话：不写出来，4/4 就是在替用户把话吞掉。"""
    coverage = analyze(_graph(), [_by(1, "big", ORIGIN_WITNESS), _by(2, "small", ORIGIN_WITNESS)])
    assert "其中 2 条只靠补出来的用例走到" in coverage.summary


def test_summary_stays_clean_when_every_branch_is_yours() -> None:
    coverage = analyze(_graph(), [_by(1, "big", ORIGIN_USER), _by(2, "small", ORIGIN_USER)])
    assert coverage.summary == "分支 2/2 走到"


def test_who_of_marks_the_suggested_case() -> None:
    """分支那一行要能看出"这条是补出来的用例走的"。"""
    coverage = analyze(_graph(), [_by(1, "big", ORIGIN_WITNESS), _by(2, "small", ORIGIN_USER)])
    marked = coverage.who_of(coverage.branches[0])
    assert marked == "第 1 条 · 补的"
    assert coverage.who_of(coverage.branches[1]) == "第 2 条"


def test_advice_points_at_the_borrowed_branches() -> None:
    """全覆盖但有补的：不能只说"图里每条分支都至少走过一次"。"""
    coverage = analyze(_graph(), [_by(1, "big", ORIGIN_WITNESS), _by(2, "small", ORIGIN_WITNESS)])
    assert coverage.complete is True
    assert "靠补出来的用例走到的" in coverage.advice
    assert "别的等价输入" in coverage.advice


def test_unknown_trace_falls_back_to_being_yours() -> None:
    """查不到的编号按"自己写的"算：把用户的用例误标成机器补的更伤。"""
    coverage = analyze(_graph(), [_by(1, "big", ORIGIN_WITNESS)])
    assert coverage.origin_of(99) == ORIGIN_USER
    assert coverage.origin_of(TRIAL) == ORIGIN_TRIAL
