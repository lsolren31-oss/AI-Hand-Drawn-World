"""往返一致性门禁的回归锁（G → 代码 → G'）。

这份测试要回答两个问题，缺一不可：

1. **真的有东西被验过吗**——全部 flowchart 样例 × 五门语言，每一格要么通过，
   要么在一个写明原因的跳过白名单里。白名单是**显式**的：多一格、少一格都红。
2. **门禁真的会红吗**——一个从不失败的检查等于没有检查。下面用「篡改生成物」
   的手法模拟三类真实故障（边界少一位 / 分支方向写反 / 语句丢失 / 入参丢失），
   每一类都必须被抓到，且报错要指到第几行。

第一个问题防"门禁空转"，第二个问题防"门禁形同虚设"。项目历史上"实心图形"
一例悄悄从通过跌到失败（见 README 畸变矩阵那段），说明只靠人记得复跑靠不住。
"""

from __future__ import annotations

from pathlib import Path

import pytest

import engines.roundtrip as roundtrip
from engines.code_generator import CodeGenError
from engines.roundtrip import LANGUAGES, algorithm_source, check_roundtrip, skeleton
from inputs.code_reader import to_graph
from ir import load_graph, parse_graph

FIXTURE_DIR = Path(__file__).resolve().parent / "fixtures" / "ir"


def _stems() -> list[str]:
    return sorted(p.name.removesuffix(".flow.json") for p in FIXTURE_DIR.glob("*.flow.json"))


FLOWCHART_STEMS = [s for s in _stems() if load_graph(FIXTURE_DIR / f"{s}.flow.json").domain.value == "flowchart"]

#: 允许跳过的格子：``(样例, 语言) -> 原因分类``。
#:
#: 两类原因都不是"往返坏了"，而是两条链路各自的已知能力边界，且都已进《已知边界》：
#: - ``generate``：目标语言发不出这段代码（C/Java/JS 没有动态容器，#35）；
#: - ``parse``：反解析通道的子集读不了生成物（C 的 ``?:`` 打印布尔，#29/#31 同源）。
#:
#: 新增一格必须同时给出原因；否则下面第一条测试会红——**禁止静默跳过**。
KNOWN_SKIPS: dict[tuple[str, str], str] = {
    ("heap_insert", "c"): "generate",
    ("heap_insert", "cpp"): "generate",
    ("heap_insert", "java"): "generate",
    ("heap_insert", "javascript"): "generate",
    ("stack_bracket", "c"): "generate",
    ("stack_bracket", "cpp"): "generate",
    ("stack_bracket", "java"): "generate",
    ("stack_bracket", "javascript"): "generate",
    ("linked_max", "c"): "generate",
    ("linked_max", "cpp"): "generate",
    ("linked_max", "java"): "generate",
    ("linked_max", "javascript"): "generate",
    # C 打印 bool 要写成 is_prime ? "true" : "false"，三目不在读入子集里。
    ("prime", "c"): "parse",
    ("prime", "cpp"): "parse",
}


def _load(stem: str):
    return load_graph(FIXTURE_DIR / f"{stem}.flow.json")


# ---------------------------------------------------------------- 1. 矩阵：验过什么


@pytest.mark.parametrize("language", LANGUAGES)
@pytest.mark.parametrize("stem", FLOWCHART_STEMS)
def test_every_fixture_round_trips_or_skips_explicitly(stem: str, language: str) -> None:
    """每一格都必须有结论：通过，或按白名单里的原因跳过。"""
    result = check_roundtrip(_load(stem), language)
    expected_kind = KNOWN_SKIPS.get((stem, language))

    if expected_kind is None:
        assert result.status != "skipped", (
            f"{stem}/{language} 被跳过了，但不在 KNOWN_SKIPS 里：{result.skip_reason}\n"
            "新出现的跳过要么是真回归，要么是新的能力边界——两种都得写清楚才能放过。"
        )
        assert result.status == "pass", result.summary() + "\n" + "\n".join(
            f"  · {d.describe()}" for d in result.diffs
        )
        assert result.lines > 0, "骨架为空说明什么都没比"
        return

    assert result.status == "skipped", (
        f"{stem}/{language} 在白名单里该跳过，现在却是 {result.status}。"
        f"如果能力边界已经修好，把这条白名单删掉。"
    )
    assert result.skip_kind == expected_kind, (
        f"{stem}/{language} 跳过原因变了：记录的是 {expected_kind}，实际 {result.skip_kind}"
        f"（{result.skip_reason}）"
    )
    assert result.skip_reason.strip(), "跳过必须带原因，否则没人知道漏了什么"


