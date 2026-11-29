"""设置页（C10）：把"接哪个模型、用哪把 key"从 .env 搬到界面上。

### 为什么要有这一页

`.env` 对开发者是常识，对来演示/试用的人是一道墙：他手里有 key，但要先找到仓库、
复制 `.env.example`、改文件、重启进程。设置页把这一步压成"粘进去 → 保存 → 立刻生效"。

### 存哪儿

``data/settings.json``（已 gitignore）。保存后会调 ``config.reload_settings()``
清掉配置缓存，所以**不用重启**：下一次调用 ``get_settings()`` 就是新值。
优先级 ``settings.json`` > ``.env`` > 系统环境变量 > 代码默认值（见 ``config`` 模块头）。

### 几个不得不这样的决定

1. **key 只写不读**：输入框永远以空值 + 掩码占位（``sk-…3f2a``）呈现，不回填明文。
   Streamlit 的组件会把 value 塞进前端，回填等于把 key 印在页面上。
2. **空白 = 不改**：想清掉某一项要勾"清除"。否则用户只想改模型名、顺手把 key 框
   留空，key 就被"保存"成空了 —— 这种事故排查起来最费劲。
3. **能改的字段有白名单**（``config.OVERRIDABLE_FIELDS``）：配置文件不是代码执行入口，
   ``storage_dir`` 这类值背后是文件读写，不该让一个 JSON 改。
4. **测试连接只测文本模型**：读图（VLM）那条路要喂一张真图，主 venv 里不一定有 cv2，
   在设置页做"假测试"不如不做 —— 那一栏只报"够不够条件调"，真连通性上传一张图最准。
"""

from __future__ import annotations

import os
import time

import streamlit as st

import config
from config import get_settings
from interface import components as c
from interface import state

__all__ = ["render"]

#: 每项配置对应的环境变量名（用来在页面上说明"这个值是从哪来的"）。
_ENV_KEYS: dict[str, tuple[str, ...]] = {
    "llm_api_key": ("LLM_API_KEY", "OPENAI_API_KEY"),
    "llm_base_url": ("LLM_BASE_URL", "OPENAI_BASE_URL"),
    "llm_model": ("LLM_MODEL",),
    "vlm_api_key": ("VLM_API_KEY", "DASHSCOPE_API_KEY"),
    "vlm_base_url": ("VLM_BASE_URL",),
    "vlm_model": ("VLM_MODEL",),
    "exec_max_steps": ("EXEC_MAX_STEPS",),
    "exec_max_events": ("EXEC_MAX_EVENTS",),
    "http_timeout": ("HTTP_TIMEOUT",),
    "vlm_max_side": ("VLM_MAX_SIDE",),
    "sketch_read_mode": ("SKETCH_READ_MODE",),
}

#: 读图策略的显示名 → 取值。顺序即页面上从上到下的顺序：准的在上，
#: 因为用户点进设置页多半就是为了"读得不准"。
_READ_MODES: dict[str, str] = {
    "accurate": "准确优先 · 视觉模型读整张图（20~60 秒，字基本不错）",
    "fast": "速度优先 · 本地 OCR（十几秒，手写字会错一两个字）",
}


def _rev() -> int:
    """输入框的"代"。保存后 +1，让所有输入框按新配置重建一遍。

    Streamlit 的输入框一旦有了 key，``value=`` 只在第一次生效 —— 不换代的话
    保存完页面上还是旧值，用户会以为没存上。
    """
    return int(st.session_state.get("settings_rev", 0))


def _key(name: str, *, secret: bool = False) -> str:
    """输入框的 session 键。非密钥项带"代"，密钥项不带（它的值永远从空开始）。"""
    return f"cfg_{name}" if secret else f"cfg_{name}_{_rev()}"


def _mask(secret: str) -> str:
    """只露首尾，中间打点。短于 12 位就干脆只露后 4 位。"""
    if not secret:
        return ""
    if len(secret) <= 12:
        return "…" + secret[-4:]
    return f"{secret[:5]}…{secret[-4:]}"


def _source(name: str) -> str:
    """这一项当前的值是谁给的。"""
    if name in config.read_overrides():
        return "界面设置"
    if any(os.getenv(env) for env in _ENV_KEYS.get(name, ())):
        return ".env / 环境变量"
    return "默认值"


def _file_hint() -> str:
    """给用户看的配置文件位置：在仓库里就显示相对路径，否则给绝对路径。"""
    path = config.overrides_path()
    try:
        return path.relative_to(config.BASE_DIR).as_posix()
    except ValueError:      # 测试/自定义路径指到了仓库外
        return str(path)


# ---------------------------------------------------------------- 保存 / 测试


