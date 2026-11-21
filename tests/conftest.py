"""全局测试夹具：**默认把外网关掉**。

`.env` 里一旦填了 `LLM_API_KEY`，任何走 `AppService.create_from_text` 的用例
都会真的去打模型 —— 单条 10~30 秒，而且模型输出有随机性，断言会飘。
所以默认清空 key、把 LLM 磁盘缓存改指临时目录，让整套测试永远本地、确定、秒级。

想验真模型（联网、慢、不进 CI）：见 ``tests/test_llm_live.py`` 的 ``E2E_LLM`` 开关。
"""

from __future__ import annotations

import dataclasses
from pathlib import Path

import pytest

from config import get_settings

#: 这些变量任一为真都会让通道去联网
_LLM_ENV = (
    "LLM_API_KEY",
    "OPENAI_API_KEY",
    "VLM_API_KEY",
    "DASHSCOPE_API_KEY",
)


@pytest.fixture(autouse=True)
def _offline_by_default(request, monkeypatch, tmp_path: Path) -> None:
    """每个用例都跑在"没网"的假设下。

    标了 ``@pytest.mark.live_llm`` 的用例除外 —— 它们本来就是用来验真模型的。

    两件事必须同时做，少一件测试就不可信：

    1. **清空 key**。用 `setenv("")` 而不是 `delenv`：`load_dotenv(override=False)`
       只在变量**不存在**时才写入，留一个空串正好挡住 .env 里的真 key。
    2. **换掉缓存目录**。否则上次真跑留下的 `data/llm_cache/*.flow.json`
       会被 `_from_cache` 当成"识别结果"直接返回，测试看起来绿了，其实什么都没验证。

    换缓存的做法是替换 `text_adapter.get_settings`：`_cache_path` 按
    `settings.base_dir` 拼路径，把 base_dir 指到 tmp 就等于换目录，
    比逐个 patch 内部函数稳。用例自己要 patch `get_settings` 时，
    它的赋值发生在本夹具之后，自然覆盖这里。
    """
    if request.node.get_closest_marker("live_llm") is not None:
        # 活体用例：不碰 key、不换缓存目录，直接用 .env 里的真配置
        get_settings.cache_clear()
        yield
        get_settings.cache_clear()
        return

    for name in _LLM_ENV:
        monkeypatch.setenv(name, "")
    get_settings.cache_clear()

    import inputs.text_adapter as text_adapter

    sandbox = dataclasses.replace(get_settings(), base_dir=tmp_path)
    monkeypatch.setattr(text_adapter, "get_settings", lambda: sandbox)
    yield
    get_settings.cache_clear()


@pytest.fixture
def sandbox_store(tmp_path, monkeypatch) -> Path:
    """把 ``storage.project_store`` 指到临时目录。

    门面的 ``save_project`` / ``load_project`` **不暴露 base 参数**（签名冻结），
    所以只能从 settings 入手 —— 否则跑一次测试就往仓库的 ``data/projects/`` 里
    塞一个真存档，几次之后历史列表里全是测试垃圾。
    """
    from storage import project_store

    root = tmp_path / "projects"
    settings = dataclasses.replace(get_settings(), storage_dir=root)
    monkeypatch.setattr(project_store, "get_settings", lambda: settings)
    return root