def test_gate_is_not_vacuous() -> None:
    """大多数格子必须真的比过——只剩一两个"通过"的门禁没有意义。"""
    verified = 0
    total = 0
    for stem in FLOWCHART_STEMS:
        for language in LANGUAGES:
            total += 1
            if check_roundtrip(_load(stem), language).verified:
                verified += 1
    assert total == len(FLOWCHART_STEMS) * len(LANGUAGES)
    assert verified >= 24, f"只有 {verified}/{total} 格真的比过，门禁太虚"
    assert len(KNOWN_SKIPS) == total - verified, (
        f"白名单 {len(KNOWN_SKIPS)} 条，实际跳过 {total - verified} 格——两边必须一一对应"
    )


# ---------------------------------------------------------------- 2. 牙齿：篡改必须被抓到


def _corrupt(stem: str, language: str, old: str, new: str) -> str:
    """把生成物里的 ``old`` 换成 ``new``，模拟"生成器/读入器有一处写错了"。

    直接改图没用——图改了生成物跟着改，往返仍然一致（那正是门禁要保证的性质）。
    只有让**代码与图脱钩**，才能验证门禁会红。
    """
    source = algorithm_source(_load(stem), language)
    assert old in source, f"篡改点不在生成物里，测试自己坏了：{old!r}"
    return source.replace(old, new)


def test_gate_catches_off_by_one_boundary(monkeypatch: pytest.MonkeyPatch) -> None:
    """``i <= n`` 写成 ``i < n``：图能跑、结果少一项，最典型的静默错误。"""
    bad = _corrupt("sum_to_n", "python", "while i <= n:", "while i < n:")
    monkeypatch.setattr(roundtrip, "algorithm_source", lambda *a, **k: bad)
    result = check_roundtrip(_load("sum_to_n"), "python")

    assert result.status == "fail"
    assert result.diffs[0].line == 3
    assert "WHILE i <= n" in result.diffs[0].expected
    assert "WHILE i < n" in result.diffs[0].actual


def test_gate_catches_flipped_branches(monkeypatch: pytest.MonkeyPatch) -> None:
    """True / False 两个分支的内容互换：结构没变、语义反了。"""
    source = algorithm_source(_load("odd_even"), "java")
    bad = source.replace('println("偶数")', 'println("__SWAP__")')
    bad = bad.replace('println("奇数")', 'println("偶数")')
    bad = bad.replace('println("__SWAP__")', 'println("奇数")')
    monkeypatch.setattr(roundtrip, "algorithm_source", lambda *a, **k: bad)
    result = check_roundtrip(_load("odd_even"), "java")

    assert result.status == "fail"
    assert any("'奇数'" in d.actual for d in result.diffs), "分支方向写反必须报出来"


def test_gate_catches_dropped_step(monkeypatch: pytest.MonkeyPatch) -> None:
    """少一条初始化：先由入参契约暴露（``total`` 变成"得从外面传"），再是骨架。

    顺序是刻意的：丢了一句 ``total = 0``，比"第 1 行不一样"更根本的说法是
    "这张图现在需要用户多传一个 total"。契约差异排最前，就是这个道理。
    """
    bad = _corrupt("sum_to_n", "javascript", "total = 0;", "")
    monkeypatch.setattr(roundtrip, "algorithm_source", lambda *a, **k: bad)
    result = check_roundtrip(_load("sum_to_n"), "javascript")

    assert result.status == "fail"
    assert result.diffs[0].line == 0
    assert result.diffs[0].expected == "n" and "total" in result.diffs[0].actual
    assert any("total = 0" in d.expected for d in result.diffs), "骨架位移也要报出来"


def test_gate_catches_lost_input_contract(monkeypatch: pytest.MonkeyPatch) -> None:
    """条件里的 n 被换成常量：循环还在，但入参没了——只有入参契约这一层能抓到。"""
    bad = _corrupt("sum_to_n", "c", "while ((i <= n))", "while (i <= 10)")
    monkeypatch.setattr(roundtrip, "algorithm_source", lambda *a, **k: bad)
    result = check_roundtrip(_load("sum_to_n"), "c")

    assert result.status == "fail"
    assert result.diffs[0].line == 0, "入参契约的差异排在最前，且用行号 0 标记"
    assert "入参契约" in result.diffs[0].describe()


