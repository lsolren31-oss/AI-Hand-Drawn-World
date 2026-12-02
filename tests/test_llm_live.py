
from __future__ import annotations

import os

import pytest

from engines.code_generator import generate
from ir import Domain
from services import AppService

pytestmark = [
    pytest.mark.live_llm,
    pytest.mark.skipif(
        os.getenv("E2E_LLM") != "1",
        reason="活体模型用例：设 E2E_LLM=1 才跑（要联网、要 key、慢）",
    ),
]

NOVEL = "输入三个数，输出其中最大的那个"


def test_arbitrary_text_produces_runnable_graph_and_code() -> None:
    service = AppService()

    graph = service.create_from_text(NOVEL, Domain.FLOWCHART)
    assert graph.nodes, "模型没给出节点"

    kinds = {node.kind.value for node in graph.nodes}
    assert kinds & {"INPUT", "PROCESS"}, f"图结构不对：{kinds}"

    result = service.execute(graph)
    assert result.success, f"图跑不起来：{result.error}"

    code = generate(graph)
    compile(code, "<generated>", "exec")
    namespace: dict = {}
    exec(code, namespace)  # noqa: S102 - 就是要证明它真能跑
    solve = namespace.get("solve")
    assert callable(solve), "生成代码里没有 solve 入口"
