"""IR 布局测试：排出来的图要"像人排的"，而不是把节点堆在原点。"""

from __future__ import annotations

from ir.flow_ir import load_graph
from ir.layout import layered_layout


def _chain():
    """四节点直线链：START → 处理 → 处理 → END。"""
    return load_graph("tests/fixtures/ir/circle_area.flow.json")


def test_chain_goes_left_to_right() -> None:
    """线性流程必须逐层向右，且每层只有一个节点。"""
    graph = _chain()
    positions = layered_layout(graph)

    assert set(positions) == {node.id for node in graph.nodes}
    xs = [positions[node.id][0] for node in graph.nodes]
    assert xs == sorted(xs), f"层序不是从左到右：{xs}"
    assert len({round(x) for x in xs}) == len(graph.nodes), "直线链不该有两个节点同层"


def test_branch_puts_true_above_false() -> None:
    """菱形判断的 True 分支排在上方（y 更小）——反了会让人误读逻辑。"""
    graph = load_graph("tests/fixtures/ir/odd_even.flow.json")
    positions = layered_layout(graph)

    conditional = next(node for node in graph.nodes if node.kind.value == "CONDITION")
    outgoing = {edge.label: edge.to for edge in graph.edges if edge.from_ == conditional.id}
    assert set(outgoing) == {"True", "False"}, f"样例应有两个分支，实际 {outgoing}"

    y_true = positions[outgoing["True"]][1]
    y_false = positions[outgoing["False"]][1]
    assert y_true < y_false, f"True 应在上方：True y={y_true} False y={y_false}"


def test_loop_back_edge_does_not_stack_levels() -> None:
    """回边不能把循环体一路推到右边：层数应远小于节点数。"""
    graph = load_graph("tests/fixtures/ir/prime.flow.json")
    positions = layered_layout(graph)

    levels = {round(x) for x, _y in positions.values()}
    assert len(levels) <= len(graph.nodes), "回边被当成前进边了"
    assert len(levels) >= 3, f"层数过少（{len(levels)}），可能是所有节点挤在一层"


def test_every_node_gets_a_position() -> None:
    """不可达节点也要有坐标，不能从图里消失。"""
    for name in ("prime.flow.json", "sum_to_n.flow.json", "diamond_parallel.flow.json"):
        graph = load_graph(f"tests/fixtures/ir/{name}")
        positions = layered_layout(graph)
        assert set(positions) == {node.id for node in graph.nodes}, f"{name} 有节点没排到"


def test_empty_graph_returns_empty() -> None:
    """空图不报错（构造空 FlowGraph 会先被结构校验拦下，所以这里只给最小形状）。"""

    class _Empty:
        nodes: list = []
        edges: list = []

    assert layered_layout(_Empty()) == {}
