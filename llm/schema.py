"""LLM 结构化输出约束与 prompt 组装（B2）。

schema 唯一来源是 ``ir.export_json_schema()``（不手写）；few-shot 样例存于
``llm/prompts/few_shots.json``，系统提示词存于 ``llm/prompts/system.md``。
"""

from __future__ import annotations

import json
from functools import lru_cache
from pathlib import Path
from typing import Any

from config import get_settings
from ir import Domain, export_json_schema, required_param_table

_PROMPTS_DIR = Path(__file__).resolve().parent / "prompts"


@lru_cache(maxsize=1)
def load_schema() -> dict[str, Any]:
    """返回 FlowGraph 的 JSON Schema（与 ir/flow_graph.schema.json 同源）。"""
    return export_json_schema()


@lru_cache(maxsize=1)
def load_system_prompt() -> str:
    """读取系统提示词，并附上节点必填参数契约表。"""
    text = (_PROMPTS_DIR / "system.md").read_text(encoding="utf-8")
    table = "\n".join(f"- {kind}: {params}" for kind, params in required_param_table())
    return text + "\n\n## 节点必填参数速查（契约表）\n\n" + table


@lru_cache(maxsize=1)
def load_few_shots() -> list[dict[str, Any]]:
    """读取 few-shot 样例列表（每项含 description / domain / graph）。"""
    path = get_settings().prompts_dir / "few_shots.json"
    if not path.exists():
        path = _PROMPTS_DIR / "few_shots.json"
    return json.loads(path.read_text(encoding="utf-8"))


def build_messages(
    text: str,
    domain: Domain,
    *,
    errors: list[str] | None = None,
    previous: dict[str, Any] | None = None,
) -> list[dict[str, str]]:
    """组装 chat messages：系统提示 + few-shot 对话 + 用户描述（可带修复上下文）。"""
    messages: list[dict[str, str]] = [{"role": "system", "content": load_system_prompt()}]
    for shot in load_few_shots():
        messages.append(
            {
                "role": "user",
                "content": f"把下面的描述转成 {shot['domain']} 域的 FlowGraph JSON：\n{shot['description']}",
            }
        )
        messages.append(
            {"role": "assistant", "content": json.dumps(shot["graph"], ensure_ascii=False)}
        )
    messages.append(
        {
            "role": "user",
            "content": f"把下面的描述转成 {domain.value} 域的 FlowGraph JSON：\n{text}",
        }
    )
    if errors and previous is not None:
        messages.append({"role": "assistant", "content": json.dumps(previous, ensure_ascii=False)})
        messages.append(
            {
                "role": "user",
                "content": "你上次的输出未通过结构校验，错误如下：\n"
                + "\n".join(errors)
                + "\n请修复全部错误，重新输出完整的合法 JSON 对象（不要解释）。",
            }
        )
    return messages


__all__ = ["load_schema", "load_system_prompt", "load_few_shots", "build_messages"]