def _save() -> None:
    """把页面上所有框读一遍写进 settings.json。

    在 ``on_click`` 里跑：回调先于脚本重跑，所以这里改 ``settings_rev`` 不会
    触发 "widget 已实例化后不能再改" 的异常。
    """
    rev = _rev()
    patch: dict[str, object] = {}

    for name in ("llm_base_url", "llm_model", "vlm_base_url", "vlm_model"):
        patch[name] = st.session_state.get(_key(name), "")

    # 密钥：空白表示"不改"，勾了"清除"才真的删
    for name, flag in (("llm_api_key", "cfg_llm_clear"), ("vlm_api_key", "cfg_vlm_clear")):
        typed = (st.session_state.get(_key(name, secret=True)) or "").strip()
        if st.session_state.get(flag):
            patch[name] = ""
            st.session_state[flag] = False
            st.session_state[_key(name, secret=True)] = ""
        elif typed:
            patch[name] = typed
            st.session_state[_key(name, secret=True)] = ""

    for name in ("exec_max_steps", "exec_max_events", "http_timeout", "vlm_max_side"):
        value = st.session_state.get(_key(name))
        if value is not None:
            patch[name] = int(value)

    mode = st.session_state.get(_key("sketch_read_mode"))
    if mode:
        patch["sketch_read_mode"] = mode

    path = config.write_overrides(patch)
    st.session_state["settings_rev"] = rev + 1       # 换代 → 输入框按新值重建
    st.session_state["settings_probe"] = None
    st.toast(f"已保存到 {path.name}，立即生效", icon="💾")


def _test_llm() -> None:
    """往当前配置的接口发一句最短的话，看它回不回。

    只测"通不通"，不测"准不准"：一次 20 秒的超时上限，返回什么内容都算通过，
    报错则原样贴出（含 HTTP 状态），不然用户只能盯着"失败"两个字猜。
    """
    from llm.client import LLMClient, LLMError, LLMNotConfiguredError  # noqa: PLC0415

    started = time.monotonic()
    try:
        reply = LLMClient().chat(
            [{"role": "user", "content": "只回复两个字：可用"}], timeout=20
        )
    except LLMNotConfiguredError:
        # 默认文案在讲 .env，这一页的人正看着输入框，指路要指到眼前
        st.session_state["settings_probe"] = (
            "err", "还没配置 key：在上面「API Key」粘一把，保存后再点这里"
        )
        return
    except LLMError as exc:
        st.session_state["settings_probe"] = ("err", str(exc))
        return
    except Exception as exc:  # noqa: BLE001 - 未预料的异常也要变成人话
        st.session_state["settings_probe"] = ("err", f"{type(exc).__name__}: {exc}")
        return
    st.session_state["settings_probe"] = (
        "ok",
        f"{time.monotonic() - started:.1f}s · 模型回了「{reply.strip()[:24]}」",
    )


def _reset() -> None:
    """恢复默认 = 删掉 settings.json，回退到 .env。"""
    removed = config.clear_overrides()
    st.session_state["settings_rev"] = _rev() + 1
    st.session_state["settings_probe"] = None
    st.toast("已恢复默认（回退到 .env）" if removed else "本来就没有界面设置", icon="↩️")


# ---------------------------------------------------------------- 页面


def render() -> None:
    state.ensure()
    settings = get_settings()

    c.hero(
        "设置",
        "填好模型接口和密钥，保存即刻生效，不用重启进程。留空表示沿用 .env。",
        meta=[
            ("LLM 已配置" if settings.llm_ready else "LLM 未配置",
             "ok" if settings.llm_ready else "warn"),
            ("读图 " + ("已配置" if settings.vlm_ready else "未配置"),
             "ok" if settings.vlm_ready else "mute"),
            (f"配置文件 {_file_hint()}", "mute"),
        ],
    )

    left, right = st.columns([1.3, 1], gap="large")

    with left:
        _llm_section(settings)
        _vlm_section(settings)
        _advanced(settings)

    with right:
        _status_side(settings)
        _probe_result()

    col_save, col_reset, _ = st.columns([1, 1, 2])
    col_save.button("保存设置", type="primary", width="stretch", on_click=_save)
    col_reset.button("恢复默认", width="stretch", on_click=_reset)


def _llm_section(settings) -> None:
    c.section("文本模型", "文字描述转流程、补全实现、工作流里的 LLM 节点都走这一组配置")
    _text_row("llm_model", "模型名", settings.llm_model, "例如 gpt-4o-mini / deepseek-flash / kimi-k3")
    _text_row(
        "llm_base_url", "接口地址", settings.llm_base_url,
        "OpenAI 兼容的 /v1 地址；留空 = https://api.openai.com/v1。中转服务填到 /v1 为止",
    )
    _secret_row(
        "llm_api_key", "API Key", settings.llm_api_key, "cfg_llm_clear",
        "清除文本模型的 key（回退到 .env）",
    )

    col_test, col_state = st.columns([1, 2], vertical_alignment="center")
    col_test.button("测试连接", width="stretch", on_click=_test_llm)
    # 这一行说的是"够不够条件调"，不是"能不能通" —— 后者要点了按钮才知道
    col_state.caption(
        f"当前：{'有' if settings.llm_ready else '没有'} key · "
        f"模型 {settings.llm_model or '未填'} · 来源 {_source('llm_api_key')}"
    )