# ---------------------------------------------------------------- 3. 骨架本身的性质


def test_skeleton_ignores_node_ids_and_layout() -> None:
    """同一结构换成全不同的 id 与坐标，骨架必须一模一样。"""
    graph = _load("prime")
    payload = graph.to_dict()
    mapping = {node["id"]: f"zz{i}" for i, node in enumerate(payload["nodes"])}
    for node in payload["nodes"]:
        node["id"] = mapping[node["id"]]
        node["position"] = {"x": 1.0, "y": 2.0}
    for edge in payload["edges"]:
        edge["from"] = mapping[edge["from"]]
        edge["to"] = mapping[edge["to"]]

    assert skeleton(parse_graph(payload)) == skeleton(graph)


def test_skeleton_normalizes_rendering_noise() -> None:
    """括号与空白不是结构差异：``(i <= n)`` 与 ``i <= n`` 是同一件事。"""
    graph = _load("sum_to_n")
    payload = graph.to_dict()
    for node in payload["nodes"]:
        if node["kind"] == "WHILE":
            node["params"]["expr"] = "((i   <=   n))"
    assert skeleton(parse_graph(payload)) == skeleton(graph)


def test_skeleton_drops_empty_block_placeholder() -> None:
    """空 ``if`` 分支的 ``pass`` 不该在骨架上留下噪音行。"""
    lines = skeleton(_load("odd_even"))
    assert not any(line.strip() == "NOP" for line in lines)
    assert lines[0].startswith("IF ")


# ---------------------------------------------------------------- 4. 边界：不该静默发生的事


def test_algorithm_source_excludes_the_wrapper() -> None:
    """算法段不含文件头与命令行解析：那是包装，不是图的一部分。

    这条锁住一个刻意的取舍——外壳（argv 解析、变量声明、``__main__``）确实
    不在图上，把它算进往返只会得到与图无关的差异。
    """
    graph = _load("sum_to_n")
    python_src = algorithm_source(graph, "python")
    c_src = algorithm_source(graph, "c")

    assert "argv" not in c_src and "atoi" not in c_src
    assert "_result" not in python_src, "反解析形态直出 print，不经过 _result 记账"
    assert "sys.argv" not in python_src
    assert "while i <= n:" in python_src
    assert "while ((i <= n))" in c_src, "C 的括号由目标语言加，骨架负责抹平"


def test_workflow_has_no_round_trip() -> None:
    """workflow 生成物是调度脚本（内嵌 IR + 执行器 import），反解析没有意义。"""
    workflow = load_graph(FIXTURE_DIR / "diamond_parallel.flow.json")
    with pytest.raises(CodeGenError, match="只适用于流程图"):
        algorithm_source(workflow, "python")


def test_unwritten_language_is_rejected_not_silently_skipped() -> None:
    """读得进来十门、写得出去五门：``go`` 没有往返通道，要报错而不是假装通过。"""
    with pytest.raises(CodeGenError, match="不支持生成"):
        check_roundtrip(_load("sum_to_n"), "go")


def test_parsed_back_graph_is_still_executable() -> None:
    """往返的产物不能只是一张"长得像"的图——它得还能跑。"""
    from engines.execution_engine import execute_graph

    graph = _load("sum_to_n")
    rebuilt = to_graph(algorithm_source(graph, "python"), language="python")
    result = execute_graph(rebuilt, {"n": 10})

    assert result.error is None, result.error
    assert 55 in result.outputs.values(), result.outputs


# ---------------------------------------------------------------- 5. 命令行入口


def test_cli_runs_all_fixtures_and_exits_zero(capsys: pytest.CaptureFixture[str]) -> None:
    """``python main.py roundtrip``：门禁能当命令敲，返回码 0。"""
    import main as cli

    assert cli.main(["roundtrip"]) == 0
    out = capsys.readouterr().out
    assert "0 不一致" in out
    assert "跳过（不是通过" in out, "跳过的必须被单独列出来，不能混在通过里"


