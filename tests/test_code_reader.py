"""代码 → 流程图（B14，``inputs/code_reader.py``）的回归锁。

这个功能的价值在于**精确**：源码是确定性的，读不懂就必须报错。
所以这里锁住的不是"能转多少种写法"，而是三件事：

1. **拓扑逐边正确**：判断真分两路、循环体真的回边、汇合点真的汇合；
2. **读不懂一定报错**：不支持语法必须抛 ``CodeReadError`` 且带行号，
   绝不允许产出一张"看起来完整、语义是错"的图；
3. **round-trip 语义等价**：转出来的图再生成代码，跑出的结果与原代码一致。
   第 3 条是前两条的总验收——只验节点数等于没验。
"""

from __future__ import annotations

import ast
import subprocess
import sys
import tempfile
from pathlib import Path

import pytest

from engines.code_generator import generate
from engines.logic_validator import validate_graph
from inputs.code_reader import CodeReadError, to_graph
from ir import Domain


def _edges(graph) -> set[tuple[str, str, str | None]]:
    return {(edge.from_, edge.to, edge.label) for edge in graph.edges}


def _kinds(graph) -> list[str]:
    return [node.kind.value for node in graph.nodes]


# ---------------------------------------------------------------- 拓扑正确


def test_sequential_code_becomes_a_chain() -> None:
    """顺序代码：赋值 → 赋值 → 输出，一条直线。"""
    graph = to_graph(
        """\
x = 1
y = x + 2
print(y)
"""
    )
    assert _kinds(graph) == ["START", "PROCESS", "PROCESS", "OUTPUT", "END"]
    labels = [n.label for n in graph.nodes]
    assert "x = 1" in labels
    assert "输出 y" in labels
    assert validate_graph(graph) == []


def test_input_type_is_carried_over() -> None:
    """``int(input())`` 的类型必须带进 variables。

    这里是真踩过的坑：类型丢了会被当成 ``str``，生成的程序拿到命令行参数 "5"
    后执行 ``i <= n`` 直接 TypeError —— 图是对的，程序一跑就炸。

    注意断言里**没有 default 键**：引擎会把 ``default: None`` 当成"初始值就是 None"
    再按类型转，``int(None)`` 直接 InputError。没有默认值就不该有这个键。
    """
    graph = to_graph("n = int(input())\nprint(n)\n")
    assert graph.variables["n"] == {"type": "int"}

    plain = to_graph("s = input()\nprint(s)\n")
    assert plain.variables["s"]["type"] == "str"


def test_if_elif_else_uses_nested_conditions() -> None:
    """``elif`` 在 AST 里就是嵌套 ``If``：展开成两个 CONDITION，各带 True/False。"""
    graph = to_graph(
        """\
x = 3
if x > 0:
    print("正")
elif x == 0:
    print("零")
else:
    print("负")
"""
    )
    conds = [n for n in graph.nodes if n.kind.value == "CONDITION"]
    assert len(conds) == 2
    edges = _edges(graph)
    # 第二个判断挂在第一个的 False 分支上
    assert (conds[0].id, conds[1].id, "False") in edges
    # 三个输出各自独立
    outputs = [n for n in graph.nodes if n.kind.value == "OUTPUT"]
    assert len(outputs) == 3
    assert validate_graph(graph) == []


def test_while_body_loops_back_to_condition() -> None:
    """循环体最后一步必须回到 WHILE 节点，否则跑一次就完事。"""
    graph = to_graph(
        """\
i = 0
while i < 3:
    i = i + 1
print(i)
"""
    )
    loop = next(n for n in graph.nodes if n.kind.value == "WHILE")
    body = next(n for n in graph.nodes if n.kind.value == "PROCESS" and n.params.get("assign") == "i = i + 1")
    edges = _edges(graph)
    assert (loop.id, body.id, "True") in edges
    assert (body.id, loop.id, None) in edges
    # False 出循环，接到输出
    out = next(n for n in graph.nodes if n.kind.value == "OUTPUT")
    assert (loop.id, out.id, "False") in edges


