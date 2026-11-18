"""文字 → IR 适配器（B3/B4）。

对外契约（冻结）::

    to_graph(text: str, domain: Domain) -> FlowGraph

流程：LLM 结构化输出 → ``diagnose_payload`` 软诊断 → 错误回喂重试 1 次 →
``parse_graph`` 严格校验。无 key / LLM 不可用时回落到预生成缓存与兜底模板
（契约第 9 节风险兜底），保证离线可演示。
"""

from __future__ import annotations

import hashlib
import logging
from pathlib import Path
from typing import Any

from config import get_settings
from inputs.text_templates import match_template
from ir import Domain, FlowGraph, Provenance, diagnose_payload, load_graph, parse_graph
from llm.client import LLMClient, LLMError
from llm.schema import build_messages, load_schema

logger = logging.getLogger("inputs.text_adapter")

#: 缓存版本：兜底模板或 IR 语义变更时递增，否则旧缓存会盖住新模板（踩过一次）
_CACHE_VERSION = "2"


class TextAdapterError(Exception):
    """文字 → IR 失败；message 携带最后一次诊断错误列表。"""

    def __init__(self, message: str, errors: list[str] | None = None) -> None:
        """记录失败原因与最后一次诊断错误列表。"""
        self.errors = errors or []
        detail = "\n".join(self.errors)
        super().__init__(f"{message}\n{detail}" if detail else message)


def _cache_path(text: str, domain: Domain) -> Path:
    key = hashlib.sha1(f"v{_CACHE_VERSION}|{domain.value}|{text.strip()}".encode()).hexdigest()[:16]
    return get_settings().base_dir / "data" / "llm_cache" / f"{key}.flow.json"


def _from_cache(text: str, domain: Domain) -> dict[str, Any] | None:
    path = _cache_path(text, domain)
    if not path.exists():
        return None
    try:
        return load_graph(path).to_dict()
    except Exception:  # 缓存损坏不阻塞主流程
        logger.warning("LLM 缓存损坏，忽略：%s", path)
        return None


def _save_cache(text: str, domain: Domain, graph: FlowGraph) -> None:
    try:
        graph.save(_cache_path(text, domain))
    except OSError as exc:
        logger.warning("写入 LLM 缓存失败：%s", exc)


def _from_llm(text: str, domain: Domain) -> dict[str, Any]:
    """走 LLM：诊断有错时把错误回喂模型重试 1 次（B3 验收要求）。"""
    client = LLMClient()
    schema = load_schema()
    payload = client.chat_json(build_messages(text, domain), schema)
    errors = diagnose_payload(payload)
    if errors:
        logger.info("LLM 输出未通过诊断（%d 条错误），回喂重试 1 次", len(errors))
        payload = client.chat_json(
            build_messages(text, domain, errors=errors, previous=payload), schema
        )
        errors = diagnose_payload(payload)
        if errors:
            raise TextAdapterError("LLM 输出重试后仍未通过结构校验", errors)
    return payload


def to_graph(text: str, domain: Domain) -> FlowGraph:
    """把一段中文描述转成通过严格校验的 FlowGraph。"""
    if not text or not text.strip():
        raise TextAdapterError("输入描述为空")

    settings = get_settings()
    payload: dict[str, Any] | None = None
    if settings.llm_ready:
        try:
            payload = _from_llm(text, domain)
        except LLMError as exc:
            logger.warning("LLM 不可用（%s），回落到缓存/模板", exc)
    if payload is None:
        payload = _from_cache(text, domain) or match_template(text, domain)
    if payload is None:
        raise TextAdapterError(
            "文字转 IR 失败：未配置 LLM_API_KEY（或 LLM 调用失败），"
            "且缓存与兜底模板均未命中该描述"
        )

    errors = diagnose_payload(payload)
    if errors:
        raise TextAdapterError("IR payload 未通过结构校验", errors)
    graph = parse_graph(payload)
    graph.provenance = Provenance(source="text", confidence=0.8, needs_review=False)
    _save_cache(text, domain, graph)
    return graph


__all__ = ["to_graph", "TextAdapterError"]