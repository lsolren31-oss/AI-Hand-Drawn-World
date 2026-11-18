"""内置工具适配器（A7）测试：echo / delay / http / subflow 的注册与边界。

`http` 是唯一会碰外网的适配器，所以这里**不发真实请求**——用假的 ``requests.request``
顶替，专门验三道闸门（scheme / 域名白名单 / 超时）与错误包装。理由：
测试一旦依赖网络，CI 会在别人的网络环境里随机变红，那时候没人分得清是代码坏了还是网坏了。
"""

from __future__ import annotations

from dataclasses import replace
from typing import Any

import pytest
import requests

from config import get_settings
from engines.tool_adapters import AdapterError, builtin, get_adapter, has_adapter
from engines.tool_adapters.builtin import (
    MAX_DELAY_SECONDS,
    delay_adapter,
    echo_adapter,
    http_adapter,
    install,
)
from ir.flow_ir import Node, NodeKind


def node(**params: Any) -> Node:
    return Node(id="t", kind=NodeKind.TOOL_CALL, params=params)


class _Response:
    """够用的假响应：只实现适配器真正读的四个属性。"""

    def __init__(self, status: int = 200, text: str = '{"ok": true}', reason: str = "OK") -> None:
        self.status_code = status
        self.text = text
        self.reason = reason

    def json(self) -> Any:
        import json

        return json.loads(self.text)


# ==================== echo ====================


def test_echo_returns_value_param() -> None:
    assert echo_adapter(node(value={"rows": 3}), object()) == {"rows": 3}


def test_echo_falls_back_to_args() -> None:
    assert echo_adapter(node(args=[1, 2]), object()) == [1, 2]


def test_echo_returns_params_without_tool_key() -> None:
    """什么都没给时把整个 params 回显（去掉 tool，否则会自我referencing）。"""
    assert echo_adapter(node(tool="echo", note="hi"), object()) == {"note": "hi"}


# ==================== delay ====================


def test_delay_reads_seconds(monkeypatch: pytest.MonkeyPatch) -> None:
    slept: list[float] = []
    monkeypatch.setattr(builtin.time, "sleep", slept.append)

    assert delay_adapter(node(seconds=0.5), object()) == 0.5
    assert slept == [0.5]


