"""全局配置（A1）。

设计约束（对应协作规范"后端模块不允许在 import 时执行副作用"）：
本模块 **不在 import 阶段** 读取 .env、不创建目录、不连接任何服务。
所有取值集中在 ``get_settings()`` 内完成，进程内缓存一次。

用法::

    from config import get_settings
    s = get_settings()
    s.storage_dir          # Path
    s.llm_api_key          # str | None

**三个来源，优先级从高到低**：``data/settings.json``（界面「设置」页写的）
> ``.env`` > 系统环境变量 > 本文件里的默认值。界面排最前是因为设置页保存完
就得立刻生效 —— 否则用户改完还得回头手改 .env，那个页面等于白做。
"""

from __future__ import annotations

import json
import os
from collections.abc import Mapping
from dataclasses import dataclass, field, fields, replace
from functools import lru_cache
from pathlib import Path
from typing import Any

# 项目根目录：config.py 所在目录，不受启动时 cwd 影响
BASE_DIR: Path = Path(__file__).resolve().parent

#: 界面「设置」页能改的字段白名单。
#: 只认这一组，其它键写了也不生效 —— 让配置文件能改任意属性，等于给它开了
#: "给 storage_dir 指到别处"这种口子，而那个值背后是文件读写。
OVERRIDABLE_FIELDS: frozenset[str] = frozenset({
    "llm_api_key",
    "llm_base_url",
    "llm_model",
    "llm_timeout",
    "llm_temperature",
    "vlm_api_key",
    "vlm_base_url",
    "vlm_model",
    "vlm_max_side",
    # 读图策略（fast / accurate）与送图分辨率是"这次要快还是要准"的开关，
    # 属于用户现场该能改的东西；放进白名单后设置页保存即可生效。
    "sketch_read_mode",
    "exec_max_steps",
    "exec_max_events",
    "http_timeout",
})


def overrides_path() -> Path:
    """界面设置落盘的位置（``data/settings.json``，已 gitignore）。"""
    return BASE_DIR / "data" / "settings.json"


