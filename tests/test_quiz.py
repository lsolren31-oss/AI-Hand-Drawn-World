"""自动出题与语义判分的回归锁。

三条要钉住的：

1. **题目确定性**：同一张图每次出的题完全一样（演示不能"每次刷新都不一样"）；
2. **题干不泄答案**：填空题的题干里绝不能出现原条件 —— 节点的 ``label`` 常常直接写着
   条件本身（``i <= n ?``），照抄 label 就等于把答案印在题干上；
3. **判分是语义的**：``n >= i`` 与 ``i <= n`` 等价，都算对；``i < n`` 边界差一位
   要被抓出来，且报错里要给出两边的数值，而不是一句"错了"。
"""

from __future__ import annotations

from pathlib import Path

import pytest

from engines.quiz import QuizError, build_quiz, grade
from ir import load_graph

FIXTURES = Path(__file__).resolve().parent / "fixtures" / "ir"


def _load(name: str):
    return load_graph(FIXTURES / f"{name}.flow.json")


# ---------------------------------------------------------------- 出题


def test_sum_to_n_gets_three_questions() -> None:
    """累加图：读结果 / 数次数 / 补条件 各一道。

    输入是钉死的（n=2 出结果题、n=5 出过程题）：这两档是"步数适中"挑出来的，
    换掉它们等于换掉题目难度，所以这里断言到具体值，改动必须是有意识的。
    """
    quiz = build_quiz(_load("sum_to_n"))

    assert [q.kind for q in quiz.questions] == ["output", "trace", "fill"]
    assert quiz.questions[0].inputs == {"n": 2}
    assert quiz.questions[0].answer == "3"
    assert quiz.questions[1].inputs == {"n": 5}
    assert quiz.questions[1].answer == "5"
    assert quiz.questions[2].answer == "i <= n"
    assert "执行引擎" in quiz.note


def test_questions_are_deterministic() -> None:
    """同一张图出两次，题干与答案逐字相同。"""
    first, second = build_quiz(_load("prime")), build_quiz(_load("prime"))
    assert [(q.prompt, q.answer) for q in first.questions] == [
        (q.prompt, q.answer) for q in second.questions
    ]


def test_fill_prompt_never_leaks_the_condition() -> None:
    """题干里出现原条件就等于把答案给了。节点 label 常常就是条件本身。"""
    for name in ("sum_to_n", "prime", "odd_even", "heap_insert"):
        quiz = build_quiz(_load(name))
        fill = next((q for q in quiz.questions if q.kind == "fill"), None)
        if fill is None:
            continue
        assert fill.answer not in fill.prompt, f"{name}：题干泄漏了答案 {fill.answer!r}"


def test_graph_without_loop_gets_fewer_questions() -> None:
    """没有循环就不出"数次数"那题——宁缺毋滥，不要凑数。"""
    quiz = build_quiz(_load("odd_even"))
    assert [q.kind for q in quiz.questions] == ["output", "fill"]


def test_workflow_cannot_be_quizzed() -> None:
    with pytest.raises(QuizError, match="只支持流程图"):
        build_quiz(load_graph(FIXTURES / "diamond_parallel.flow.json"))


def test_broken_inputs_do_not_produce_a_quiz() -> None:
    """图跑不出成功结果时，报能力边界而不是出一份没法判的题。"""
    payload = _load("sum_to_n").to_dict()
    for node in payload["nodes"]:
        if node["id"] == "body":
            node["params"]["assign"] = "total = total / 0"
    from ir import parse_graph

    with pytest.raises(QuizError, match="跑不出成功结果"):
        build_quiz(parse_graph(payload))


# ---------------------------------------------------------------- 判分


def test_correct_answers_pass() -> None:
    graph = _load("sum_to_n")
    quiz = build_quiz(graph)
    for question, answer in zip(quiz.questions, ["3", "5", "i <= n"], strict=True):
        verdict = grade(graph, question, answer)
        assert verdict.ok, f"{question.qid} 应该判对：{verdict.detail}"


def test_equivalent_condition_is_accepted() -> None:
    """``n >= i`` 与 ``i <= n`` 是同一个意思：判分看结果，不看写法。"""
    graph = _load("sum_to_n")
    fill = build_quiz(graph).questions[-1]
    verdict = grade(graph, fill, "n >= i")
    assert verdict.ok, verdict.detail
    assert "与图一致" in verdict.detail


def test_off_by_one_condition_is_caught_with_numbers() -> None:
    """差点对的答案最该被抓住，而且要说清"你算出多少、图给多少"。"""
    graph = _load("sum_to_n")
    fill = build_quiz(graph).questions[-1]
    verdict = grade(graph, fill, "i < n")
    assert not verdict.ok
    assert "10" in verdict.detail and "15" in verdict.detail


def test_wrong_scalar_answer_shows_both_values() -> None:
    graph = _load("sum_to_n")
    first = build_quiz(graph).questions[0]
    verdict = grade(graph, first, "999")
    assert not verdict.ok
    assert "999" in verdict.detail and first.answer in verdict.detail


def test_empty_answer_is_not_silently_wrong() -> None:
    graph = _load("sum_to_n")
    verdict = grade(graph, build_quiz(graph).questions[0], "   ")
    assert not verdict.ok
    assert "还没填" in verdict.detail


def test_illegal_expression_is_explained_not_crashed() -> None:
    """学生写了引擎不支持的语法：原话给原因，不要把栈甩到脸上。"""
    graph = _load("sum_to_n")
    fill = build_quiz(graph).questions[-1]
    verdict = grade(graph, fill, "i <= n if x else 0")
    assert not verdict.ok
    assert "表达式" in verdict.detail


def test_condition_that_explodes_at_runtime_is_explained() -> None:
    graph = _load("sum_to_n")
    fill = build_quiz(graph).questions[-1]
    verdict = grade(graph, fill, "1 / 0")
    assert not verdict.ok
    assert "跑不通" in verdict.detail


def test_truthy_answer_accepts_chinese_words() -> None:
    """布尔输出允许写「真/假」或 true/false —— 判分不该逼人记某一种写法。"""
    graph = _load("prime")
    first = build_quiz(graph).questions[0]
    assert first.answer in {"真", "假"}
    assert grade(graph, first, first.answer).ok
    other = "假" if first.answer == "真" else "真"
    assert not grade(graph, first, other).ok


# ---------------------------------------------------------------- 命令行入口


def test_cli_prints_questions_without_answers_by_default(
    capsys: pytest.CaptureFixture[str],
) -> None:
    """默认不打印答案：这份输出是发给学生做的，答案一起发过去题就废了。"""
    import main as cli

    assert cli.main(["quiz", str(FIXTURES / "sum_to_n.flow.json")]) == 0

    out = capsys.readouterr().out
    assert "3 道题" in out and "补条件" in out
    assert "答案：" not in out


def test_cli_shows_answers_on_request(capsys: pytest.CaptureFixture[str]) -> None:
    import main as cli

    assert cli.main(["quiz", str(FIXTURES / "sum_to_n.flow.json"), "--show-answers"]) == 0
    assert "答案：i <= n" in capsys.readouterr().out
