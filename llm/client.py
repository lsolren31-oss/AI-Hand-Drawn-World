"""LLM 客户端封装（B1）。

统一超时 / 重试 / 日志；配置一律来自 ``config.get_settings()``，不直接读 os.environ。
走 OpenAI 兼容的 ``/chat/completions`` HTTP 接口（requests 为核心依赖，无需额外装 openai）。

用法::

    from llm.client import LLMClient
    client = LLMClient()
    text = client.chat([{"role": "user", "content": "你好"}])
    data = client.chat_json(messages, schema)   # 返回解析后的 dict

无 key 时 import 本模块不报错；调用时才抛 ``LLMNotConfiguredError``。
"""

from __future__ import annotations

import json
import logging
import time
from typing import Any

import requests

from config import Settings, get_settings

logger = logging.getLogger("llm.client")

_DEFAULT_BASE_URL = "https://api.openai.com/v1"


class LLMError(Exception):
    """LLM 调用失败的统一异常（网络 / 超时 / 响应格式），不泄漏底层原始异常。"""


class LLMNotConfiguredError(LLMError):
    """未配置 LLM_API_KEY 时调用 LLM 抛出。"""


def extract_json(text: str) -> dict[str, Any]:
    """从模型输出中提取 JSON 对象（容忍 ```json 围栏与前后杂讯）。"""
    s = text.strip()
    if s.startswith("```"):
        s = s.split("\n", 1)[1] if "\n" in s else ""
        if s.endswith("```"):
            s = s[: -3]
    start, end = s.find("{"), s.rfind("}")
    if start == -1 or end <= start:
        raise LLMError(f"模型输出中未找到 JSON 对象：{text[:200]!r}")
    try:
        data = json.loads(s[start : end + 1])
    except json.JSONDecodeError as exc:
        raise LLMError(f"模型输出不是合法 JSON：{exc}") from exc
    if not isinstance(data, dict):
        raise LLMError("模型输出的 JSON 顶层必须是对象")
    return data


class LLMClient:
    """OpenAI 兼容接口的薄封装：超时、重试、日志、JSON 输出。"""

    def __init__(self, settings: Settings | None = None) -> None:
        """使用给定配置构造客户端；缺省取全局配置。"""
        self._settings = settings or get_settings()

    @property
    def settings(self) -> Settings:
        """当前生效的配置快照。"""
        return self._settings

    def _check_ready(self) -> None:
        if not self._settings.llm_ready:
            raise LLMNotConfiguredError(
                "未配置 LLM_API_KEY：请复制 .env.example 为 .env 并填入 key 后重试"
            )

    def chat(
        self,
        messages: list[dict[str, str]],
        *,
        json_mode: bool = False,
        timeout: float | None = None,
    ) -> str:
        """调用 chat completions 返回文本；失败按 llm_max_retries 重试。

        ``timeout`` 缺省用配置里的 ``llm_timeout``。需要长推理的任务（例如把流程图
        补全成代码，实测 kimi-k3 单次 160 秒）要在调用处显式放大，否则会被默认
        60 秒砍掉、还白白重试一次。
        """
        self._check_ready()
        s = self._settings
        wait = timeout if timeout is not None else s.llm_timeout
        base = (s.llm_base_url or _DEFAULT_BASE_URL).rstrip("/")
        url = f"{base}/chat/completions"
        payload: dict[str, Any] = {
            "model": s.llm_model,
            "messages": messages,
            "temperature": s.llm_temperature,
        }
        if json_mode:
            payload["response_format"] = {"type": "json_object"}
        headers = {
            "Authorization": f"Bearer {s.llm_api_key}",
            "Content-Type": "application/json",
        }

        attempts = s.llm_max_retries + 1
        last_error = ""
        for attempt in range(1, attempts + 1):
            started = time.monotonic()
            try:
                resp = requests.post(url, json=payload, headers=headers, timeout=wait)

                elapsed = time.monotonic() - started
                if resp.status_code != 200:
                    last_error = f"HTTP {resp.status_code}: {resp.text[:300]}"
                    logger.warning(
                        "LLM 调用失败 model=%s attempt=%d/%d %.2fs %s",
                        s.llm_model, attempt, attempts, elapsed, last_error,
                    )
                    continue
                body = resp.json()
                content = body["choices"][0]["message"]["content"]
                usage = body.get("usage") or {}
                logger.info(
                    "LLM 调用成功 model=%s attempt=%d/%d %.2fs tokens=%s",
                    s.llm_model, attempt, attempts, elapsed,
                    usage.get("total_tokens", "n/a"),
                )
                return content
            except (requests.RequestException, KeyError, ValueError, IndexError) as exc:
                elapsed = time.monotonic() - started
                last_error = f"{type(exc).__name__}: {exc}"
                logger.warning(
                    "LLM 调用异常 model=%s attempt=%d/%d %.2fs %s",
                    s.llm_model, attempt, attempts, elapsed, last_error,
                )
        raise LLMError(f"LLM 调用失败（已重试 {attempts - 1} 次）：{last_error}")

    def chat_json(
        self,
        messages: list[dict[str, str]],
        schema: dict[str, Any] | None = None,
        *,
        timeout: float | None = None,
    ) -> dict[str, Any]:
        """要求模型输出 JSON 并解析为 dict；schema 仅作为提示约束注入。"""
        msgs = list(messages)
        if schema is not None:
            msgs.append(
                {
                    "role": "system",
                    "content": "输出必须严格符合以下 JSON Schema：\n"
                    + json.dumps(schema, ensure_ascii=False),
                }
            )
        last_error = ""
        for _ in range(self._settings.llm_max_retries + 1):
            content = self.chat(msgs, json_mode=True, timeout=timeout)
            try:
                return extract_json(content)
            except LLMError as exc:
                last_error = str(exc)
                msgs.append({"role": "assistant", "content": content})
                msgs.append(
                    {
                        "role": "user",
                        "content": f"上次输出无法解析为 JSON（{last_error}）。"
                        "请只输出一个合法 JSON 对象，不要任何解释或围栏。",
                    }
                )
        raise LLMError(f"LLM 未能在重试内输出合法 JSON：{last_error}")


__all__ = ["LLMClient", "LLMError", "LLMNotConfiguredError", "extract_json"]