"""文字通道的结构化解析测试（C）。

这里盯的是一个真实事故：用户在「文字描述」里写

    可以画出来圆，圆的面积，面积公式是：面积 = 3.14*r*r

拿到的是「判断奇偶数」——因为旧实现是 ``any(k in raw for k in ("偶数", "判断", ...))``，
句子里凑巧出现"判断"两个字就整句劫持。所以本文件的每个用例都在问同一个问题：
**生成出来的东西，和用户说的话到底有没有关系**。
"""

from __future__ import annotations

import pytest

from interface.mock_service import MockAppService
from interface.text_plan import (
    build_plan_payload,
    extract_assignments,
    free_variables,
    plan_from_text,
)
from ir.flow_ir import Domain

#: 事故现场原话，一个字都没改
CIRCLE = "可以画出来圆，圆的面积，面积公式是：面积 = 3.14*r*r"


# ---------------------------------------------------------------- 抽取


def test_extract_assignment_from_real_sentence() -> None:
    """「面积公式是：面积 = 3.14*r*r」要抽出目标变量和表达式。"""
    assert extract_assignments(CIRCLE) == [("面积", "3.14*r*r")]


def test_extract_keeps_order_and_multiple_assignments() -> None:
    found = extract_assignments("单价 = 100，数量 = 3，总价 = 单价 * 数量")
    assert [item[0] for item in found] == ["单价", "数量", "总价"]


def test_extract_normalizes_fullwidth_symbols() -> None:
    """中文输入法下打出来的 ＝ × ÷ 必须认。"""
    assert extract_assignments("y＝（x＋1）×2") == [("y", "(x+1)*2")]


def test_extract_ignores_comparison_operators() -> None:
    """``==`` / ``>=`` 不是赋值，不能被当成变量定义。"""
    assert extract_assignments("如果 a == b 就输出") == []
    assert extract_assignments("r >= 0") == []


def test_extract_trims_trailing_prose() -> None:
    """表达式尾巴上跟着中文说明时，削到最后一个能解析的前缀。"""
    assert extract_assignments("i = i + 1 累加") == [("i", "i + 1")]
    assert extract_assignments("面积 = 3.14*r*r 平方单位") == [("面积", "3.14*r*r")]


def test_extract_returns_empty_for_prose() -> None:
    assert extract_assignments("输入整数 n，判断奇偶后输出") == []
    assert extract_assignments("") == []


def test_free_variables_are_the_inputs() -> None:
    found = extract_assignments(CIRCLE)
    assert free_variables(found) == ["r"]


def test_free_variables_skip_literals_and_whitelisted_calls() -> None:
    found = extract_assignments("m = max(3.14, round(2.0))")
    assert free_variables(found) == []


# ---------------------------------------------------------------- 拼图


def test_plan_builds_input_process_output_chain() -> None:
    graph = plan_from_text(CIRCLE)
    assert graph is not None
    kinds = [node.kind.value for node in graph.nodes]
    assert kinds == ["START", "INPUT", "PROCESS", "OUTPUT", "END"]
    assert graph.node_map["in1"].params["var"] == "r"
    assert graph.node_map["calc1"].params["assign"] == "面积 = 3.14*r*r"
    assert graph.node_map["out"].params["expr"] == "面积"
    assert graph.provenance.source == "text"


def test_plan_graph_really_executes() -> None:
    """不是"画着好看"：真跑一遍，r 的默认值是 3，3.14*3*3 = 28.26。"""
    graph = plan_from_text(CIRCLE)
    assert graph is not None
    result = MockAppService().execute(graph, {"r": 3})
    assert result.success is True
    assert result.outputs["out"] == pytest.approx(28.26)


def test_plan_without_input_starts_from_start() -> None:
    """全是字面量的时候，START 要直接连到第一个计算节点，不能悬空。"""
    graph = plan_from_text("y = 1 + 2")
    assert graph is not None
    assert graph.node_map["calc1"].params["assign"] == "y = 1 + 2"
    assert graph.out_edges("start")[0].to == "calc1"


def test_plan_returns_none_when_nothing_parsed() -> None:
    assert plan_from_text("输入整数 n，判断奇偶后输出") is None
    assert plan_from_text("") is None


def test_plan_ignores_workflow_domain() -> None:
    """工作流是任务编排，不是赋值链，硬套只会拼出一张假工作流。"""
    assert plan_from_text(CIRCLE, domain=Domain.WORKFLOW) is None
    assert build_plan_payload(CIRCLE) is not None


# ---------------------------------------------------------------- 与 mock 的接线


def test_mock_text_channel_no_longer_hijacks_by_single_keyword() -> None:
    """核心回归：这句话必须生成圆的面积，不能是判断奇偶数。"""
    graph = MockAppService().create_from_text(CIRCLE, Domain.FLOWCHART)
    kinds = {node.kind.value for node in graph.nodes}
    assert "CONDITION" not in kinds, "又被关键词劫持成判断奇偶了"
    assert graph.node_map["calc1"].params["assign"] == "面积 = 3.14*r*r"


