"""端到端验收：文字 → 流程图 IR → 引擎执行 / 生成代码执行。

与 `logs/e2e_text_to_code.py` 同源，区别是走 pytest：

- 强制走兜底模板（清空 key、缓存目录用 tmp_path 隔离），不联网、不依赖 LLM；
- 每条用例都断言「引擎输出 == 生成代码输出 == 期望值」。引擎执行器与代码生成器
  是两套独立实现，只有两者都等于期望，才说明 IR 语义没有被任何一侧曲解——
  只测其中一侧时，两侧同步错掉是发现不了的。
"""

from __future__ import annotations

import contextlib
import dataclasses
import io

import pytest

from engines.code_generator import generate
from engines.dispatch import run_graph
from engines.logic_validator import validate_graph
from inputs.text_adapter import to_graph
from ir import Domain, diagnose_payload

#: (中文描述, 引擎输入, 期望输出)
CASES: list[tuple[str, dict, object]] = [
    ("输入整数n，判断奇偶，偶数输出偶数否则输出奇数", {"n": 7}, "奇数"),
    ("输入整数n，判断奇偶，偶数输出偶数否则输出奇数", {"n": 8}, "偶数"),
    ("输入n，累加1到n求和并输出total", {"n": 5}, 15),
    ("输入n，累加1到n求和并输出total", {"n": 0}, 0),
    ("输入三个数a、b、c，求最大值并输出", {"a": 3, "b": 9, "c": 5}, 9),
    ("输入字符串s，反转后输出", {"s": "abcd"}, "dcba"),
    ("输入成绩score，按分数分级：90以上优秀，80以上良好，60以上及格，否则不及格",
     {"score": 95}, "优秀"),
    ("输入成绩score，按分数分级：90以上优秀，80以上良好，60以上及格，否则不及格",
     {"score": 85}, "良好"),
    ("输入成绩score，按分数分级：90以上优秀，80以上良好，60以上及格，否则不及格",
     {"score": 59}, "不及格"),
    ("输入年份year，判断是否闰年", {"year": 2000}, "闰年"),
    ("输入年份year，判断是否闰年", {"year": 1900}, "平年"),
    ("输入n，判断是否素数", {"n": 97}, "是素数"),
    ("输入n，判断是否素数", {"n": 9}, "不是素数"),
    ("找出所有水仙花数并输出", {}, 407),
    ("用冒泡思路对列表nums单趟冒泡出最大值并输出", {"nums": [5, 2, 9, 1]}, 9),
]

_IDS = [f"{desc[:10]}-{inputs}" for desc, inputs, _ in CASES]


@pytest.fixture
def template_only(monkeypatch, tmp_path):
    """切到「无 key + 空缓存目录」：强制走兜底模板，保证用例离线可重复。"""
    import inputs.text_adapter as text_adapter
    from config import get_settings

    monkeypatch.setattr(
        text_adapter, "get_settings",
        lambda: dataclasses.replace(get_settings(), llm_api_key="", base_dir=tmp_path),
    )


@pytest.mark.parametrize(("desc", "inputs", "expected"), CASES, ids=_IDS)
def test_text_chain_matches_expectation(template_only, desc, inputs, expected) -> None:
    """文字 → IR → 引擎 / 生成代码，两侧输出都必须等于期望值。"""
    graph = to_graph(desc, Domain.FLOWCHART)
    assert diagnose_payload(graph.to_dict()) == []
    assert [i for i in validate_graph(graph) if i.severity == "error"] == []

    result = run_graph(graph, inputs, max_steps=20000)
    assert result.success, f"引擎执行失败：{result.error}"
    assert list(result.outputs.values())[-1] == expected

    namespace: dict = {"__file__": __file__}
    exec(compile(generate(graph), "<e2e>", "exec"), namespace)
    with contextlib.redirect_stdout(io.StringIO()):
        assert namespace["solve"](**inputs) == expected
