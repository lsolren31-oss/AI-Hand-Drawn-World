"""命令行入口（main.py）测试 —— A10 回归测试的一部分。

七个子命令都要有一条"能跑通"的断言。理由是这些路径没有任何其它测试能覆盖：
它们只在人敲命令时才执行，一旦 `services` 换了签名、`config` 改了字段名，
CI 依然全绿，而演示现场第一条命令就炸。

约定：
- 用 ``capsys`` 断言输出，不读外网、不启界面（`ui` 只测"未就绪"这条降级路径）；
- `run` / `validate` 用仓库自带 fixture，必要时拿 ``tmp_path`` 造坏图；
- 返回码是契约的一部分：0 成功 / 1 业务失败 / 2 图读不进来。
- `demo` 的细项（案例清单契约、四关、失败信息）在 ``test_demo_cases.py`` 里，
  这里只保证子命令挂上了、能跑。
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

import main as cli

FIXTURES = Path(__file__).resolve().parent / "fixtures" / "ir"


# ==================== check / version ====================


def test_check_reports_all_pass(capsys: pytest.CaptureFixture[str]) -> None:
    code = cli.main(["check"])

    out = capsys.readouterr().out
    assert code == 0
    assert "全部通过" in out
    assert "[OK]   services" in out
    assert "[OK]   engines.logic_validator" in out


def test_version_prints_python_and_deps(capsys: pytest.CaptureFixture[str]) -> None:
    assert cli.main(["version"]) == 0
    out = capsys.readouterr().out
    assert "python" in out
    assert "pydantic" in out


def test_no_subcommand_defaults_to_check(capsys: pytest.CaptureFixture[str]) -> None:
    """`python main.py` 不带参数时必须等于 `check`，不能报错退出。"""
    assert cli.main([]) == 0
    assert "环境自检" in capsys.readouterr().out


# ==================== kinds ====================


def test_kinds_lists_all_kinds(capsys: pytest.CaptureFixture[str]) -> None:
    assert cli.main(["kinds"]) == 0
    out = capsys.readouterr().out
    assert "节点类型共 15 种" in out
    assert "CONDITION" in out
    assert "未注册 handler： 无" in out


def test_kinds_filters_by_domain(capsys: pytest.CaptureFixture[str]) -> None:
    """工作流是 DAG，FOR/WHILE 不该出现在筛选结果里（15 - 2 = 13）。"""
    assert cli.main(["kinds", "--domain", "workflow"]) == 0
    out = capsys.readouterr().out
    assert "节点类型共 13 种" in out
    assert "WHILE" not in out


# ==================== run ====================


def test_run_prints_event_stream(capsys: pytest.CaptureFixture[str]) -> None:
    code = cli.main(["run", str(FIXTURES / "sum_to_n.flow.json"), "-i", "n=4"])

    out = capsys.readouterr().out
    assert code == 0
    assert "结果 成功" in out
    assert "步数 19" in out
    assert "total = 10" in out  # 1+2+3+4


def test_run_json_output_is_machine_readable(capsys: pytest.CaptureFixture[str]) -> None:
    code = cli.main(["run", str(FIXTURES / "odd_even.flow.json"), "-i", "n=7", "--json"])

    assert code == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["success"] is True
    assert [e["step"] for e in payload["events"]] == list(range(1, len(payload["events"]) + 1))
    assert payload["outputs"] == {"out_odd": "奇数"}


def test_run_reports_structural_error_with_code_2(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """结构不合规的存档会在 load_graph 就炸，必须给 2 而不是抛栈。"""
    bad = tmp_path / "no_start.flow.json"
    bad.write_text(
        json.dumps(
            {
                "domain": "flowchart",
                "name": "缺 START",
                "nodes": [{"id": "e", "kind": "END"}],
                "edges": [],
                "provenance": {"source": "manual"},
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )

    code = cli.main(["run", str(bad)])

    assert code == 2
    assert "无法读取" in capsys.readouterr().out


def test_run_reports_missing_file_with_code_2(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert cli.main(["run", str(tmp_path / "nope.flow.json")]) == 2
    assert "无法读取" in capsys.readouterr().out


def test_run_runtime_failure_returns_1(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """缺输入属于用户数据问题：返回 1 并回显事件流，而不是 2（图本身没错）。"""
    graph = {
        "domain": "flowchart",
        "name": "缺输入",
        "nodes": [
            {"id": "s", "kind": "START"},
            {"id": "in_n", "kind": "INPUT", "params": {"var": "n"}},
            {"id": "e", "kind": "END"},
        ],
        "edges": [
            {"from": "s", "to": "in_n"},
            {"from": "in_n", "to": "e"},
        ],
        "provenance": {"source": "manual"},
    }
    path = tmp_path / "missing_input.flow.json"
    path.write_text(json.dumps(graph, ensure_ascii=False), encoding="utf-8")

    code = cli.main(["run", str(path)])

    out = capsys.readouterr().out
    assert code == 1
    assert "结果 失败" in out
    assert "缺少输入" in out


# ==================== validate ====================


def test_validate_clean_graph_returns_0(capsys: pytest.CaptureFixture[str]) -> None:
    code = cli.main(["validate", str(FIXTURES / "diamond_parallel.flow.json")])

    out = capsys.readouterr().out
    assert code == 0
    assert "未发现逻辑问题" in out


def test_validate_broken_graph_returns_1(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """结构合法但逻辑跑不通：循环两个出口都绕回自己，到不了 END。

    注意只能用"能通过结构校验"的图——分支少一条边属于 S009，
    在 `load_graph` 阶段就会被拦下（返回 2），那是结构问题不是逻辑问题。
    """
    graph = {
        "domain": "flowchart",
        "name": "死循环",
        "nodes": [
            {"id": "s", "kind": "START"},
            {"id": "c", "kind": "CONDITION", "params": {"expr": "n > 1"}},
            {"id": "w", "kind": "WHILE", "params": {"expr": "i < 3"}},
            {"id": "p1", "kind": "PROCESS", "params": {"assign": "x = 1"}},
            {"id": "p2", "kind": "PROCESS", "params": {"assign": "y = 2"}},
            {"id": "e", "kind": "END"},
        ],
        "edges": [
            {"from": "s", "to": "c"},
            {"from": "c", "to": "e", "label": "True", "type": "conditional"},
            {"from": "c", "to": "w", "label": "False", "type": "conditional"},
            {"from": "w", "to": "p1", "label": "True", "type": "conditional"},
            {"from": "w", "to": "p2", "label": "False", "type": "conditional"},
            {"from": "p1", "to": "w"},
            {"from": "p2", "to": "w"},
        ],
        "variables": {"n": {"type": "int", "default": 3}, "i": {"type": "int", "default": 0}},
        "provenance": {"source": "manual"},
    }
    path = tmp_path / "dead_loop.flow.json"
    path.write_text(json.dumps(graph, ensure_ascii=False), encoding="utf-8")

    code = cli.main(["validate", str(path)])

    out = capsys.readouterr().out
    assert code == 1
    assert "死循环" in out
    assert "建议：" in out  # 每条问题都要带修复建议
    assert "结论：1 个错误" in out


def test_validate_json_mode(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    graph = {
        "domain": "workflow",
        "name": "环",
        "nodes": [
            {"id": "s", "kind": "START"},
            {"id": "a", "kind": "WAIT", "params": {"ms": 1}},
            {"id": "e", "kind": "END"},
        ],
        "edges": [
            {"from": "s", "to": "a"},
            {"from": "a", "to": "s"},
            {"from": "a", "to": "e"},
        ],
        "provenance": {"source": "manual"},
    }
    path = tmp_path / "cycle.flow.json"
    path.write_text(json.dumps(graph, ensure_ascii=False), encoding="utf-8")

    code = cli.main(["validate", str(path), "--json"])

    assert code == 1
    issues = json.loads(capsys.readouterr().out)
    assert {"node_id", "severity", "code", "message", "suggestion"} <= set(issues[0])
    assert "E004" in {i["code"] for i in issues}


def test_validate_unreadable_file_returns_2(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    broken = tmp_path / "broken.flow.json"
    broken.write_text("{ not json", encoding="utf-8")

    assert cli.main(["validate", str(broken)]) == 2
    assert "无法读取" in capsys.readouterr().out


# ==================== ui ====================


def test_ui_reports_pending_when_app_missing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """interface/app.py 还没交付时要给出"该等谁"，而不是启动失败。"""
    monkeypatch.setattr(cli, "BASE_DIR", tmp_path)

    assert cli.main(["ui"]) == 2
    out = capsys.readouterr().out
    assert "界面尚未就绪" in out
    assert "成员 C" in out


# ==================== 内部工具 ====================


@pytest.mark.parametrize(
    ("pairs", "expected"),
    [
        (["n=7"], {"n": 7}),
        (["rate=3.5", "flag=true", "name=小明"], {"rate": 3.5, "flag": True, "name": "小明"}),
        (['items=[1,2]'], {"items": [1, 2]}),
        (["raw=0010"], {"raw": "0010"}),  # 前导零不是合法 JSON，按字符串处理
        (["code=null"], {"code": None}),
        ([], {}),
    ],
)
def test_parse_inputs_types(pairs: list[str], expected: dict) -> None:
    assert cli._parse_inputs(pairs) == expected


def test_parse_inputs_keeps_unparsable_as_text() -> None:
    """`n=abc` 不是 JSON，按字符串处理——中文输入不加引号也能传。"""
    assert cli._parse_inputs(["n=abc"]) == {"n": "abc"}


@pytest.mark.parametrize("pairs", [["n"], ["=7"], [" = 7"]])
def test_parse_inputs_rejects_malformed(pairs: list[str]) -> None:
    with pytest.raises(SystemExit):
        cli._parse_inputs(pairs)


def test_display_helpers_count_cjk_as_two_columns() -> None:
    assert cli._display_width("ab") == 2
    assert cli._display_width("中文") == 4
    assert cli._pad("中", 5) == "中   "
    assert cli._pad("abcdef", 3) == "abcdef"  # 超宽不截断