def test_delay_reads_ms(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(builtin.time, "sleep", lambda _: None)
    assert delay_adapter(node(ms=250), object()) == 0.25


def test_delay_clamps_to_max(monkeypatch: pytest.MonkeyPatch) -> None:
    """上限存在的意义：界面上"卡住 60 秒"比"少等一会儿"糟糕得多。"""
    monkeypatch.setattr(builtin.time, "sleep", lambda _: None)
    assert delay_adapter(node(seconds=999), object()) == MAX_DELAY_SECONDS


def test_delay_negative_becomes_zero(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(builtin.time, "sleep", lambda _: None)
    assert delay_adapter(node(seconds=-5), object()) == 0.0


def test_delay_accepts_numeric_string(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(builtin.time, "sleep", lambda _: None)
    assert delay_adapter(node(seconds="1.5"), object()) == 1.5


def test_delay_without_param_raises() -> None:
    with pytest.raises(AdapterError, match="缺少参数 seconds/m_s|缺少参数"):
        delay_adapter(node(tool="delay"), object())


def test_delay_with_non_numeric_raises() -> None:
    with pytest.raises(AdapterError, match="必须是数字"):
        delay_adapter(node(seconds="一会儿"), object())


# ==================== http：闸门一 —— scheme ====================


@pytest.mark.parametrize("params", [{}, {"tool": "http"}, {"url": "   "}])
def test_http_requires_url(params: dict) -> None:
    with pytest.raises(AdapterError, match="缺少 url"):
        http_adapter(node(**params), object())


@pytest.mark.parametrize("url", ["file:///etc/passwd", "ftp://example.com", "javascript:x"])
def test_http_rejects_other_schemes(url: str) -> None:
    with pytest.raises(AdapterError, match="只允许 http/https"):
        http_adapter(node(url=url), object())


# ==================== http：闸门二 —— 域名白名单 ====================


def _settings_with_hosts(monkeypatch: pytest.MonkeyPatch, hosts: list[str]) -> None:
    monkeypatch.setattr(
        builtin, "get_settings", lambda: replace(get_settings(), http_allowed_hosts=hosts)
    )


def test_http_host_not_in_allowlist_is_rejected(monkeypatch: pytest.MonkeyPatch) -> None:
    _settings_with_hosts(monkeypatch, ["api.qq.com"])
    with pytest.raises(AdapterError, match="不在白名单"):
        http_adapter(node(url="https://evil.example.com/x"), object())


def test_http_host_allowlist_matches_subdomain(monkeypatch: pytest.MonkeyPatch) -> None:
    """白名单按域名后缀匹配：`api.qq.com` 应放行 `a.api.qq.com`，但不放行 `notqq.com`。"""
    _settings_with_hosts(monkeypatch, [".api.qq.com"])
    monkeypatch.setattr(requests, "request", lambda *a, **kw: _Response())

    assert http_adapter(node(url="https://a.api.qq.com/x"), object())["status"] == 200

    with pytest.raises(AdapterError, match="不在白名单"):
        http_adapter(node(url="https://notqq.com/x"), object())


def test_http_empty_allowlist_allows_everything(monkeypatch: pytest.MonkeyPatch) -> None:
    """空列表 = 开发态放行（文档承诺过，不能悄悄变严）。"""
    _settings_with_hosts(monkeypatch, [])
    monkeypatch.setattr(requests, "request", lambda *a, **kw: _Response())

    assert http_adapter(node(url="http://anything.test/x"), object())["status"] == 200


# ==================== http：闸门三 —— 请求与结果 ====================


def test_http_returns_parsed_json(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(requests, "request", lambda *a, **kw: _Response())
    assert http_adapter(node(url="http://x.test/api"), object()) == {
        "status": 200,
        "data": {"ok": True},
    }


def test_http_falls_back_to_text_when_body_is_not_json(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(requests, "request", lambda *a, **kw: _Response(text="<html>hi</html>"))
    assert http_adapter(node(url="http://x.test"), object())["data"] == "<html>hi</html>"


def test_http_error_status_raises_with_snippet(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        requests, "request", lambda *a, **kw: _Response(status=500, text="boom", reason="Server Error")
    )

    with pytest.raises(AdapterError) as excinfo:
        http_adapter(node(url="http://x.test"), object())

    message = str(excinfo.value)
    assert "HTTP 500" in message
    assert "boom" in message  # 带片段，否则用户不知道该找谁


def test_http_transport_error_is_wrapped(monkeypatch: pytest.MonkeyPatch) -> None:
    def boom(*_: Any, **__: Any) -> None:
        raise requests.ConnectionError("refused")

    monkeypatch.setattr(requests, "request", boom)

    with pytest.raises(AdapterError, match="请求"):
        http_adapter(node(url="http://x.test"), object())


def test_http_passes_method_headers_json_and_timeout(monkeypatch: pytest.MonkeyPatch) -> None:
    captured: dict[str, Any] = {}

    def fake(method: str, url: str, **kwargs: Any) -> _Response:
        captured.update({"method": method, "url": url, **kwargs})
        return _Response()

    monkeypatch.setattr(requests, "request", fake)

    http_adapter(
        node(
            url="http://x.test/api",
            method="post",
            headers={"X-A": "1"},
            json={"n": 1},
            timeout=5,
        ),
        object(),
    )

    assert captured["method"] == "POST"  # 方法统一大写
    assert captured["headers"] == {"X-A": "1"}
    assert captured["json"] == {"n": 1}
    assert captured["data"] is None
    assert captured["timeout"] == 5


def test_http_string_body_goes_to_data(monkeypatch: pytest.MonkeyPatch) -> None:
    captured: dict[str, Any] = {}

    def fake(method: str, url: str, **kwargs: Any) -> _Response:
        captured.update(kwargs)
        return _Response()

    monkeypatch.setattr(requests, "request", fake)
    http_adapter(node(url="http://x.test", body="raw-text"), object())

    assert captured["data"] == "raw-text"
    assert captured["json"] is None


def test_http_uses_default_timeout_from_settings(monkeypatch: pytest.MonkeyPatch) -> None:
    captured: dict[str, Any] = {}

    def fake(method: str, url: str, **kwargs: Any) -> _Response:
        captured.update(kwargs)
        return _Response()

    monkeypatch.setattr(requests, "request", fake)
    http_adapter(node(url="http://x.test"), object())

    assert captured["timeout"] == get_settings().http_timeout


# ==================== 注册表 ====================


def test_install_registers_all_builtins_once() -> None:
    install()
    install()  # 幂等：重复调用不该报错，也不该覆盖别人的实现

    for name in ("echo", "delay", "http", "subflow"):
        assert has_adapter(name)
        assert callable(get_adapter(name))


def test_adapter_error_is_a_single_catchable_type() -> None:
    """调度器只 catch AdapterError；新适配器必须沿用同一种错误类型。"""
    with pytest.raises(AdapterError):
        http_adapter(node(url="file:///x"), object())
