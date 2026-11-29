"""项目存档（C8）—— `.flow.json` 的落盘、载入与历史列表。

设计约束（来自 ``docs/team/成员C.md`` 第 5.6 节）：

- 目录取 ``config.get_settings().storage_dir``（默认 ``data/projects/``，已 gitignore）。
- 文件内容就是 ``graph.to_dict()``，后缀 ``.flow.json``。
- ``project_id`` **一律 ASCII**（时间戳 + 短随机串），中文只出现在文件内部的 ``name`` 里
  —— Windows 上中文文件名会踩编码坑。

为什么不用索引文件：索引和真实文件会不同步（手动删文件、拷存档、崩溃写一半）。
文件系统本身就是唯一真相，扫描目录的代价对几十个项目完全可以接受。
"""

from __future__ import annotations

import json
import os
import re
import secrets
from datetime import datetime
from pathlib import Path
from typing import Any

from config import get_settings
from ir.flow_ir import GRAPH_SUFFIX, FlowGraph, load_graph

__all__ = [
    "delete",
    "list_projects",
    "load",
    "load_soft",
    "new_project_id",
    "root",
    "save",
    "save_payload",
]

#: project_id 的合法形状：``p_20261119_180412_9f3a``。
#: 只允许这套字符，同时防住 ``../`` 之类的路径穿越。
_ID_PATTERN = re.compile(r"^p_\d{8}_\d{6}_[0-9a-f]{4}$")

#: 项目名长度上限（只影响 JSON 内的 name 字段，不进文件名）
_NAME_MAX = 60

_DEFAULT_NAME = "未命名项目"


def root() -> Path:
    """存档根目录（不创建；写到需要时再建）。"""
    return get_settings().storage_dir


def new_project_id() -> str:
    """生成 ``p_YYYYmmdd_HHMMSS_xxxx`` 形式的 id。

    加 4 位随机串是为了同一秒内连续保存两次也不会互相覆盖。
    """
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    return f"p_{stamp}_{secrets.token_hex(2)}"


def _path_of(project_id: str, base: Path) -> Path:
    """把 project_id 映射成文件路径，**先校验再拼路径**（防路径穿越）。"""
    pid = (project_id or "").strip()
    if not _ID_PATTERN.match(pid):
        raise ValueError(f"非法的 project_id：{project_id!r}（应形如 p_20261119_180412_9f3a）")
    return base / f"{pid}{GRAPH_SUFFIX}"


def clean_name(name: str | None) -> str:
    """项目名规整：去空白、截长度、空则回落默认名。"""
    text = (name or "").strip()
    if not text:
        return _DEFAULT_NAME
    return text[:_NAME_MAX]


#: NTFS 等文件系统的时间戳刻度（100ns）。mtime 抬升必须按它取整，否则会被抹平。
_MTIME_TICK = 100