def _vlm_section(settings) -> None:
    c.section("读图模型（可选）", "手绘识别里那条多模态通道；不配就走本地 CV，不影响其它功能")
    _text_row(
        "vlm_model", "模型名", settings.vlm_model,
        "例如 qwen-vl-plus / deepseek-flash；留空 = 关闭读图通道",
    )
    _text_row(
        "vlm_base_url", "接口地址", settings.vlm_base_url,
        "留空则按模型名前缀猜服务商地址；猜不出时上传图片会明确报错",
    )
    _secret_row(
        "vlm_api_key", "API Key", settings.vlm_api_key, "cfg_vlm_clear",
        "清除读图模型的 key（回退到 .env）",
    )

    # 读图策略：这是"准"和"快"的开关，不是高级参数 —— 用户反馈"读出来的字不对"
    # 时，第一个该看的就是这里。所以摆在读图模型下面，不进折叠区。
    label = "读图策略"
    options = list(_READ_MODES)
    current = settings.sketch_read_mode if settings.sketch_read_mode in options else "accurate"
    st.radio(
        label,
        options,
        index=options.index(current),
        key=_key("sketch_read_mode"),
        format_func=lambda key: _READ_MODES[key],
        help=(
            "准确优先：整张图交给视觉模型，字基本不错，20~60 秒；"
            "速度优先：本地 OCR，十几秒，但手写字会读错一两个字（且错的时候置信度也很高）。"
            "没配上面那把 key 时，准确优先会自动回落本地识别。"
        ),
    )
    st.number_input(
        "送图分辨率（长边像素）",
        min_value=0, max_value=4096, step=200,
        value=int(settings.vlm_max_side),
        key=_key("vlm_max_side"),
        help="0 = 原图直送（最准也最慢）。调小省 token，但手写字会先糊掉——"
             "「登录」被读成「登院」多半就出在这一步。",
    )


def _advanced(settings) -> None:
    with st.expander("运行参数（一般不用动）"):
        left, right = st.columns(2)
        left.number_input(
            "步数上限", min_value=1_000, max_value=2_000_000, step=10_000,
            value=int(settings.exec_max_steps), key=_key("exec_max_steps"),
            help="单次执行最多走多少步。设太小会把「求和到 1000」这种正常程序判成死循环",
        )
        right.number_input(
            "事件上限", min_value=1_000, max_value=200_000, step=1_000,
            value=int(settings.exec_max_events), key=_key("exec_max_events"),
            help="回放最多记多少条。超了执行继续、只停止记录",
        )
        st.number_input(
            "HTTP 超时（秒）", min_value=1, max_value=600, step=5,
            value=int(settings.http_timeout), key=_key("http_timeout"),
            help="工作流里「HTTP 请求」节点的超时",
        )


def _text_row(name: str, label: str, current: str, hint: str) -> None:
    st.text_input(label, value=current, key=_key(name), help=hint,
                  placeholder="未填写")


def _secret_row(name: str, label: str, current: str, flag_key: str, clear_hint: str) -> None:
    """密钥输入：空着 = 不改；要清掉得勾下面那格。"""
    st.text_input(
        label, value="", type="password", key=_key(name, secret=True),
        placeholder=_mask(current) or "未配置 —— 粘贴后点保存",
        help="只写不读：这里不会回填明文。空着表示不改动，想删掉请勾下面的清除",
    )
    st.checkbox(clear_hint, key=flag_key, disabled=not current)


def _status_side(settings) -> None:
    c.section("当前生效", "来源按优先级：界面设置 > .env > 系统环境变量 > 默认值")
    rows = [
        ("文本模型", settings.llm_model or "未填"),
        ("接口地址", settings.llm_base_url or "官方默认"),
        ("读图模型", settings.vlm_model or "关闭"),
        ("步数上限", f"{settings.exec_max_steps:,}"),
    ]
    body = "".join(
        '<div style="display:flex;justify-content:space-between;gap:12px;'
        'padding:5px 0;align-items:baseline">'
        f'<span class="s2w-meta-item mute" style="white-space:nowrap">{c.esc(label)}</span>'
        f'<span style="font-size:12px;text-align:right;overflow-wrap:anywhere;'
        f'max-width:64%;line-height:1.45">{c.esc(value)}</span></div>'
        for label, value in rows
    )
    c.render_html(f'<div class="s2w-card">{body}</div>')
    st.caption(
        "配置只存在本机，不会上传。它和 .env 一样是明文 —— 别把这个仓库连同 "
        "data/settings.json 一起推到公开仓库（已在 .gitignore 里）。"
    )


def _probe_result() -> None:
    """测试连接的结果。放右栏，因为它是对"当前生效配置"的体检，不是输入项。"""
    probe = st.session_state.get("settings_probe")
    if not probe:
        return
    tone, detail = probe
    if tone == "ok":
        st.success(f"连接正常 · {detail}", icon="✅")
    else:
        st.error(f"连不上：{detail}", icon="⚠️")