def test_mock_text_channel_still_honours_explicit_recipes() -> None:
    """真正在说奇偶/累加时，样例剧本照旧生效（两个以上关键词才算数）。"""
    odd = MockAppService().create_from_text("输入整数 n，判断奇偶后输出", Domain.FLOWCHART)
    assert any(node.kind.value == "CONDITION" for node in odd.nodes)

    total = MockAppService().create_from_text("累加 1 到 n", Domain.FLOWCHART)
    assert any(node.kind.value == "WHILE" for node in total.nodes)


def test_mock_fallback_is_marked_for_review() -> None:
    """什么都没读出来时别装懂：给模板，但必须标成待校正。"""
    graph = MockAppService().create_from_text("随便说点什么", Domain.FLOWCHART)
    assert graph.provenance.needs_review is True
    assert graph.provenance.confidence < 0.6


# ------------------------------------------------- 第二个事故：流程图"没变动"


def test_prime_sentence_reaches_a_prime_graph() -> None:
    """事故二：输入「判断一个数是不是素数」，界面还显示上次的「圆的面积」。

    根因是词表里根本没有"素数"，只剩一个"判断"又被 ``>=2 分`` 的门槛拦掉，
    于是落到最小模板（沿用上一次的标题），看起来就像"没反应"。

    这里只钉**语义**："是素数、带判断分支、不是上次那张图"，不钉出处 ——
    现在真实通道（模板/模型）优先，以后换实现这套断言照样成立。
    """
    graph = MockAppService().create_from_text("判断一个数是不是素数", Domain.FLOWCHART)
    assert "素数" in graph.name or "质数" in graph.name
    assert "圆" not in graph.name and "面积" not in graph.name
    kinds = {node.kind.value for node in graph.nodes}
    assert "CONDITION" in kinds, "素数必须带判断"
    assert kinds & {"WHILE", "FOR"}, "素数必须带循环"
    assert graph.provenance.needs_review is False


def test_factorial_sentence_reaches_the_factorial_fixture() -> None:
    """兜底模板库里没有"阶乘"，所以这句必须靠本地剧本接住 —— 两层互补，不是冗余。"""
    graph = MockAppService().create_from_text("计算阶乘", Domain.FLOWCHART)
    assert graph.name == "求阶乘"
    assert any(node.kind.value == "WHILE" for node in graph.nodes)


@pytest.mark.parametrize(
    "sentence",
    ["判断素数", "是不是质数", "请帮我写一个判断素数的程序"],
)
def test_prime_aliases_land_on_the_same_graph(sentence: str) -> None:
    """同义说法要落到同一张图，不然用户每次换个词就被判成"没听懂"。"""
    assert MockAppService().create_from_text(sentence, Domain.FLOWCHART).name == "素数判断"


@pytest.mark.parametrize("sentence", ["计算 n 的阶乘", "阶乘计算器"])
def test_factorial_aliases_land_on_the_same_graph(sentence: str) -> None:
    assert MockAppService().create_from_text(sentence, Domain.FLOWCHART).name == "求阶乘"


def test_range_word_does_not_steal_factorial() -> None:
    """「求 1 到 n 的阶乘」里的"1 到"是范围，不是累加 —— 别被它劫持。"""
    assert MockAppService().create_from_text("求 1 到 n 的阶乘", Domain.FLOWCHART).name == "求阶乘"
    # 反过来，真的在求和时必须还是累加
    assert MockAppService().create_from_text("求 1 到 n 的和", Domain.FLOWCHART).name == "累加 1 到 n"


def test_prime_and_factorial_graphs_actually_run() -> None:
    """样例不是画着看的：素数图要能判 7 和 9，阶乘图要能算 5!。"""
    service = MockAppService()
    prime = service.create_from_text("判断一个数是不是素数", Domain.FLOWCHART)
    assert service.execute(prime, {"n": 7}).success is True
    assert service.execute(prime, {"n": 9}).success is True

    factorial = service.create_from_text("计算阶乘", Domain.FLOWCHART)
    result = service.execute(factorial, {"n": 5})
    assert result.success is True
    assert 120 in result.outputs.values()


def test_two_requests_produce_different_graphs() -> None:
    """用户连问两次不同问题，第二次必须换图（对应"没有变化"这条反馈）。"""
    service = MockAppService()
    first = service.create_from_text("圆的面积", Domain.FLOWCHART)
    second = service.create_from_text("判断一个数是不是素数", Domain.FLOWCHART)
    assert first.name != second.name
    assert [n.kind.value for n in first.nodes] != [n.kind.value for n in second.nodes]