def test_for_range_becomes_for_node_with_params() -> None:
    """``for i in range(...)`` 映射成 FOR，``range`` 表达式原样保留。"""
    graph = to_graph(
        """\
n = 4
total = 0
for i in range(1, n + 1):
    total = total + i
print(total)
"""
    )
    loop = next(n for n in graph.nodes if n.kind.value == "FOR")
    assert loop.params == {"var": "i", "range": "range(1, n + 1)"}
    assert validate_graph(graph) == []


def test_function_params_become_input_nodes() -> None:
    """函数入参 → INPUT 节点：图和生成的程序都从这里要输入。"""
    graph = to_graph(
        """\
def solve(n: int, k: int) -> int:
    return n * k
"""
    )
    inputs = [n for n in graph.nodes if n.kind.value == "INPUT"]
    assert [n.params["var"] for n in inputs] == ["n", "k"]
    assert graph.variables["n"]["type"] == "int"


def test_main_guard_wins_over_other_functions() -> None:
    """有 ``if __name__ == "__main__"`` 就以它为准，别去猜该转哪个函数。"""
    graph = to_graph(
        """\
def helper(x):
    return x + 1


if __name__ == "__main__":
    n = int(input())
    print(n)
"""
    )
    assert "helper" not in " ".join(node.label for node in graph.nodes)
    assert [n.params.get("var") for n in graph.nodes if n.kind.value == "INPUT"] == ["n"]


def test_unreachable_code_after_return_is_skipped() -> None:
    """``return`` 之后的语句不可达，跳过而不是接成一张假的分叉图。"""
    graph = to_graph(
        """\
def solve(n: int) -> int:
    if n > 1:
        return n
        n = n + 1
    return 0
"""
    )
    assert len([n for n in graph.nodes if n.kind.value == "OUTPUT"]) == 2
    assert "n = n + 1" not in " ".join(n.label for n in graph.nodes)


def test_indented_snippet_is_dedented() -> None:
    """从编辑器里复制出来的片段常带整体缩进，应当自动去缩进而不是报 IndentationError。"""
    graph = to_graph(
        """\
    total = 0
    for i in range(3):
        total += i
    print(total)
"""
    )
    assert "FOR" in _kinds(graph)


# ---------------------------------------------------------------- 拒绝不可表达


@pytest.mark.parametrize(
    ("source", "needle"),
    [
        ("for i in range(3):\n    break\n", "break"),
        ("while True:\n    continue\n", "continue"),
        ("try:\n    x = 1\nexcept Exception:\n    x = 2\n", "try"),
        ("with open('a') as f:\n    x = 1\n", "with"),
        ("a = b = 1\n", "多个变量"),
        ("a, b = 1, 2\n", "单个名字"),
        ("xs = [1]\nxs[0] = 2\n", "单个名字"),
        ("print(1, 2)\n", "print 只支持一个值"),
        ("for x in [1, 2]:\n    print(x)\n", "range"),
        ("x = 2\ny = x.real\n", "超出流程图支持范围"),
    ],
)
def test_unsupported_syntax_is_rejected_with_reason(source: str, needle: str) -> None:
    """不支持的写法全部拦下，报错里要说清是什么——不能只说"失败了"。"""
    with pytest.raises(CodeReadError) as info:
        to_graph(source)
    assert needle in str(info.value)


def test_rejection_carries_line_number() -> None:
    """带行号才算可用：用户手里有一份能跑的代码，指不到位置等于没说。"""
    with pytest.raises(CodeReadError) as info:
        to_graph("x = 1\ny = 2\nbreak\n")
    assert "第 3 行" in str(info.value)


def test_syntax_error_reports_line() -> None:
    with pytest.raises(CodeReadError) as info:
        to_graph("if True\n    pass\n")
    assert "语法错误" in str(info.value)
    assert info.value.line == 1


def test_workflow_domain_is_refused() -> None:
    """代码里推不出并行与人工审批，不能在 workflow 域硬造一张图。"""
    with pytest.raises(CodeReadError) as info:
        to_graph("x = 1\n", Domain.WORKFLOW)
    assert "流程图" in str(info.value)


def test_empty_source_is_refused() -> None:
    with pytest.raises(CodeReadError):
        to_graph("   \n\n")
    with pytest.raises(CodeReadError):
        to_graph("import os\n")


