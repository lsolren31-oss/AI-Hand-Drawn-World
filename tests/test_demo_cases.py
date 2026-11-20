"""演示案例的自检（D11）—— 彩排前必须全绿的那一层。

演示脚本最容易坏的地方不是代码，而是**资产**：图被人改了、预期输出记错了、
新加一个案例却忘了写 expect。这组测试把 `assets/examples/cases.json` 当成契约来跑，
所以"上台前跑一遍 pytest"和"彩排"是同一件事。

为什么四关口径与 `test_service_matrix.py` 不同：那边扫的是**所有 IR 样例图**，
关心的是引擎与生成器在各式图上的语义一致；这边只保证**演示要用的那三个案例**
按**人工写下的预期输出**跑得出结果——后者更接近"评委看到的东西"。
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

import main
from tools.demo_cases import REPO_ROOT, CaseError, load_cases, run_case

CASES = load_cases()


def _ids() -> list[str]:
    return [case["id"] for case in CASES]


# ---------------------------------------------------------------- 清单本身


def test_cases_are_ordered_and_unique() -> None:
    """清单要稳定排序（演示按 order 讲），id 不能撞（--case 靠它选）。"""
    assert [case["id"] for case in CASES] == [case["id"] for case in sorted(CASES, key=lambda c: c["order"])]
    assert len({case["id"] for case in CASES}) == len(CASES)


def test_every_case_points_at_an_existing_graph() -> None:
    """图路径写错是彩排当天最容易踩的坑，而且只会在最尴尬的时候暴露。"""
    for case in CASES:
        path = REPO_ROOT / case["graph"]
        assert path.is_file(), f"{case['id']} 的图不存在：{path}"
        assert path.suffix == ".json"


def test_every_case_has_expectations_and_talking_points() -> None:
    """没有 expect 的案例等于没有验收；没有讲点的案例上台会哑场。"""
    for case in CASES:
        assert case["checks"], f"{case['id']} 没有任何 check"
        for check in case["checks"]:
            assert check.get("expect"), f"{case['id']} 有一个 check 没写 expect"
        assert case.get("demo_points"), f"{case['id']} 没有 demo_points"


def test_missing_file_is_a_case_error(tmp_path: Path) -> None:
    with pytest.raises(CaseError, match="不存在"):
        load_cases(tmp_path / "nope.json")


def test_broken_json_is_a_case_error(tmp_path: Path) -> None:
    bad = tmp_path / "cases.json"
    bad.write_text("{ 这不是 JSON", encoding="utf-8")
    with pytest.raises(CaseError, match="不是合法 JSON"):
        load_cases(bad)


def test_missing_field_is_a_case_error(tmp_path: Path) -> None:
    """缺字段要直接点名缺什么，不能"跑起来才 KeyError"。"""
    bad = tmp_path / "cases.json"
    bad.write_text(json.dumps({"cases": [{"id": "x", "title": "X"}]}), encoding="utf-8")
    with pytest.raises(CaseError, match="缺字段"):
        load_cases(bad)


# ---------------------------------------------------------------- 每个案例跑四关


@pytest.mark.parametrize("case", CASES, ids=_ids())
def test_every_case_passes_all_four_stages(case: dict) -> None:
    result = run_case(case)

    assert result.failure is None, result.failure
    assert result.graph is not None
    assert result.error_issues == []
    assert all(check.ok for check in result.checks), [
        (check.inputs, check.error) for check in result.checks if not check.ok
    ]
    assert result.code_compiles
    assert result.entry in {"solve", "run"}
    assert result.ok is True


def test_workflow_case_reports_tests_as_unsupported_not_failed() -> None:
    """workflow 没有逐用例测试：算能力边界，**不算失败**，但必须留下原因。"""
    case = next(c for c in CASES if c["id"] == "approval")
    result = run_case(case)

    assert result.report is None
    assert result.tests_unsupported and "仅支持 flowchart" in result.tests_unsupported
    assert result.ok is True, "能力边界不该让演示案例判定为失败"


def test_prime_case_demonstrates_both_branches() -> None:
    """两个 check 必须一个走 True 分支、一个走 False——否则"换输入看不同结果"讲不了。"""
    case = next(c for c in CASES if c["id"] == "prime")
    result = run_case(case)
    values = [check.actual.get("out") for check in result.checks]

    assert False in values and True in values, values
    assert len({check.steps for check in result.checks}) == 2, "两条路径步数应当不同"


# ---------------------------------------------------------------- 坏了要说清楚


def test_missing_graph_becomes_failure_not_exception() -> None:
    """图丢了要让**当前案例**失败，不是把整个演示脚本炸掉。"""
    broken = {
        "id": "ghost",
        "title": "不存在的案例",
        "graph": "tests/fixtures/ir/__nope__.flow.json",
        "checks": [{"inputs": {}, "expect": {}}],
    }
    result = run_case(broken)

    assert result.graph is None
    assert result.failure and "图文件不存在" in result.failure
    assert result.ok is False


def test_wrong_expectation_is_reported_with_both_values() -> None:
    """预期写错时要能一眼看出"实际 vs 期望"，否则彩排时只剩困惑。"""
    wrong = {
        "id": "wrong",
        "title": "预期写错",
        "graph": "tests/fixtures/ir/circle_area.flow.json",
        "checks": [{"inputs": {"r": 3}, "expect": {"out_area": 99.0}}],
    }
    result = run_case(wrong)

    assert result.ok is False
    assert result.checks[0].ok is False
    assert "输出不符" in (result.checks[0].error or "")
    assert "99" in (result.checks[0].error or "")
    assert "28.26" in (result.checks[0].error or "")


# ---------------------------------------------------------------- CLI 门禁


def test_cli_check_mode_passes(capsys: pytest.CaptureFixture[str]) -> None:
    """`python main.py demo --check` 是彩排门禁：全过返回 0，输出每个案例一行。"""
    code = main.main(["demo", "--check"])
    out = capsys.readouterr().out

    assert code == 0
    for case_id in _ids():
        assert case_id in out
    assert "失败" not in out


def test_cli_unknown_case_returns_2(capsys: pytest.CaptureFixture[str]) -> None:
    assert main.main(["demo", "--case", "nope"]) == 2
    assert "没有 id 为" in capsys.readouterr().out


def test_cli_list_mentions_every_case(capsys: pytest.CaptureFixture[str]) -> None:
    assert main.main(["demo", "--list"]) == 0
    out = capsys.readouterr().out

    for case in CASES:
        assert case["id"] in out
        assert case["title"] in out
