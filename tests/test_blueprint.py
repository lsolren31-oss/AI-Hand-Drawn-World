"""「功能图 → 能跑的程序」的回归锁（B18）。

要钉住的四件事：

1. **识别**：`step1 = '注册'`（画板转出来的占位）与裸写「注册」都算功能块；
   一条真赋值（`total = total + i`）不算 —— 不能把程序当成功能图再展开一遍；
2. **真的能跑**：注册 / 登录展开后执行到底，输出是"注册成功""登录成功"，
   不是"跑完了但什么都没发生"；
3. **占位必须可见**：认不出的功能要出"部分可实现"，输出里带"占位"字样；
   把它算成"可实现"就是骗人（用户以为想法验过了，实际只跑了个空壳）；
4. **不许悄悄丢框**：功能框与普通框混用时拒绝展开，而不是把普通框删掉后说"可实现"；
5. **用例逐条算账**：一条用例只覆盖一条路径，所以 `Case` 是列表；哪条不过要点名，
   没给期望的只能算"跑通"（不能算通过）。
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from engines.blueprint import (
    Case,
    FunctionBlock,
    detect_functions,
    foreign_nodes,
    prove,
    realize,
)
from engines.coverage import ORIGIN_WITNESS
from engines.logic_validator import validate_graph
from engines.roundtrip import check_roundtrip
from ir import load_graph, parse_graph

FIXTURES = Path(__file__).resolve().parent / "fixtures" / "ir"


def _graph(blocks: list[str], *, name: str = "用户中心", variables: dict | None = None):
    """把一串功能名串成一条直线图（就像用户画的那样）。"""
    nodes = [{"id": "start", "kind": "START"}]
    edges: list[dict] = []
    prev = "start"
    for index, text in enumerate(blocks):
        nid = f"n{index}"
        nodes.append({"id": nid, "kind": "PROCESS", "params": {"assign": f"step{index} = '{text}'"}})
        edges.append({"from": prev, "to": nid})
        prev = nid
    nodes.append({"id": "end", "kind": "END"})
    edges.append({"from": prev, "to": "end"})
    return parse_graph(
        {
            "schema_version": "1.0",
            "domain": "flowchart",
            "name": name,
            "nodes": nodes,
            "edges": edges,
            "variables": variables or {},
            "provenance": {"source": "manual", "confidence": 1.0, "needs_review": False},
        }
    )


# ---------------------------------------------------------------- 识别


def test_placeholder_assign_is_recognized_as_a_function() -> None:
    """画板把不懂的框存成 `step1 = '注册'`，展开时要能认出引号里那句话。"""
    blocks = detect_functions(_graph(["注册"]))
    assert [(b.node_id, b.name) for b in blocks] == [("n0", "注册")]


def test_bare_text_process_is_also_a_function() -> None:
    """手写 IR 里可能直接就是「登录」两个字（没有 step 前缀）。"""
    graph = parse_graph(
        {
            "schema_version": "1.0",
            "domain": "flowchart",
            "name": "裸文字",
            "nodes": [
                {"id": "start", "kind": "START"},
                {"id": "a", "kind": "PROCESS", "params": {"assign": "登录"}},
                {"id": "end", "kind": "END"},
            ],
            "edges": [{"from": "start", "to": "a"}, {"from": "a", "to": "end"}],
            "variables": {},
            "provenance": {"source": "manual", "confidence": 1.0, "needs_review": False},
        }
    )
    assert [b.name for b in detect_functions(graph)] == ["登录"]


def test_real_statement_is_not_a_function_block() -> None:
    """纯程序图不能被当成"全是功能块"——否则会把真代码又展开一遍。"""
    graph = load_graph(FIXTURES / "sum_to_n.flow.json")
    assert detect_functions(graph) == []
    assert realize(graph) is None


# ---------------------------------------------------------------- 展开与运行


def test_register_then_login_runs_to_the_end() -> None:
    """两个功能都要真跑：输出得是"注册成功""登录成功"，不能只是"跑完了"。"""
    proof = prove(_graph(["注册", "登录"]))

    assert proof.verdict == "可实现", proof.detail
    assert proof.runnable and proof.steps > 0
    said = list(proof.outputs.values())
    assert "注册成功" in said, said
    assert "登录成功" in said, said


def test_unknown_function_is_placeholder_not_silently_done() -> None:
    """认不出的功能要出「部分可实现」，并且输出里明写占位。"""
    proof = prove(_graph(["注册", "登录", "下单"]))

    assert proof.verdict == "部分可实现", proof.detail
    assert proof.ok, "骨架是通的，所以 ok 仍为真"
    assert "下单" in " ".join(f.name for f in proof.realized.placeholders)
    assert any("占位" in str(v) for v in proof.outputs.values()), proof.outputs


def test_same_input_is_not_asked_twice() -> None:
    """注册问过 user / pwd，登录就不该再问一遍（否则用户要填两次同样的东西）。"""
    realized = realize(_graph(["注册", "登录"]))
    assert realized is not None
    asks = [n.params.get("var") for n in realized.graph.nodes if n.kind.value == "INPUT"]
    assert asks == ["user", "pwd"], asks


def test_user_input_frame_is_kept_and_reused() -> None:
    """用户自己画了「输入 n」，功能块就不该再插一个 INPUT。"""
    graph = parse_graph(
        {
            "schema_version": "1.0",
            "domain": "flowchart",
            "name": "带输入",
            "nodes": [
                {"id": "start", "kind": "START"},
                {"id": "in_n", "kind": "INPUT", "params": {"var": "n"}},
                {"id": "calc", "kind": "PROCESS", "params": {"assign": "step1 = '计算总和'"}},
                {"id": "end", "kind": "END"},
            ],
            "edges": [
                {"from": "start", "to": "in_n"},
                {"from": "in_n", "to": "calc"},
                {"from": "calc", "to": "end"},
            ],
            "variables": {"n": {"type": "int", "default": 0}},
            "provenance": {"source": "manual", "confidence": 1.0, "needs_review": False},
        }
    )
    realized = realize(graph)
    assert realized is not None
    inputs = [n for n in realized.graph.nodes if n.kind.value == "INPUT"]
    assert len(inputs) == 1, "用户的输入框要保留，但不要重复"
    assert prove(graph).inputs == {"n": 5}


def test_mixed_graph_is_refused_instead_of_dropping_frames() -> None:
    """功能框与普通框混用：拒绝展开并说清楚，而不是删掉那些框后说"可实现"。"""
    graph = parse_graph(
        {
            "schema_version": "1.0",
            "domain": "flowchart",
            "name": "混用",
            "nodes": [
                {"id": "start", "kind": "START"},
                {"id": "a", "kind": "PROCESS", "params": {"assign": "step1 = '注册'"}},
                {"id": "c", "kind": "CONDITION", "params": {"expr": "1 == 1"}},
                {"id": "end", "kind": "END"},
            ],
            "edges": [
                {"from": "start", "to": "a"},
                {"from": "a", "to": "c"},
                {"from": "c", "to": "end", "label": "True", "type": "conditional"},
                {"from": "c", "to": "end", "label": "False", "type": "conditional"},
            ],
            "variables": {},
            "provenance": {"source": "manual", "confidence": 1.0, "needs_review": False},
        }
    )
    blocks = detect_functions(graph)
    assert foreign_nodes(graph, blocks) == ["c"]

    proof = prove(graph)
    assert proof.verdict == "不可实现"
    assert "混" in proof.detail or "统一成一种" in proof.detail
    assert realize(graph) is None, "混用时 realize 也必须拒绝，不能偷偷丢框"


# ---------------------------------------------------------------- 产物质量


def test_realized_graph_is_structurally_legal() -> None:
    """展开出来必须是一张合法流程图：能解析、有 START/END、诊断无 error。"""
    realized = realize(_graph(["注册", "登录"]))
    assert realized is not None
    kinds = {n.kind.value for n in realized.graph.nodes}
    assert {"START", "END"} <= kinds
    errors = [i for i in validate_graph(realized.graph) if i.severity == "error"]
    assert errors == [], [f"{i.code} {i.message}" for i in errors]


def test_realized_graph_round_trips() -> None:
    """展开后的图要能过往返门禁。

    这条踩过一个坑：``user`` 一开始只被声明、从没被使用，读入器反解析时按"用到的参数"
    重建入参，于是契约对不上（图里 user、pwd，读回来只有 pwd）。修法是让规则真的用上
    每一个问过的输入，而不是给门禁开白名单。
    """
    realized = realize(_graph(["注册", "登录"]))
    assert realized is not None
    result = check_roundtrip(realized.graph, "python")
    assert result.status == "pass", f"{result.status}: {result.detail}"


def test_trial_input_avoids_the_declared_default() -> None:
    """试跑值不能直接用声明里的 default：0 会让循环一次都不进，跑通了也证明不了什么。"""
    proof = prove(_graph(["计算总和"]))
    assert proof.inputs == {"n": 5}
    assert list(proof.outputs.values()) == [15]


def test_prove_never_raises_on_a_broken_graph() -> None:
    """图本身坏了也不能抛——页面要能显示"卡在哪"，不是白屏。

    用"环出不去"（E004，结构合法但走不到 END）当坏图：它在 ``parse_graph`` 这关能过，
    坏在诊断那关，正好验证 ``prove`` 会不会把诊断结果翻译成人话。
    """
    payload = load_graph(FIXTURES / "sum_to_n.flow.json").to_dict()
    for edge in payload["edges"]:
        if edge.get("label") == "False" and edge["from"] == "loop":
            edge["to"] = "body"
    broken = parse_graph(payload)

    proof = prove(broken)
    assert proof.ok is False
    assert proof.verdict == "不可实现"
    assert "E004" in proof.detail or "出口" in proof.detail, proof.detail


# ---------------------------------------------------------------- 门面与命令


def test_facade_exposes_realize_and_prove() -> None:
    """界面只走门面：这两个方法必须在 AppService 上，且签名与页面一致。"""
    from services import AppService

    graph = _graph(["注册", "登录"])
    realized = AppService().realize(graph)
    assert realized is not None and realized.graph.nodes
    proof = AppService().prove(graph)
    assert proof.verdict == "可实现"


def test_facade_passes_cases_through_as_keyword_only() -> None:
    """`cases` 是 keyword-only：页面写 `prove(graph, None, "", cases=rows)` 这种。

    锁住它是因为摆错位置最难发现：`cases` 一旦掉成位置参数，第三个参数就会被
    当成 expect 传进来，界面上表现的却是"期望值莫名其妙变成了一个列表"。
    """
    from services import AppService

    proof = AppService().prove(
        _graph(["注册"]),
        None,
        "",
        cases=[Case({"user": "alice", "pwd": "abcdefgh"}, "注册成功")],
    )
    assert proof.verdict == "已验证"
    assert len(proof.cases) == 1


def test_cli_prove_prints_the_verdict_and_writes_the_realized_graph(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    import main as cli

    src = tmp_path / "idea.flow.json"
    src.write_text(_graph(["注册", "登录"]).to_json(), encoding="utf-8")
    out = tmp_path / "realized.flow.json"

    code = cli.main(["prove", str(src), "--out", str(out)])

    assert code == 0
    printed = capsys.readouterr().out
    assert "可实现" in printed and "注册成功" in printed
    assert out.exists(), "展开后的图要能带走，否则只能看不能改"
    assert len(json.loads(out.read_text(encoding="utf-8"))["nodes"]) > 4


def test_cli_returns_1_when_the_idea_cannot_be_realized(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """占位属于"没实现"，返回码必须非零——CI 里不能把空壳当成功。"""
    import main as cli

    src = tmp_path / "idea.flow.json"
    src.write_text(_graph(["注册", "下单"]).to_json(), encoding="utf-8")

    assert cli.main(["prove", str(src)]) == 1
    assert "部分可实现" in capsys.readouterr().out


def test_function_block_is_a_plain_dataclass() -> None:
    """识别结果要能直接给界面用（不需要再包一层）。"""
    block = FunctionBlock(node_id="n3", name="登录", raw="step3 = '登录'")
    assert block.node_id == "n3" and block.name == "登录" and block.origin_label == "功能块"


# ---------------------------------------------------------------- 一句话描述


def test_spec_sentence_is_translated_to_a_condition() -> None:
    """「密码至少 8 位」这类**固定句式**是白名单，翻译成可执行条件。"""
    from engines.blueprint import parse_spec

    assert parse_spec("密码至少 8 位") == ("len(pwd) >= 8", "")
    assert parse_spec("用户名不能为空，密码至少 6 位") == ("len(user) >= 1 and len(pwd) >= 6", "")


def test_spec_accepts_a_raw_expression() -> None:
    """允许直接写表达式：不想记句式的人有出路，但必须过引擎的表达式白名单。"""
    from engines.blueprint import parse_spec

    condition, problem = parse_spec("len(pwd) >= 8")
    assert problem == ""
    assert condition == "(len(pwd) >= 8)"


def test_spec_refuses_prose_instead_of_guessing() -> None:
    """散文一律报"读不懂"，**不许**当成变量名收下。

    `先校验再存库` 这种句子在表达式校验里能过（它确实是个合法的名字），
    但人读不懂它——放过去就是用它当布尔条件，运行时永远为真，静默失效。
    """
    from engines.blueprint import parse_spec

    condition, problem = parse_spec("先校验再存库")
    assert condition == ""
    assert "读不懂" in problem


def test_spec_tightens_the_default_rule() -> None:
    """描述里的条件是**追加**在默认规则上的：密码 7 位过、6 位不过、8 位要过。"""
    from engines.blueprint import parse_spec

    graph = _graph(["注册：密码至少 8 位"])
    short = prove(graph, {"user": "alice", "pwd": "abcdefg"})
    assert list(short.outputs.values()) == ["密码太短"]

    ok = prove(graph, {"user": "alice", "pwd": "abcdefgh"})
    assert list(ok.outputs.values()) == ["注册成功"]
    assert parse_spec("密码至少 8 位")[0] == "len(pwd) >= 8"


def test_spec_that_cannot_be_used_is_reported_not_ignored() -> None:
    """规则接不住描述时（占位 / 计算），结论要降级并说清"这段没被采用"。"""
    proof = prove(_graph(["计算总和：n >= 1"]))
    assert proof.verdict == "部分可实现", proof.detail
    assert "没被采用" in proof.detail or "没兑现" in proof.detail
    blocked = [f for f in proof.realized.functions if f.problem]
    assert blocked and "计算" in blocked[0].problem


# ---------------------------------------------------------------- 期望输出


def test_matching_expectation_upgrades_to_verified() -> None:
    """给了期望输出且真跑出来了，结论从「可实现」升到「已验证」。"""
    proof = prove(_graph(["注册", "登录"]), {"user": "alice", "pwd": "abcdefg"}, "登录成功")
    assert proof.verdict == "已验证", proof.detail
    assert proof.ok and proof.expected == "登录成功"


def test_mismatched_expectation_shows_both_sides() -> None:
    """不符时要把"你期望什么"和"实际跑出什么"都摆出来，而不是一句"失败"。"""
    proof = prove(_graph(["注册", "登录"]), {"user": "alice", "pwd": "abc"}, "登录成功")
    assert proof.verdict == "与预期不符"
    assert proof.ok is False
    assert "登录成功" in proof.detail and "密码太短" in proof.detail


def test_expectation_passes_on_any_output_not_just_the_last() -> None:
    """命中**任意一条**输出即可：用户常常只想验第一个功能，不该逼他写全部输出。"""
    proof = prove(_graph(["注册", "登录"]), {"user": "alice", "pwd": "abcdefg"}, "注册成功")
    assert proof.verdict == "已验证"
    assert "命中的是" in proof.detail


def test_verified_still_admits_there_are_placeholders() -> None:
    """期望命中了也不能假装全部实现：占位那部分要如实写进 detail。"""
    proof = prove(_graph(["注册", "下单"]), {"user": "a", "pwd": "abcdefg"}, "注册成功")
    assert proof.verdict == "已验证"
    assert "占位" in proof.detail


def test_cli_expect_changes_the_exit_code(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    import main as cli

    src = tmp_path / "idea.flow.json"
    src.write_text(_graph(["注册", "登录"]).to_json(), encoding="utf-8")

    assert cli.main(["prove", str(src), "-i", "pwd=abcdefg", "--expect", "登录成功"]) == 0
    assert "已验证" in capsys.readouterr().out

    assert cli.main(["prove", str(src), "-i", "pwd=abc", "--expect", "登录成功"]) == 1
    assert "与预期不符" in capsys.readouterr().out


# ---------------------------------------------------------------- 多条用例
#
# 一条用例只证明一条路径。注册的两个分支（密码够长 / 太短）是**相反**的结论，
# 只验一条等于只验了一半 —— 而且恰好是最容易通过的那一半。


def test_two_cases_on_opposite_branches_both_pass() -> None:
    """同一个功能的两条相反路径各写一条用例，都过才算「已验证」。"""
    proof = prove(
        _graph(["注册"]),
        cases=[
            Case({"user": "alice", "pwd": "abcdefgh"}, "注册成功"),
            Case({"user": "alice", "pwd": "abc"}, "密码太短"),
        ],
    )
    assert proof.verdict == "已验证", proof.detail
    assert proof.ok is True
    assert [item.status for item in proof.cases] == ["通过", "通过"]
    assert proof.case_summary == "2 条用例全部通过"


def test_one_failing_case_downgrades_to_partial_verification() -> None:
    """一条过一条不过：结论必须是「部分验证通过」，并且点名是哪条不过。"""
    proof = prove(
        _graph(["注册"]),
        cases=[
            Case({"user": "alice", "pwd": "abcdefgh"}, "注册成功"),
            Case({"user": "alice", "pwd": "abc"}, "注册成功"),  # 期望写错了
        ],
    )
    assert proof.verdict == "部分验证通过", proof.detail
    assert proof.ok is False
    assert proof.cases[0].passed and not proof.cases[1].passed
    assert "1 条通过" in proof.detail and "1 条不符" in proof.detail
    assert "密码太短" in proof.cases[1].actual


def test_missing_expectation_is_ran_not_passed() -> None:
    """只给输入不给期望：状态是「跑通」，**不能**混成通过。

    这是这一整套里最容易骗自己的地方：四组输入都跑得下去，看起来像 4/4。
    """
    proof = prove(_graph(["注册"]), cases=[Case({"user": "alice", "pwd": "abcdefgh"})])
    assert proof.cases[0].status == "跑通"
    assert proof.cases[0].passed is False
    assert proof.cases[0].ran is True
    # 一条都没验结果 → 结论退回三段，而不是「已验证」
    assert proof.verdict == "可实现", proof.detail


def test_every_case_is_run_with_its_own_inputs() -> None:
    """逐条跑的是自己的输入，不是第一条的输入复用 N 次。"""
    proof = prove(
        _graph(["注册"]),
        cases=[
            Case({"user": "alice", "pwd": "abcdefgh"}, "注册成功"),
            Case({"user": "bob", "pwd": "123"}, "密码太短"),
        ],
    )
    assert proof.cases[0].inputs["pwd"] == "abcdefgh"
    assert proof.cases[1].inputs["pwd"] == "123"
    assert proof.cases[0].outputs != proof.cases[1].outputs


def test_a_case_that_crashes_is_reported_per_case() -> None:
    """有用例把程序跑挂时，那一条自己背锅，不连累别的用例的结论。

    拿一张"除以 n"的普通流程图来造真实崩溃（n=0）——这条分支任何补全都不该把它藏起来。
    """
    dividing = parse_graph(
        {
            "schema_version": "1.0",
            "domain": "flowchart",
            "name": "除法",
            "nodes": [
                {"id": "start", "kind": "START"},
                {"id": "ask", "kind": "INPUT", "params": {"var": "n"}},
                {"id": "calc", "kind": "PROCESS", "params": {"assign": "half = 100 / n"}},
                {"id": "show", "kind": "OUTPUT", "params": {"expr": "half"}},
                {"id": "end", "kind": "END"},
            ],
            "edges": [
                {"from": "start", "to": "ask"},
                {"from": "ask", "to": "calc"},
                {"from": "calc", "to": "show"},
                {"from": "show", "to": "end"},
            ],
            "variables": {"n": {"type": "int", "default": 2}, "half": {"type": "float"}},
            "provenance": {"source": "manual"},
        }
    )

    only_bad = prove(dividing, cases=[Case({"n": 0}, "50")])
    assert only_bad.cases[0].status == "跑不通", only_bad.cases[0].detail
    assert only_bad.verdict == "不可实现"
    assert only_bad.runnable is False

    mixed = prove(dividing, cases=[Case({"n": 0}, "50"), Case({"n": 2}, "50")])
    assert [item.status for item in mixed.cases] == ["跑不通", "通过"]
    assert mixed.verdict == "部分验证通过", mixed.detail
    # 有一条挂了就不该说"跑到底了"——即使另一条跑得很顺
    assert mixed.runnable is False


def test_case_can_be_given_as_a_plain_tuple() -> None:
    """`(输入, 期望)` 这种写法也认（CLI / 表单最顺手的形式），且同样不算"验过"。"""
    proof = prove(_graph(["注册"]), cases=[({"user": "alice", "pwd": "abcdefgh"}, "")])
    assert proof.verdict == "可实现", proof.detail
    assert proof.cases[0].status == "跑通"


def test_cases_win_over_expect_and_inputs() -> None:
    """`cases` 与 `expect` 同时给时以 cases 为准，不去猜调用方想用哪个。"""
    proof = prove(
        _graph(["注册"]),
        {"user": "alice", "pwd": "abc"},
        "注册成功",
        cases=[Case({"user": "alice", "pwd": "abcdefgh"}, "注册成功")],
    )
    assert len(proof.cases) == 1
    assert proof.verdict == "已验证"
    assert proof.cases[0].inputs["pwd"] == "abcdefgh"


def test_garbage_case_is_reported_not_silently_dropped() -> None:
    """用例写法读不懂时说清楚，而不是悄悄少跑一条（少跑一条最容易骗人）。"""
    proof = prove(_graph(["注册"]), cases=[42])  # type: ignore[list-item]
    assert proof.verdict == "没验成"
    assert "第 1 条用例读不懂" in proof.detail
    assert proof.cases == ()


def test_partial_verification_does_not_blame_the_wrong_thing() -> None:
    """"有通过、也有只跑通的"不能让人去查错误 —— 那几条根本没错，只是没给期望。

    这两种"没全过"要分开说：真不对 vs 只是没验。混在一起说，用户会去改一张没有问题的图。
    """
    proof = prove(
        _graph(["注册"]),
        cases=[
            Case({"user": "alice", "pwd": "abcdefgh"}, "注册成功"),
            Case({"user": "alice", "pwd": "abc"}),  # 只给输入
        ],
    )
    assert proof.verdict == "部分验证通过"
    assert "只跑了没验" in proof.detail
    assert "期望值是否写错" not in proof.detail


def test_partial_verification_points_at_the_mismatch_when_there_is_one() -> None:
    """真有一条不符时，才说"先看期望是否写错"。"""
    proof = prove(
        _graph(["注册"]),
        cases=[
            Case({"user": "alice", "pwd": "abcdefgh"}, "注册成功"),
            Case({"user": "alice", "pwd": "abc"}, "注册成功"),
        ],
    )
    assert proof.verdict == "部分验证通过"
    assert "期望值是否写错" in proof.detail
    assert "只跑了没验" not in proof.detail


def test_cli_runs_multiple_cases_and_names_the_failed_one(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """CLI 的 `-c "输入|期望"` 可重复；退出码按整体结论走。"""
    import main as cli

    src = tmp_path / "idea.flow.json"
    src.write_text(_graph(["注册"]).to_json(), encoding="utf-8")

    both = ["-c", "user=alice,pwd=abcdefgh|注册成功", "-c", "user=alice,pwd=abc|密码太短"]
    assert cli.main(["prove", str(src), *both]) == 0
    said = capsys.readouterr().out
    assert "已验证" in said and "2 条用例全部通过" in said

    mixed = ["-c", "user=alice,pwd=abcdefgh|注册成功", "-c", "user=alice,pwd=abc|注册成功"]
    assert cli.main(["prove", str(src), *mixed]) == 1
    said = capsys.readouterr().out
    assert "部分验证通过" in said and "〔不符〕" in said


def test_cli_refuses_to_mix_case_and_expect(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """`-c` 与 `-i/--expect` 混用会互相打架，直接拦下来而不是挑一个用。"""
    import main as cli

    src = tmp_path / "idea.flow.json"
    src.write_text(_graph(["注册"]).to_json(), encoding="utf-8")

    assert cli.main(["prove", str(src), "-c", "|注册成功", "-i", "user=a"]) == 2
    assert "别混用" in capsys.readouterr().out


# ---------------------------------------------------------------- 用例文件
#
# 页面手写最多 8 行，真实业务几十组边界。文件才是这些用例的归宿：
# 能手写、能进版本库、能在命令行直接跑。


def _write_cases(path: Path, rows: list[dict]) -> Path:
    path.write_text(
        json.dumps({"version": 1, "cases": rows}, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    return path


def test_cli_runs_cases_from_a_file(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """`--cases-file` 把文件里的用例全跑一遍，结论和手写 `-c` 完全一样。"""
    import main as cli

    src = tmp_path / "idea.flow.json"
    src.write_text(_graph(["注册"]).to_json(), encoding="utf-8")
    cases = _write_cases(
        tmp_path / "my.cases.json",
        [
            {"inputs": {"user": "alice", "pwd": "abcdefgh"}, "expect": "注册成功"},
            {"inputs": {"user": "alice", "pwd": "abc"}, "expect": "密码太短"},
        ],
    )

    assert cli.main(["prove", str(src), "--cases-file", str(cases)]) == 0
    said = capsys.readouterr().out
    assert "读到 2 条用例" in said
    assert "2 条用例全部通过" in said


def test_cli_can_mix_a_cases_file_with_command_line_cases(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """文件里的排在前面，`-c` 追加在后面 —— 顺序影响阅读顺序，不影响判定。"""
    import main as cli

    src = tmp_path / "idea.flow.json"
    src.write_text(_graph(["注册"]).to_json(), encoding="utf-8")
    cases = _write_cases(
        tmp_path / "one.cases.json",
        [{"inputs": {"user": "alice", "pwd": "abcdefgh"}, "expect": "注册成功"}],
    )

    assert (
        cli.main(["prove", str(src), "--cases-file", str(cases), "-c", "user=alice,pwd=abc|密码太短"])
        == 0
    )
    said = capsys.readouterr().out
    assert "2 条用例全部通过" in said


def test_cli_reports_a_broken_cases_file_instead_of_running_nothing(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """用例文件坏了要当场报错（返回码 2），不能"读到 0 条、然后报可实现"。"""
    import main as cli

    src = tmp_path / "idea.flow.json"
    src.write_text(_graph(["注册"]).to_json(), encoding="utf-8")
    bad = tmp_path / "bad.cases.json"
    bad.write_text('[{"expect": true}]', encoding="utf-8")

    assert cli.main(["prove", str(src), "--cases-file", str(bad)]) == 2
    said = capsys.readouterr().out
    assert "用例文件读不懂" in said and "第 1 条" in said


# ---------------------------------------------------------------- 补用例骨架
#
# 覆盖提示说到"这条分支没人走过"就停了。`suggest` 是后半句：替用户试出一组
# **真能走到它**的输入 —— 但期望留空，抄一份现有输出进去那条用例就永远会绿。


def test_cli_suggest_writes_a_skeleton_with_empty_expectations(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """`suggest --save` 写出的文件里，期望必须是空的 —— 那是用户要填的东西。"""
    import main as cli
    from storage.case_store import load_cases

    src = tmp_path / "idea.flow.json"
    src.write_text(_graph(["注册"]).to_json(), encoding="utf-8")
    saved = tmp_path / "skeleton.cases.json"

    code = cli.main(
        ["suggest", str(src), "-c", "user=alice,pwd=abcdefgh", "--save", str(saved)]
    )

    assert code == 0
    said = capsys.readouterr().out
    assert "密码太短" in said, "建议里要照实写出它现在跑什么"
    cases = load_cases(saved)
    assert len(cases) == 1
    assert cases[0].expect == "" and cases[0].inputs["pwd"] != "abcdefgh"
    assert "False" in cases[0].label


def test_cli_suggest_says_nothing_when_every_branch_is_walked(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """两条分支都验过了就不要硬凑建议 —— 那会把人推回"用例越多越好"的老路。"""
    import main as cli

    src = tmp_path / "idea.flow.json"
    src.write_text(_graph(["注册"]).to_json(), encoding="utf-8")
    saved = tmp_path / "nothing.cases.json"

    code = cli.main(
        [
            "suggest",
            str(src),
            "-c",
            "user=alice,pwd=abcdefgh",
            "-c",
            "user=alice,pwd=abc",
            "--save",
            str(saved),
        ]
    )

    assert code == 0
    assert "没有要补的分支" in capsys.readouterr().out
    assert not saved.exists(), "没什么可补的时候不该留下一个空文件"


def test_cli_cases_subcommand_checks_a_file_without_a_graph(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """`cases` 只回答"这个文件本身对不对"，不需要图 —— 出错时能一秒分清是谁的问题。"""
    import main as cli

    good = _write_cases(
        tmp_path / "good.cases.json",
        [{"label": "密码够长", "inputs": {"pwd": "abcdefgh"}, "expect": "注册成功"}],
    )
    assert cli.main(["cases", str(good)]) == 0
    said = capsys.readouterr().out
    assert "1 条用例" in said and "密码够长" in said

    bad = tmp_path / "bad.cases.json"
    bad.write_text("[]", encoding="utf-8")
    assert cli.main(["cases", str(bad)]) == 2
    assert "一条用例都没有" in capsys.readouterr().out


def test_cli_saves_the_cases_it_ran(tmp_path: Path) -> None:
    """`--save-cases` 把这次跑的用例存成文件，下次 `--cases-file` 直接复用。"""
    import main as cli
    from storage.case_store import load_cases

    src = tmp_path / "idea.flow.json"
    src.write_text(_graph(["注册"]).to_json(), encoding="utf-8")
    saved = tmp_path / "saved.cases.json"

    code = cli.main(
        ["prove", str(src), "-c", "user=alice,pwd=abcdefgh|注册成功", "--save-cases", str(saved)]
    )

    assert code == 0
    assert saved.exists()
    assert load_cases(saved)[0].expect == "注册成功"


# ---------------------------------------------------------------- 分支覆盖
#
# "5 条用例全过"只证明那 5 条路。覆盖把**图的分支**和**走过的路径**对齐，
# 直接点名哪条路一条用例都没走过 —— 那才是最容易藏 bug 的地方。


def test_trial_run_reports_which_branches_were_left_unwalked() -> None:
    """没写用例时，系统那一次试跑也要算覆盖：它几乎必然只走了一半分支。"""
    proof = prove(_graph(["注册"]))
    coverage = proof.coverage
    assert coverage.total == 2, "注册只有「密码够长 / 太短」两条分支"
    assert coverage.covered == 1, "试跑只走了一条"
    assert coverage.missing[0].label == "False"
    assert coverage.branches[0].who == "试跑"
    assert "一条用例都没走过" in coverage.advice


def test_two_cases_cover_both_branches() -> None:
    """正反两条用例一走，分支就齐了 —— 这才叫"验过这个功能"。"""
    proof = prove(
        _graph(["注册"]),
        cases=[
            Case({"user": "alice", "pwd": "abcdefgh"}, "注册成功"),
            Case({"user": "alice", "pwd": "abc"}, "密码太短"),
        ],
    )
    assert proof.coverage.complete is True
    assert proof.coverage.covered == proof.coverage.total == 2
    assert [item.who for item in proof.coverage.branches] == ["第 1 条", "第 2 条"]


def test_coverage_never_changes_the_verdict() -> None:
    """覆盖率只是信息，不是结论：走漏一条分支不该把"已验证"改成别的。

    这条锁很关键 —— 一旦覆盖率能左右结论，用户就会为了"刷绿"去凑用例，
    而覆盖率的用处恰恰是告诉他"还有哪儿没验"。
    """
    narrow = prove(_graph(["注册"]), cases=[Case({"user": "alice", "pwd": "abcdefgh"}, "注册成功")])
    wide = prove(
        _graph(["注册"]),
        cases=[
            Case({"user": "alice", "pwd": "abcdefgh"}, "注册成功"),
            Case({"user": "alice", "pwd": "abc"}, "密码太短"),
        ],
    )
    assert narrow.verdict == wide.verdict == "已验证"
    assert narrow.coverage.complete is False
    assert wide.coverage.complete is True


def test_cli_prints_the_unwalked_branches(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """命令行要打印哪条分支没走过，而不是一个百分比。"""
    import main as cli

    src = tmp_path / "idea.flow.json"
    src.write_text(_graph(["注册"]).to_json(), encoding="utf-8")

    assert cli.main(["prove", str(src), "-c", "user=alice,pwd=abcdefgh|注册成功"]) == 0
    said = capsys.readouterr().out
    assert "覆盖：" in said
    assert "❌" in said and "False" in said
    assert "没人走过" in said


# ---------------------------------------------------------------- 覆盖看板：这条分支是谁走到的
#
# `4/4 走到` 有两种来历：4 条用例都是你自己想的，或者其中 2 条是系统按没走到的分支
# 补出来的。后者不是坏事，但是两回事 —— 混在一个数字里，用户会以为"我自己想全了"。


def test_prove_counts_the_branches_covered_by_suggested_cases() -> None:
    """补出来的用例走到的分支，要在看板上算"靠补的"，不能混进"自己写的"。"""
    proof = prove(
        _graph(["注册"]),
        cases=[
            Case({"user": "alice", "pwd": "abcdefgh"}, "注册成功"),
            Case({"user": "alice", "pwd": "a"}, "", "覆盖 False 分支", origin=ORIGIN_WITNESS),
        ],
    )
    board = proof.coverage.dashboard
    assert board == {"mine": 1, "borrowed": 1, "trial_only": 0, "missing": 0}
    assert "其中 1 条只靠补出来的用例走到" in proof.coverage.summary


def test_origin_accepts_plain_dicts_too() -> None:
    """``prove`` 收的是字典时也要认 origin（界面和 CLI 就是这么传的）。"""
    proof = prove(
        _graph(["注册"]),
        cases=[
            {"inputs": {"user": "alice", "pwd": "abcdefgh"}, "expect": "注册成功"},
            {"inputs": {"pwd": "a"}, "expect": "", "origin": "witness"},
        ],
    )
    assert len(proof.coverage.borrowed) == 1


def test_unknown_origin_is_reported_instead_of_being_silently_accepted() -> None:
    """写了 ``robot`` 就当没写最坏：调用方以为标上了，看板却在说谎。

    ``prove`` 按契约"永不抛"，所以这里是一条"没验成"的结论 + 原话 —— 用户能看见
    "origin 写错了"，而不是拿到一份把机器补的算成自己写的看板。
    """
    proof = prove(_graph(["注册"]), cases=[{"inputs": {"pwd": "a"}, "origin": "robot"}])
    assert proof.verdict == "没验成"
    assert "origin" in proof.detail and "robot" in proof.detail


def test_origin_does_not_change_any_verdict() -> None:
    """谁挑的输入不影响判定 —— 它只影响看板怎么分账。"""
    mine = prove(_graph(["注册"]), cases=[Case({"user": "a", "pwd": "abc"}, "密码太短")])
    built = prove(
        _graph(["注册"]),
        cases=[Case({"user": "a", "pwd": "abc"}, "密码太短", origin=ORIGIN_WITNESS)],
    )
    assert mine.verdict == built.verdict == "已验证"
    assert mine.cases[0].status == built.cases[0].status == "通过"


def test_cli_says_how_many_branches_were_merely_borrowed(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """命令行也要把那句话打出来：`4/4 走到` 有多少是补的，不能只有界面知道。"""
    import main as cli

    src = tmp_path / "idea.flow.json"
    src.write_text(_graph(["注册"]).to_json(), encoding="utf-8")
    cases = _write_cases(
        tmp_path / "mixed.cases.json",
        [
            {"inputs": {"user": "alice", "pwd": "abcdefgh"}, "expect": "注册成功"},
            {"inputs": {"pwd": "a"}, "expect": "", "origin": "witness"},
        ],
    )

    # 1 条通过 + 1 条只跑通 = 部分验证通过，所以返回码是 1（这里只看打印的内容）
    assert cli.main(["prove", str(src), "--cases-file", str(cases)]) == 1
    said = capsys.readouterr().out
    assert "来源：自己写的 1 条 / 靠补的 1 条" in said
    assert "（第 2 条 · 补的）" in said