def read_overrides(path: Path | None = None) -> dict[str, Any]:
    """读界面设置。文件缺失、JSON 坏了、类型不对都当"没设置过"，不抛异常。

    为什么不报错：一个写坏的小文件不该让整个应用起不来 —— 顶多是这次用的
    还是 .env 里的值，设置页上能看到"来源：默认"。
    """
    target = path or overrides_path()
    try:
        data = json.loads(target.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    if not isinstance(data, dict):
        return {}
    return {key: value for key, value in data.items() if key in OVERRIDABLE_FIELDS}


def write_overrides(patch: Mapping[str, Any], *, path: Path | None = None) -> Path:
    """把改动合并进设置文件，并让 ``get_settings()`` 立刻生效。

    值为空字符串 / ``None`` 表示**删掉这一项**（回退到 .env），不是"写成空值" ——
    "把 key 清空"和"把 key 设为空串"对调用方是一回事，对配置文件不是：
    留着空串会让来源显示成"界面设置"，排查时误导人。
    """
    target = path or overrides_path()
    merged = read_overrides(target)
    for key, value in patch.items():
        if key not in OVERRIDABLE_FIELDS:
            continue
        if value is None or (isinstance(value, str) and not value.strip()):
            merged.pop(key, None)
        else:
            merged[key] = value

    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(merged, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    tmp.replace(target)          # 先写临时文件再改名：写一半断电不会留下半个 JSON
    reload_settings()
    return target


def clear_overrides(*, path: Path | None = None) -> bool:
    """删掉整个设置文件（设置页的「恢复默认」）。返回是否真的删掉了东西。"""
    target = path or overrides_path()
    try:
        target.unlink()
    except FileNotFoundError:
        return False
    finally:
        reload_settings()
    return True


def _env_str(key: str, default: str = "") -> str:
    """读环境变量并去除首尾空白。"""
    return (os.getenv(key) or default).strip()


def _env_int(key: str, default: int) -> int:
    """读整型环境变量，非法值回落到默认值而不抛异常。"""
    raw = _env_str(key)
    if not raw:
        return default
    try:
        return int(raw)
    except ValueError:
        return default


def _env_bool(key: str, default: bool = False) -> bool:
    """读布尔环境变量，接受 1/true/yes/on（大小写不敏感）。"""
    raw = _env_str(key).lower()
    if not raw:
        return default
    return raw in {"1", "true", "yes", "on", "y"}


def _env_list(key: str, default: list[str] | None = None) -> list[str]:
    """读逗号分隔的字符串列表。"""
    raw = _env_str(key)
    if not raw:
        return list(default or [])
    return [item.strip() for item in raw.split(",") if item.strip()]


@dataclass(frozen=True)
class Settings:
    """一次性构建、不可变的运行期配置快照。"""

    # ---------- 路径 ----------
    base_dir: Path = BASE_DIR
    storage_dir: Path = BASE_DIR / "data" / "projects"   # 项目存档（C8）
    assets_dir: Path = BASE_DIR / "assets" / "examples"  # 案例素材（C9）
    prompts_dir: Path = BASE_DIR / "llm" / "prompts"     # few-shot 提示词（B2）
    logs_dir: Path = BASE_DIR / "logs"

    # ---------- 执行引擎（A4/A5） ----------
    #: 步数配额：**不是"死循环判定阈值"**，而是"最多允许走多少步"。
    #: 原来是 1000，结果"求和 1..1000"这种完全正确的程序直接被判成死循环
    #: （3 个节点 × 1000 轮 ≈ 3000 步）。默认给到 10 万：正常演示程序够用，
    #: 真正的死循环也只会跑 10 万步（约 1.5 秒）就停。
    exec_max_steps: int = 100_000
    #: 事件流上限：回放页没人会一步步看十万条，而每条都带变量快照。
    #: 超限后**执行继续**、只停止记录（``ExecutionResult.events_truncated=True``）。
    exec_max_events: int = 20_000
    exec_default_timeout: int = 60    # 单节点默认超时（秒）

    # ---------- 工具适配器（A7） ----------
    http_timeout: int = 30
    http_allowed_hosts: list[str] = field(default_factory=list)  # 空 = 不限制（开发态）

    # ---------- LLM（B1） ----------
    llm_api_key: str = ""
    llm_base_url: str = ""
    llm_model: str = "gpt-4o-mini"
    llm_timeout: int = 60
    llm_max_retries: int = 1          # B3 要求：失败自动重试 1 次
    llm_temperature: float = 0.0

    # ---------- VLM（手绘读图，可选通道） ----------
    # 不配 key 时整条 VLM 通道静默关闭，手绘链路仍走原有 CV 路径，CI 不受影响。
    vlm_api_key: str = ""
    vlm_base_url: str = ""            # 空 = 按 model 前缀猜服务商默认地址
    vlm_model: str = ""               # 例如 deepseek-flash / qwen-vl-plus
    vlm_timeout: int = 180            # 多模态单次调用较慢，比文本 LLM 放宽
    # 送图前把长边压到这个尺寸。**别为了省 token 往下调**：手写字是"几十个
    # 20px 的字挤在一张图上"，压到 1400 时手机上拍的白板照片会被压掉一半笔画，
    # 读出来的字就开始错一两个（实测「登录」→「登院」）。1800 是"字还清楚、
    # 单次请求仍在 20 秒内"的折中；要极致准确就把原图直接给模型（设 0 = 不缩放）。
    vlm_max_side: int = 1800
    # 读图不需要长链条推理，却会被"思考模型"拖到 90~130 秒。关掉思考后同一张图
    # 1~2 秒返回（实测 kimi-k3）。模型不认这个参数时会自动去掉重试，见 vlm_reader。
    vlm_disable_thinking: bool = True

    # ---------- 读图通道偏好（B19） ----------
    # accurate（默认）：跳过 OCR 的文字结论，整张图交给 VLM 读结构与文字，几十秒，
    #   基本一个字不差；位置仍由 OCR / CV 提供（VLM 的坐标不可信）。
    # fast：本地 CV + OCR，十几秒出结果。低分辨率图（长边 <1000px）里
    #   10px 高的中文字会被读错一两个字（实测「注册」→「注题」、「登录」→
    #   「登院」），而且**读错时的置信度照样是 0.94**，事后分不出来。
    # 默认改成 accurate：用户反馈"读出来的内容正确率不高"，而准的那条路一直是
    # 有的、只是排在 CV 失败之后才走。没配 VLM 时 accurate 会自动回落 fast，
    # 所以离线/无 key 环境的行为不变。
    sketch_read_mode: str = "accurate"

    # ---------- 其它 ----------
    log_level: str = "INFO"
    debug: bool = False

    # ---- 便捷属性 ----
    @property
    def llm_ready(self) -> bool:
        """是否具备调用 LLM 的最低条件（有 key）。"""
        return bool(self.llm_api_key)

    @property
    def vlm_ready(self) -> bool:
        """是否具备调用 VLM 的最低条件（key 与模型名都填了）。"""
        return bool(self.vlm_api_key and self.vlm_model)

    def ensure_dirs(self) -> None:
        """按需创建运行期目录；仅在显式调用时执行，不在 import 阶段跑。"""
        for path in (self.storage_dir, self.assets_dir, self.prompts_dir, self.logs_dir):
            path.mkdir(parents=True, exist_ok=True)


def _coerce(raw: Any, like: Any) -> Any:
    """把 JSON 里的值按"当前值的类型"转一下（JSON 只有 str/int/float/bool）。"""
    if isinstance(like, bool):
        return str(raw).strip().lower() in {"1", "true", "yes", "on", "y"}
    if isinstance(like, int):
        return int(raw)
    if isinstance(like, float):
        return float(raw)
    return str(raw).strip()


def _apply_overrides(base: Settings, over: Mapping[str, Any]) -> Settings:
    """把界面设置叠在 .env / 环境变量之上。类型不对的项直接跳过。"""
    if not over:
        return base
    changes: dict[str, Any] = {}
    for item in fields(base):
        if item.name not in over:
            continue
        try:
            changes[item.name] = _coerce(over[item.name], getattr(base, item.name))
        except (TypeError, ValueError):
            continue
    return replace(base, **changes) if changes else base


def _build_settings() -> Settings:
    """从 .env + 系统环境变量构建配置，再用界面设置覆盖。

    优先级：``data/settings.json`` > .env > 系统环境变量 > 代码里的默认值。
    界面排在 .env 前面，理由很实在：设置页保存完要**立刻生效**，
    否则用户改完还得去手动编辑 .env 才能生效，那这个页面就没意义了。
    """
    # 延迟导入 dotenv：未安装时降级为纯环境变量模式，不阻塞启动
    try:
        from dotenv import load_dotenv  # noqa: PLC0415

        load_dotenv(BASE_DIR / ".env", override=False)
    except ImportError:
        pass

    base = Settings(
        storage_dir=Path(_env_str("STORAGE_DIR", str(BASE_DIR / "data" / "projects"))),
        assets_dir=Path(_env_str("ASSETS_DIR", str(BASE_DIR / "assets" / "examples"))),
        prompts_dir=Path(_env_str("PROMPTS_DIR", str(BASE_DIR / "llm" / "prompts"))),
        logs_dir=Path(_env_str("LOGS_DIR", str(BASE_DIR / "logs"))),
        exec_max_steps=_env_int("EXEC_MAX_STEPS", 100_000),
        exec_max_events=_env_int("EXEC_MAX_EVENTS", 20_000),
        exec_default_timeout=_env_int("EXEC_DEFAULT_TIMEOUT", 60),
        http_timeout=_env_int("HTTP_TIMEOUT", 30),
        http_allowed_hosts=_env_list("HTTP_ALLOWED_HOSTS"),
        llm_api_key=_env_str("LLM_API_KEY") or _env_str("OPENAI_API_KEY"),
        llm_base_url=_env_str("LLM_BASE_URL") or _env_str("OPENAI_BASE_URL"),
        llm_model=_env_str("LLM_MODEL", "gpt-4o-mini"),
        llm_timeout=_env_int("LLM_TIMEOUT", 60),
        llm_max_retries=_env_int("LLM_MAX_RETRIES", 1),
        vlm_api_key=_env_str("VLM_API_KEY") or _env_str("DASHSCOPE_API_KEY"),
        vlm_base_url=_env_str("VLM_BASE_URL"),
        vlm_model=_env_str("VLM_MODEL"),
        vlm_timeout=_env_int("VLM_TIMEOUT", 180),
        vlm_max_side=_env_int("VLM_MAX_SIDE", 1800),
        vlm_disable_thinking=_env_bool("VLM_DISABLE_THINKING", True),
        sketch_read_mode=_env_str("SKETCH_READ_MODE", "accurate").strip().lower(),
        log_level=_env_str("LOG_LEVEL", "INFO").upper(),
        debug=_env_bool("DEBUG", False),
    )
    return _apply_overrides(base, read_overrides())


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """返回全局唯一配置实例（首次调用时才读 .env）。"""
    return _build_settings()


def reload_settings() -> Settings:
    """清缓存后重新加载（改完 .env 或测试时用）。"""
    get_settings.cache_clear()
    return get_settings()
