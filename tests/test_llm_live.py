"""活体用例：真·任意描述 → 图 → 可执行代码。

**默认跳过**，因为它要联网、要花钱、单条 10~40 秒，还不能进 CI：
模型换了、网断了、key 过期了都会红，那不是回归，那是环境。

    E2E_LLM=1 pytest tests/test_llm_live.py -q

它守的不是"模型答得好不好"，而是**这条链路有没有被接回去**：
门面一旦被人改回 ``raise _todo``、或者 ``text_adapter`` 被绕过，
离线用例照样全绿（因为都走模板），只有这里会红。
"""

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

#: 故意选模板库里没有的说法 —— 命中模板就说明根本没走模型，这个用例就白跑了
NOVEL = "输入三个数，输出其中最大的那个"


def test_arbitrary_text_produces_runnable_graph_and_code() -> None:
    service = AppService()

    graph = service.create_from_text(NOVEL, Domain.FLOWCHART)
    assert graph.nodes, "模型没给出节点"

    # 走的是模型而不是兜底模板：模板库没有"最大/三个数"，能画出来就说明确实读了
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
