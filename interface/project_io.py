"""存档打开（共用）：严格优先，坏了退回草稿通道。

为什么需要两条路：校正页允许"结构还没补齐先存一版"（判断节点只连了一条出口），
这种图 ``graph.to_dict()`` 存得下、``save_project`` 也照收，但严格 ``load_project``
会因为 S009 直接抛 ``ValidationError``。结果就是用户明明存过，打开时只看到一屏
英文校验栈——「保存为项目」变成了"保存到黑洞"。

草稿通道走 ``project_store.load_soft`` + ``parse_graph_soft``：拿回一个结构不完整
但**能进表格继续改**的 ``FlowGraph``，结构问题交给校正页右侧逐条显示。
真到连字段都不合法（``FlowGraph`` 造不出来）才报错 —— 那说明存档被手改坏了。
"""

from __future__ import annotations

from typing import Any

from pydantic import ValidationError

from ir import FlowGraph, parse_graph_soft
from storage import project_store as store

__all__ = ["OpenProjectError", "open_project"]


class OpenProjectError(Exception):
    """存档打不开。``str(exc)`` 直接展示给用户，不含栈。"""


def open_project(svc, project_id: str) -> tuple[FlowGraph, str, str]:
    """打开一份存档，返回 ``(graph, origin, note)``。

    Args:
        svc: 应用门面，只用到 ``load_project``。
        project_id: 存档 id。

    Returns:
        ``graph`` 可直接塞进会话；``origin`` 是 ``"project"``（正式）或 ``"draft"``
        （草稿）；``note`` 非空时界面应当提示用户（草稿会带结构性说明）。

    Raises:
        OpenProjectError: id 非法 / 文件丢失 / 存档坏到连字段都不合法。
    """
    try:
        return svc.load_project(project_id), "project", ""
    except ValidationError:
        pass  # 结构没补齐，是草稿，不是坏档
    except Exception as exc:  # noqa: BLE001 - id 非法 / 文件丢失都归到"打不开"
        raise OpenProjectError(f"打不开：{exc}") from exc

    try:
        payload: dict[str, Any] = store.load_soft(project_id)
    except Exception as exc:  # noqa: BLE001
        raise OpenProjectError(f"打不开：{exc}") from exc

    graph, errors = parse_graph_soft(payload)
    if graph is None:
        raise OpenProjectError(
            "这份存档连字段都不合法（类型错 / 枚举非法），表格里打不开。"
            "请删掉重存，或到 data/projects 下手工修那份 JSON。"
        )
    return (
        graph,
        "draft",
        f"这是未完成的草稿：{len(errors)} 处结构问题，右侧已列出，补齐后重新保存即可",
    )
