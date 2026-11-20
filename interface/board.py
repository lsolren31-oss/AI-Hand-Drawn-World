"""画板组件的 Python 侧封装（C）。

``interface/board_component/index.html`` 是一个**不经过打包工具**的自定义组件：
它直接实现 Streamlit 的 postMessage 协议（``componentReady`` / ``render`` /
``setComponentValue`` / ``setFrameHeight``），所以只有一份 HTML，不需要 npm。

之所以要自定义组件而不是 ``st.components.v1.html``：``html()`` 是**单向**的，
iframe 里画完的东西传不回 Python；``declare_component`` 才能把画好的图交回来。
"""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path
from typing import Any

import streamlit as st

from interface import theme

__all__ = ["board_available", "draw_board"]

_COMPONENT_DIR = Path(__file__).resolve().parent / "board_component"


@lru_cache(maxsize=1)
def _component() -> Any:
    """注册组件。失败时返回 ``None``（测试环境/老版本 Streamlit），页面降级提示。"""
    import streamlit.components.v1 as components  # noqa: PLC0415 - 可选依赖，延迟导入

    if not (_COMPONENT_DIR / "index.html").is_file():
        return None
    return components.declare_component("s2w_board", path=str(_COMPONENT_DIR))


def board_available() -> bool:
    return _component() is not None


def draw_board(*, key: str = "board", height: int = 660) -> dict[str, Any] | None:
    """渲染画板。返回 ``{"stamp", "title", "shapes", "links"}`` 或 ``None``。

    ``stamp`` 是画板里点「生成流程图」那一刻的时间戳 —— 页面靠它判断
    "用户又画了一张新图"，而不是每次 rerun 都把同一张图重新提交一遍。
    """
    comp = _component()
    if comp is None:
        st.warning("画板组件没有加载成功：请确认 `interface/board_component/index.html` 存在。")
        return None
    value = comp(mode=theme.current_mode(), height=height, key=key, default=None)
    return value if isinstance(value, dict) else None