def _mark_as_newest(path: Path) -> None:
    """把刚写的存档标记成"严格最新"。

    为什么需要：``list_projects`` 按 mtime 倒序，而**同一刻连存两份时 mtime 可能打平**
    （NTFS 名义上是 100ns 精度，但杀软介入写缓存、或者某些文件系统更粗），
    一旦打平就轮到 id 里的 4 位随机后缀决定顺序 —— 用户会看到"我刚存的那份排第二"。

    做法是把 mtime 直接抬到「当前最新 + 1ns」。这个值只用于排序，
    不参与任何展示（展示用的是 ``strftime("%Y-%m-%d %H:%M")``）。
    """
    newest = 0
    for other in path.parent.glob(f"*{GRAPH_SUFFIX}"):
        if other == path:
            continue
        try:
            newest = max(newest, other.stat().st_mtime_ns)
        except OSError:
            continue  # 别的文件读不到不该影响保存
    try:
        mine = path.stat().st_mtime_ns
        if mine <= newest:
            # 必须按 100ns 取整后再加：Windows / NTFS 的 utime 会把纳秒**四舍五入**
            # 到 100ns 刻度，`newest + 1` 会被抹平回原值（踩过一次，测试照样偶发红）。
            bumped = (newest // _MTIME_TICK + 1) * _MTIME_TICK
            os.utime(path, ns=(bumped, bumped))
    except OSError:
        pass  # 抬不上去就算了，排序退化回原来的行为，保存本身不能失败


def save(graph: FlowGraph, name: str | None = None, *, base: Path | None = None) -> str:
    """保存图，返回 ``project_id``。

    ``name`` 为空时沿用图自身的 ``graph.name``；``base`` 仅供测试注入，
    正常调用不要传。**已存在同 id 时不覆盖**（id 带随机串，实际不会撞）。
    """
    base_dir = Path(base) if base is not None else root()
    base_dir.mkdir(parents=True, exist_ok=True)

    title = clean_name(name or graph.name)
    # 存档内容里的 name 同步成用户填的名字，否则历史列表和打开后的标题会对不上
    payload = dict(graph.to_dict())
    payload["name"] = title

    for _ in range(5):  # 极小概率撞 id，重试几次即可
        project_id = new_project_id()
        target = _path_of(project_id, base_dir)
        if target.exists():
            continue
        target.write_text(
            json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
            newline="\n",
        )
        _mark_as_newest(target)
        return project_id
    raise RuntimeError("无法分配 project_id，请检查存档目录权限")


def save_payload(payload: dict[str, Any], name: str | None = None, *, base: Path | None = None) -> str:
    """保存**未通过结构校验**的草稿（``save`` 的宽松版）。

    为什么需要它：用户画到一半（判断节点只连了一条出口）时
    ``FlowGraph`` 根本构造不出来，但"草稿不能丢"是硬要求
    （``docs/team/成员C.md`` 第 8 节第 3 条坑）。这里只保证 JSON 可读，
    结构问题留到下次打开时再提示。
    """
    base_dir = Path(base) if base is not None else root()
    base_dir.mkdir(parents=True, exist_ok=True)

    body = dict(payload)
    body["name"] = clean_name(name or body.get("name"))

    for _ in range(5):
        project_id = new_project_id()
        target = _path_of(project_id, base_dir)
        if target.exists():
            continue
        target.write_text(
            json.dumps(body, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
            newline="\n",
        )
        _mark_as_newest(target)
        return project_id
    raise RuntimeError("无法分配 project_id，请检查存档目录权限")


def load(project_id: str) -> FlowGraph:
    """严格载入：结构不合规抛 ``ValidationError``（存档被手改坏时就该看到这个）。"""
    return load_graph(_path_of(project_id, root()))


def load_soft(project_id: str, *, base: Path | None = None) -> dict[str, Any]:
    """宽松载入：**只返回原始 payload**，不做结构校验。

    用途：编辑器把存档读回来继续改。此时草稿可能本来就残缺
    （例如判断节点只连了一条出口），用严格解析会直接打不开。
    """
    base_dir = Path(base) if base is not None else root()
    path = _path_of(project_id, base_dir)
    return json.loads(path.read_text(encoding="utf-8"))


def list_projects(*, base: Path | None = None) -> list[dict[str, Any]]:
    """历史列表，按更新时间倒序。

    **永不抛异常**：某个存档坏掉（半截 JSON / 手改错）只跳过它，
    不能让一个坏文件把整个历史列表页搞崩。
    """
    base_dir = Path(base) if base is not None else root()
    if not base_dir.is_dir():
        return []

    rows: list[dict[str, Any]] = []
    for path in base_dir.glob(f"*{GRAPH_SUFFIX}"):
        project_id = path.name[: -len(GRAPH_SUFFIX)]
        if not _ID_PATTERN.match(project_id):
            continue  # 别人拷进来的手写存档，不认识就忽略
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
            stat = path.stat()
        except (OSError, ValueError):
            continue
        rows.append(
            {
                "id": project_id,
                "name": payload.get("name") or _DEFAULT_NAME,
                "domain": payload.get("domain") or "-",
                "nodes": len(payload.get("nodes") or []),
                "edges": len(payload.get("edges") or []),
                "confidence": ((payload.get("provenance") or {}).get("confidence")),
                "updated_at": datetime.fromtimestamp(stat.st_mtime).strftime("%Y-%m-%d %H:%M"),
                # 用纳秒而不是秒：同一秒内连存两次时秒级时间戳打平，
                # 排序会变成目录遍历顺序，"最近的项目"就不准了。
                "_mtime": stat.st_mtime_ns,
            }
        )

    rows.sort(key=lambda r: (r["_mtime"], r["id"]), reverse=True)
    for row in rows:
        row.pop("_mtime", None)
    return rows


def delete(project_id: str, *, base: Path | None = None) -> bool:
    """删除一个存档，返回是否真的删掉了。id 非法时抛 ``ValueError``。"""
    base_dir = Path(base) if base is not None else root()
    path = _path_of(project_id, base_dir)
    if not path.exists():
        return False
    path.unlink()
    return True