def test_cli_lang_filter_narrows_the_matrix(capsys: pytest.CaptureFixture[str]) -> None:
    import main as cli

    assert cli.main(["roundtrip", "--lang", "python"]) == 0
    out = capsys.readouterr().out
    assert "× 1 门语言" in out
    assert "python" in out


def test_cli_rejects_unwritten_language(capsys: pytest.CaptureFixture[str]) -> None:
    """读得进来十门、写得出去五门：``go`` 要报错退出，不能"零例通过"混过去。"""
    import main as cli

    assert cli.main(["roundtrip", "--lang", "go"]) == 2
    assert "不支持的语言" in capsys.readouterr().out


def test_cli_returns_1_when_a_round_trip_fails(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """有不一致时必须非零退出——CI 靠返回码判红，靠人看输出迟早漏。"""
    import main as cli

    broken = roundtrip.RoundTripResult(
        language="python",
        status="fail",
        diffs=(roundtrip.Diff(line=1, expected="S total = 0", actual="S total = 1"),),
    )
    monkeypatch.setattr(roundtrip, "check_roundtrip", lambda *a, **k: broken)

    code = cli.main(
        ["roundtrip", str(FIXTURE_DIR / "sum_to_n.flow.json"), "--lang", "python"]
    )
    assert code == 1
    out = capsys.readouterr().out
    assert "1 不一致" in out
    assert "S total = 1" in out


# ---------------------------------------------------------------- 6. 报告文案（给人看的部分）


def test_diff_describe_covers_both_one_sided_cases() -> None:
    """少一步 / 多一步的文案要能区分开——"丢了"和"多了"是两种完全不同的 bug。"""
    from engines.roundtrip import Diff

    assert "少了" in Diff(1, "S total = 0", "").describe()
    assert "多出" in Diff(1, "", "S total = 0").describe()
    assert "图里是" in Diff(1, "S a = 1", "S a = 2").describe()
    assert "入参契约" in Diff(0, "n", "n, total").describe()


def test_result_properties_and_summary() -> None:
    """``ok`` / ``verified`` / ``summary`` 是门禁与界面的判断依据，逐个钉住。"""
    passed = roundtrip.RoundTripResult(language="python", status="pass", inputs=("n",), lines=7)
    skipped = roundtrip.RoundTripResult(
        language="c", status="skipped", skip_reason="反解析读不了生成物：第 3 行：三目运算符",
        skip_kind="parse",
    )
    failed = roundtrip.RoundTripResult(
        language="java", status="fail", diffs=(roundtrip.Diff(2, "WHILE i <= n", "WHILE i < n"),)
    )

    assert passed.ok and passed.verified and not skipped.verified
    assert skipped.ok, "跳过不算红，但也不算验过"
    assert not failed.ok and not failed.verified
    assert "骨架 7 行" in passed.summary()
    assert "跳过 —— " in skipped.summary()
    assert "WHILE i < n" in failed.summary()
    assert passed.detail.startswith("骨架 7 行")
    assert skipped.detail == "三目运算符", "跳过标签去掉前缀与行号，好聚成一行统计"


# ---------------------------------------------------------------- 7. 门面接线（页面只认 services）


def test_result_carries_the_skeleton_for_the_page() -> None:
    """页面要渲染"证明基准"，但铁律 #3 不许它 import 引擎——骨架随结果一起返回。"""
    graph = _load("sum_to_n")
    result = check_roundtrip(graph, "python")

    assert result.skeleton == skeleton(graph)
    assert result.skeleton[0] == "S total = 0"


def test_app_service_exposes_the_gate() -> None:
    """门面是界面唯一接缝：``check_roundtrip`` 要在 AppService 上，签名与 page 对齐。"""
    from services import AppService

    graph = _load("sum_to_n")
    result = AppService().check_roundtrip(graph, "javascript")

    assert result.status == "pass"
    assert result.language == "javascript"


def test_app_service_marks_workflow_as_skipped_not_failed() -> None:
    """workflow 生成物是调度脚本，没有算法段可比 —— 说"没验成"，别说"不一致"。"""
    from services import AppService

    workflow = load_graph(FIXTURE_DIR / "diamond_parallel.flow.json")
    result = AppService().check_roundtrip(workflow, "python")

    assert result.status == "skipped"
    assert "只适用于流程图" in result.skip_reason