def test_provenance_is_manual_because_ir_has_no_code_source() -> None:
    """``Provenance.source`` 是冻结的四个取值，没有 ``code``；这里必须落成 ``manual``。

    如果哪天 IR v2 加了 ``code``，这条会失败——那时把两处一起改。
    """
    graph = to_graph("x = 1\nprint(x)\n")
    assert graph.provenance.source == "manual"
    assert graph.provenance.confidence == 1.0


# ---------------------------------------------------------------- round-trip


def _run_generated(code: str, *args: str) -> str:
    """把生成的代码写成文件、用子进程按命令行参数跑一遍，返回最后一行输出。"""
    path = Path(tempfile.mkdtemp()) / "prog.py"
    path.write_text(code, encoding="utf-8")
    proc = subprocess.run(
        [sys.executable, str(path), *args],
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=60,
    )
    assert proc.returncode == 0, proc.stderr[-400:]
    return proc.stdout.strip().splitlines()[-1]


@pytest.mark.parametrize("n", [1, 5, 40])
def test_roundtrip_for_loop_matches_original(n: int) -> None:
    """``for`` 累加：图 → 代码 → 运行，结果必须等于 Python 自己算的。"""
    graph = to_graph(
        """\
def solve(n: int) -> int:
    total = 0
    for i in range(1, n + 1):
        total += i
    return total
"""
    )
    assert _run_generated(generate(graph), str(n)) == str(sum(range(1, n + 1)))


@pytest.mark.parametrize("n", [0, 3, 9])
def test_roundtrip_while_loop_matches_original(n: int) -> None:
    graph = to_graph(
        """\
def solve(n: int) -> int:
    total = 0
    i = 1
    while i <= n:
        total = total + i
        i = i + 1
    return total
"""
    )
    assert _run_generated(generate(graph), str(n)) == str(sum(range(1, n + 1)))


@pytest.mark.parametrize(("n", "expect"), [(-3, "负"), (0, "零"), (4, "正")])
def test_roundtrip_if_elif_chain_matches_original(n: int, expect: str) -> None:
    """三段分支：每条路径都要走对，不能只测中间那条。"""
    graph = to_graph(
        """\
def solve(n: int) -> str:
    if n > 0:
        r = "正"
    elif n == 0:
        r = "零"
    else:
        r = "负"
    return r
"""
    )
    assert _run_generated(generate(graph), str(n)) == expect


def test_generated_code_compiles_for_nested_structures() -> None:
    """嵌套（循环里带判断）生成的代码必须能编译——结构性错误在这里就露头。"""
    graph = to_graph(
        """\
def solve(n: int) -> int:
    count = 0
    for i in range(1, n + 1):
        if i % 2 == 0:
            count = count + 1
        else:
            count = count + 0
    return count
"""
    )
    compile(generate(graph), "<generated>", "exec")
    assert validate_graph(graph) == []
    assert _run_generated(generate(graph), "6") == "3"


def test_graph_runs_in_engine_directly() -> None:
    """转出来的图直接交给引擎要能跑出结果。

    锁的是一个真 bug：``variables`` 里写 ``default: None`` 时，引擎初始化会
    ``int(None)`` → ``InputError``。而"生成代码能跑"那条测试走的是另一条路，
    抓不到它 —— 两个执行器（解释器 / 生成的程序）都得验。
    """
    from engines.dispatch import run_graph

    out = run_graph(to_graph("n = int(input())\nprint(n * 2)\n"), {"n": 21})
    assert out.success, out.error
    assert list(out.outputs.values()) == [42]


def test_user_code_is_never_executed() -> None:
    """转换只读 AST：源码里的副作用必须被拦下，而不是被执行。

    证据不是"我看代码没用 exec"，而是**真写一个会创建文件的调用，然后看文件在不在**。
    """
    marker = Path(tempfile.mkdtemp()) / "should_not_exist.txt"
    source = f"open({str(marker)!r}, 'w').write('x')\n"
    with pytest.raises(CodeReadError):
        to_graph(source)
    assert not marker.exists()
    assert isinstance(ast.parse("x = 1"), ast.Module)  # 对照：同一入口确实是 ast 通路
