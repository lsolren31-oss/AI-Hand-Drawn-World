
from __future__ import annotations

from dataclasses import replace
from pathlib import Path

import pytest

import config
from config import Settings, get_settings, reload_settings


@pytest.fixture(autouse=True)
def _isolate_settings_cache():
    """每条用例前后都清缓存：get_settings 是 lru_cache，串味了排查成本极高。"""
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()




def test_settings_are_cached() -> None:
    assert get_settings() is get_settings()


def test_reload_settings_returns_fresh_instance() -> None:
    first = get_settings()
    second = reload_settings()
    assert second is not first
    assert second.base_dir == first.base_dir


def test_settings_is_frozen() -> None:
    """配置是运行期快照，不允许在执行途中被改。"""
    with pytest.raises(AttributeError):
        get_settings().exec_max_steps = 5  # type: ignore[misc]


def test_llm_ready_requires_key() -> None:
    assert Settings(llm_api_key="").llm_ready is False
    assert Settings(llm_api_key="sk-x").llm_ready is True




@pytest.mark.parametrize(
    ("raw", "expected"),
    [("50", 50), (" 50 ", 50), ("abc", 100_000), ("", 100_000)],
)
def test_env_int_falls_back_on_invalid(
    monkeypatch: pytest.MonkeyPatch, raw: str, expected: int
) -> None:
    """非法值回落到 D10 之后的新默认（10 万步）——它只影响"能跑多久"，不是安全阈值。"""
    monkeypatch.setenv("EXEC_MAX_STEPS", raw)
    assert reload_settings().exec_max_steps == expected




@pytest.mark.parametrize(
    ("raw", "expected"),
    [("1", True), ("true", True), ("YES", True), ("on", True), ("0", False), ("", False)],
)
def test_env_bool_word_list(monkeypatch: pytest.MonkeyPatch, raw: str, expected: bool) -> None:
    monkeypatch.setenv("DEBUG", raw)
    assert reload_settings().debug is expected




def test_env_list_splits_and_strips(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("HTTP_ALLOWED_HOSTS", " api.qq.com ,, example.com ,")
    assert reload_settings().http_allowed_hosts == ["api.qq.com", "example.com"]


def test_env_list_empty_means_allow_all(monkeypatch: pytest.MonkeyPatch) -> None:
    """空串 = 不限制（开发态），这条语义被 http 适配器依赖。"""
    monkeypatch.setenv("HTTP_ALLOWED_HOSTS", "")
    assert reload_settings().http_allowed_hosts == []




def test_paths_can_be_overridden(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("STORAGE_DIR", str(tmp_path / "store"))
    settings = reload_settings()
    assert settings.storage_dir == tmp_path / "store"
    assert settings.base_dir == config.BASE_DIR  # 根目录不受影响


def test_api_key_falls_back_to_openai_env(monkeypatch: pytest.MonkeyPatch) -> None:
    """LLM_API_KEY 是首选名，OPENAI_API_KEY 兼容历史写法。

    注意这里是 `setenv("")` 而不是 `delenv`：本地 `.env` 里有真 key，
    删掉变量只会让 `load_dotenv` 把它写回来。空串才等于"没配"。
    """
    monkeypatch.setenv("LLM_API_KEY", "")
    monkeypatch.setenv("OPENAI_API_KEY", "sk-from-openai")
    assert reload_settings().llm_api_key == "sk-from-openai"


def test_log_level_is_uppercased(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("LOG_LEVEL", "debug")
    assert reload_settings().log_level == "DEBUG"




def test_ensure_dirs_creates_all_runtime_dirs(tmp_path: Path) -> None:
    """只在显式调用时建目录——import 阶段不许有副作用。"""
    settings = replace(
        get_settings(),
        storage_dir=tmp_path / "projects",
        assets_dir=tmp_path / "assets",
        prompts_dir=tmp_path / "prompts",
        logs_dir=tmp_path / "logs",
    )
    settings.ensure_dirs()

    for path in (settings.storage_dir, settings.assets_dir, settings.prompts_dir, settings.logs_dir):
        assert path.is_dir()
