"""全局配置（A1）。

设计约束（对应协作规范"后端模块不允许在 import 时执行副作用"）：
本模块 **不在 import 阶段** 读取 .env、不创建目录、不连接任何服务。
所有取值集中在 ``get_settings()`` 内完成，进程内缓存一次。

用法::

    from config import get_settings
    s = get_settings()
    s.storage_dir          # Path
    s.llm_api_key          # str | None
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path

# 项目根目录：config.py 所在目录，不受启动时 cwd 影响
BASE_DIR: Path = Path(__file__).resolve().parent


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
    vlm_max_side: int = 1400          # 送图前把长边压到这个尺寸，省 token
    # 读图不需要长链条推理，却会被"思考模型"拖到 90~130 秒。关掉思考后同一张图
    # 1~2 秒返回（实测 kimi-k3）。模型不认这个参数时会自动去掉重试，见 vlm_reader。
    vlm_disable_thinking: bool = True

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


def _build_settings() -> Settings:
    """从 .env + 系统环境变量构建配置。"""
    # 延迟导入 dotenv：未安装时降级为纯环境变量模式，不阻塞启动
    try:
        from dotenv import load_dotenv  # noqa: PLC0415

        load_dotenv(BASE_DIR / ".env", override=False)
    except ImportError:
        pass

    return Settings(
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
        vlm_max_side=_env_int("VLM_MAX_SIDE", 1400),
        vlm_disable_thinking=_env_bool("VLM_DISABLE_THINKING", True),
        log_level=_env_str("LOG_LEVEL", "INFO").upper(),
        debug=_env_bool("DEBUG", False),
    )


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """返回全局唯一配置实例（首次调用时才读 .env）。"""
    return _build_settings()


def reload_settings() -> Settings:
    """清缓存后重新加载（改完 .env 或测试时用）。"""
    get_settings.cache_clear()
    return get_settings()
