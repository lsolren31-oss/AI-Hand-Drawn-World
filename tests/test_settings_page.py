"""设置页（C10）与配置覆盖层。

两层都测：
- ``config`` 的覆盖文件：能不能读、能不能写、写坏了会不会把应用带崩；
- 设置页：填进去 → 点保存 → 文件里真的有 → ``get_settings()`` **立刻**是新值。

第二条是关键。配置是 ``lru_cache`` 的，保存后不 ``reload_settings()`` 的话
页面显示"已保存"而后续调用还拿着旧 key —— 这种"看起来生效了"最费时间。
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

import config

pytest.importorskip("streamlit.testing.v1")

from streamlit.testing.v1 import AppTest  # noqa: E402

_PAGE = """
import streamlit as st
st.set_page_config(layout="wide")
from interface import state, theme
from interface.mock_service import MockAppService

st.session_state["service"] = MockAppService()
state.ensure()
theme.inject("dark")
from interface.settings_page import render
render()
"""


@pytest.fixture(autouse=True)
def _restore_settings_cache():
    """用例把配置指到临时文件后，别把缓存里的假值留给下一个用例。"""
    yield
    config.reload_settings()


def _page() -> AppTest:
    return AppTest.from_string(_PAGE, default_timeout=90).run()


def _button(app: AppTest, label: str):
    return next((b for b in app.button if b.label == label), None)


# ---------------------------------------------------------------- 覆盖文件


def test_overrides_round_trip(tmp_path: Path) -> None:
    target = tmp_path / "settings.json"
    config.write_overrides({"llm_model": "demo-model", "exec_max_steps": 1234}, path=target)
    assert json.loads(target.read_text(encoding="utf-8")) == {
        "llm_model": "demo-model",
        "exec_max_steps": 1234,
    }
    assert config.read_overrides(target)["llm_model"] == "demo-model"


def test_empty_value_means_remove_not_write_empty(tmp_path: Path) -> None:
    """清空某一项 = 删掉这条覆盖，回退到 .env。留个空串会让人以为"改过"。"""
    target = tmp_path / "settings.json"
    config.write_overrides({"llm_model": "a", "llm_base_url": "http://x"}, path=target)
    config.write_overrides({"llm_model": "   "}, path=target)
    assert config.read_overrides(target) == {"llm_base_url": "http://x"}


def test_fields_outside_the_whitelist_are_dropped(tmp_path: Path) -> None:
    """配置文件不是代码执行入口：storage_dir 背后是文件读写，不该让 JSON 改。"""
    target = tmp_path / "settings.json"
    config.write_overrides({"storage_dir": "/tmp/evil", "llm_model": "ok"}, path=target)
    assert config.read_overrides(target) == {"llm_model": "ok"}


def test_broken_file_is_treated_as_empty(tmp_path: Path) -> None:
    target = tmp_path / "settings.json"
    target.write_text("{ 这不是 JSON", encoding="utf-8")
    assert config.read_overrides(target) == {}


def test_overrides_are_coerced_to_field_types() -> None:
    base = config.Settings()
    out = config._apply_overrides(
        base, {"exec_max_steps": "500", "llm_model": "  x  ", "llm_temperature": "0.3"}
    )
    assert out.exec_max_steps == 500 and isinstance(out.exec_max_steps, int)
    assert out.llm_model == "x"
    assert out.llm_temperature == pytest.approx(0.3)


def test_bad_value_falls_back_to_the_old_one() -> None:
    base = config.Settings()
    out = config._apply_overrides(base, {"exec_max_steps": "不是数字"})
    assert out.exec_max_steps == base.exec_max_steps


# ---------------------------------------------------------------- 页面


def test_page_renders_and_never_echoes_the_key(monkeypatch, tmp_path: Path) -> None:
    """密钥只写不读：框里是空的，占位符最多露首尾几位，绝不出现整把 key。"""
    monkeypatch.setattr(config, "overrides_path", lambda: tmp_path / "settings.json")
    app = _page()
    assert [e.value for e in app.exception] == []

    boxes = [box for box in app.text_input if box.label == "API Key"]
    assert boxes, "设置页要能填 API Key"
    secret = config.get_settings().llm_api_key
    for box in boxes:
        assert box.value == "", "密钥框不能回填明文"
        assert not secret or secret not in (box.placeholder or "")


def test_save_writes_file_and_takes_effect_immediately(monkeypatch, tmp_path: Path) -> None:
    target = tmp_path / "settings.json"
    monkeypatch.setattr(config, "overrides_path", lambda: target)
    app = _page()

    model_box = next(box for box in app.text_input if box.label == "模型名")
    app = model_box.set_value("demo-model").run()
    _button(app, "保存设置").click().run()

    saved = json.loads(target.read_text(encoding="utf-8"))
    assert saved["llm_model"] == "demo-model"
    # 保存即生效：不 reload 的话这里还是 .env 里的旧模型名
    assert config.get_settings().llm_model == "demo-model"


def test_reset_deletes_the_file(monkeypatch, tmp_path: Path) -> None:
    target = tmp_path / "settings.json"
    monkeypatch.setattr(config, "overrides_path", lambda: target)
    config.write_overrides({"llm_model": "temp"}, path=target)

    app = _page()
    _button(app, "恢复默认").click().run()
    assert not target.exists()


def test_sidebar_no_longer_offers_samples() -> None:
    """「载入样例」已撤（设置页取代了那块位置），别再悄悄加回来。"""
    entry = Path(__file__).resolve().parent.parent / "interface" / "app.py"
    app = AppTest.from_file(str(entry), default_timeout=90).run()
    assert [e.value for e in app.exception] == []
    labels = [box.label for box in app.selectbox]
    assert "样例图" not in labels
