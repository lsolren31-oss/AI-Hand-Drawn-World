"""命令行入口（main.py）测试 —— A10 回归测试的一部分。

每个子命令都要有一条"能跑通"的断言。理由是这些路径没有任何其它测试能覆盖：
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


# ==================== roadmap ====================

from diagram import LOOKS  # noqa: E402  （放在这一节下面，读起来才知道是给谁用的）

EXAMPLE_ROADMAP = Path(__file__).resolve().parent.parent / "data" / "examples" / "sketch2world.roadmap.json"


def test_roadmap_writes_svg_next_to_spec(
    capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    """默认输出路径 = 同名的 .svg；顺带把"印出来多大"报给用户。"""
    spec = tmp_path / "route.roadmap.json"
    spec.write_text(EXAMPLE_ROADMAP.read_text(encoding="utf-8"), encoding="utf-8")

    assert cli.main(["roadmap", str(spec)]) == 0

    out = capsys.readouterr().out
    svg = tmp_path / "route.svg"
    assert svg.exists()
    assert svg.read_text(encoding="utf-8").startswith("<?xml")
    assert "已生成" in out
    assert "正文约" in out


def test_roadmap_reports_bad_spec_and_returns_2(
    capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    """spec 不合法返回 2（与"图读不进来"同一档），并把位置打出来。"""
    bad = tmp_path / "bad.roadmap.json"
    bad.write_text('{"title": "标题"}', encoding="utf-8")

    assert cli.main(["roadmap", str(bad)]) == 2
    assert "缺少必填字段：columns" in capsys.readouterr().out


def test_roadmap_cm_override_changes_declared_size(tmp_path: Path) -> None:
    out = tmp_path / "fig.svg"
    assert cli.main(["roadmap", str(EXAMPLE_ROADMAP), "-o", str(out), "--cm", "24"]) == 0
    head = out.read_text(encoding="utf-8")[:400]
    assert 'width="24cm"' in head


def test_roadmap_json_mode_is_parseable(
    capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    out = tmp_path / "fig.svg"
    assert cli.main(["roadmap", str(EXAMPLE_ROADMAP), "-o", str(out), "--json"]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["columns"] == 3
    assert payload["rows"] == 4
    assert payload["body_pt"] > 0


def test_roadmap_warns_when_text_would_be_too_small(
    capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    assert cli.main(["roadmap", str(EXAMPLE_ROADMAP), "-o", str(tmp_path / "a.svg"), "--cm", "8.4"]) == 0
    assert "不足 6pt" in capsys.readouterr().out


@pytest.mark.parametrize(
    ("name", "expected"),
    [("a.roadmap.json", "a.svg"), ("b.json", "b.svg"), ("c.roadmap", "c.svg")],
)
def test_default_svg_path_strips_the_roadmap_marker(
    tmp_path: Path, name: str, expected: str
) -> None:
    """默认输出名：``x.roadmap.json`` → ``x.svg``，不留两层后缀。"""
    assert cli._default_svg_path(tmp_path / name) == tmp_path / expected


def test_roadmap_json_mode_reports_the_chosen_style(
    capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    """出图要能报出用了哪套外观——论文里换一次外观，前后两张得能对上号。"""
    out = tmp_path / "fig.svg"
    assert cli.main(["roadmap", str(EXAMPLE_ROADMAP), "-o", str(out), "--json"]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["style"] in {look.name for look in LOOKS}
    assert payload["layout"] in {"matrix", "swimlane", "band"}


def test_roadmap_style_flag_pins_one_look(
    capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    out = tmp_path / "fig.svg"
    assert cli.main(["roadmap", str(EXAMPLE_ROADMAP), "-o", str(out), "--style", "forest"]) == 0
    assert "forest-" in capsys.readouterr().out
    assert 'aria-label' in out.read_text(encoding="utf-8")


def test_roadmap_rejects_an_unknown_style(
    capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    out = tmp_path / "fig.svg"
    assert cli.main(["roadmap", str(EXAMPLE_ROADMAP), "-o", str(out), "--style", "warm"]) == 2
    assert "可选主题" in capsys.readouterr().out
    assert not out.exists(), "风格不合法就不该留下半张图"


def test_roadmap_list_styles_needs_no_spec_file(capsys: pytest.CaptureFixture[str]) -> None:
    """``--list-styles`` 是用来"挑一套"的，不该逼用户先有 spec。"""
    assert cli.main(["roadmap", "--list-styles"]) == 0
    out = capsys.readouterr().out
    assert all(look.name in out for look in LOOKS)
    assert "矩阵式" in out and "泳道式" in out and "阶段带式" in out


def test_roadmap_without_a_file_says_how_to_list_styles(
    capsys: pytest.CaptureFixture[str],
) -> None:
    assert cli.main(["roadmap"]) == 2
    assert "--list-styles" in capsys.readouterr().out


def test_roadmap_list_icons_needs_no_spec_file(capsys: pytest.CaptureFixture[str]) -> None:
    """图标名是手写的，没有清单就只能猜；而猜错不报错，只变成一个圆点。"""
    from diagram.glyphs import glyph_names

    assert cli.main(["roadmap", "--list-icons"]) == 0
    out = capsys.readouterr().out
    for name in glyph_names():
        assert name in out
    assert "person" in out, "老的 8 个线框图标也得列出来（它们还能用）"


# ---------------------------------------------------------------- roadmap --from-text


def test_roadmap_from_text_writes_svg_and_spec(tmp_path, monkeypatch, capsys) -> None:
    """「一段话 → 一张图」必须两个产物都落：SVG 看效果，spec 留着改。

    只出 SVG 不出 spec 的话，"换个措辞重出"就得从头再写一遍 —— 那正是
    这个子命令要消灭的事。
    """
    monkeypatch.setenv("LLM_API_KEY", "")  # 走骨架：这条用例不许碰网络
    note = tmp_path / "note.txt"
    note.write_text(
        "示波器标定\n第一步、预热：开机 30 min\n第二步、自检：跑内建自检\n",
        encoding="utf-8",
    )
    out = tmp_path / "fig.svg"

    code = cli.main(["roadmap", "--from-text", str(note), "--out", str(out)])
    text = capsys.readouterr().out

    assert code == 0, text
    assert "已排一版" in text
    assert "骨架" in text, "没配 key 就必须说是骨架，不能装作模型排的"
    spec = out.with_suffix("").with_suffix(".roadmap.json")
    assert spec.exists(), "生成的稿子必须同时落一份 spec"
    assert "示波器标定" in spec.read_text(encoding="utf-8")
    assert out.read_text(encoding="utf-8").lstrip().startswith(("<?xml", "<svg"))
    assert "预热" in out.read_text(encoding="utf-8")


def test_roadmap_from_text_bad_file_reports_and_returns_2(tmp_path, capsys) -> None:
    code = cli.main(["roadmap", "--from-text", str(tmp_path / "nope.txt")])
    assert code == 2
    assert "读不了" in capsys.readouterr().out
