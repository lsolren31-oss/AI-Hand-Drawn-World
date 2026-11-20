"""项目存档测试（C8）。

存档是"用户唯一会心疼的东西"——识别错了可以重跑，存档丢了就是丢了。
所以这一层的三个承诺都要有测试兜着：

1. **id 一定是 ASCII 且不可穿越目录**（``../../etc/passwd`` 之类必须被拒）；
2. **坏文件不能拖垮历史列表**（一个半截 JSON 不该让整页崩）；
3. **结构不合法的草稿也能存**（画到一半的判断节点只连了一条边，照样得存下）。
"""

from __future__ import annotations

import json

import pytest

from ir import load_graph, parse_graph_soft
from storage import project_store as store


def _graph():
    return load_graph("tests/fixtures/ir/odd_even.flow.json")


# ---------------------------------------------------------------- id 与命名


def test_new_project_id_is_ascii_and_safe() -> None:
    project_id = store.new_project_id()
    assert project_id.isascii()
    assert project_id.startswith("p_")
    assert store._ID_PATTERN.match(project_id)


@pytest.mark.parametrize(
    "bad",
    ["", "../../etc/passwd", "p_2026/../../x", "中文项目", "p_20260101_000000_zzzzx"],
)
def test_path_traversal_is_rejected(bad: str, tmp_path) -> None:
    """id 直接参与拼路径，必须先白名单校验再拼（这是存档层唯一的安全边界）。"""
    with pytest.raises(ValueError, match="project_id"):
        store._path_of(bad, tmp_path)


def test_clean_name_defaults_and_truncates() -> None:
    assert store.clean_name(None) == store._DEFAULT_NAME
    assert store.clean_name("   ") == store._DEFAULT_NAME
    assert store.clean_name("  奇偶判断  ") == "奇偶判断"
    assert len(store.clean_name("长" * 200)) == store._NAME_MAX


# ---------------------------------------------------------------- 存取


def test_save_then_load_roundtrip(tmp_path) -> None:
    graph = _graph()
    project_id = store.save(graph, "奇偶判断", base=tmp_path)

    path = tmp_path / f"{project_id}.flow.json"
    assert path.is_file()

    payload = json.loads(path.read_text(encoding="utf-8"))
    assert payload["name"] == "奇偶判断"  # 文件名里的 name 要跟着用户填的走
    assert payload["edges"][2]["from"] == "cond"  # 边字段名必须是 from，不是 from_

    loaded = store.load(project_id) if False else load_graph(path)
    assert len(loaded.nodes) == len(graph.nodes)


def test_save_uses_graph_name_when_omitted(tmp_path) -> None:
    graph = _graph()
    project_id = store.save(graph, None, base=tmp_path)
    payload = store.load_soft(project_id, base=tmp_path)
    assert payload["name"] == graph.name


def test_save_indexes_two_projects_without_collision(tmp_path) -> None:
    """同一秒连存两次不能互相覆盖（这是 id 里那 4 位随机串的作用）。"""
    ids = {store.save(_graph(), f"项目{i}", base=tmp_path) for i in range(3)}
    assert len(ids) == 3
    assert len(list(tmp_path.glob("*.flow.json"))) == 3


def test_save_payload_keeps_invalid_draft(tmp_path) -> None:
    """结构不合法的草稿必须存得下 —— 用户的工作不能因为校验失败就蒸发。"""
    draft = {
        "schema_version": "1.0",
        "domain": "flowchart",
        "name": "画到一半",
        "nodes": [
            {"id": "start", "kind": "START", "label": "开始"},
            {"id": "cond", "kind": "CONDITION", "label": "判断", "params": {"expr": "n > 1"}},
        ],
        "edges": [{"from": "start", "to": "cond"}],  # 判断节点一条出边都没有
        "variables": {},
        "provenance": {"source": "manual", "confidence": 1.0, "needs_review": True},
    }
    # 先确认它确实是"不合法的"：严格解析会失败
    graph, errors = parse_graph_soft(draft)
    assert errors, "这个草稿本来就该是不合法的"

    project_id = store.save_payload(draft, "画到一半", base=tmp_path)
    restored = store.load_soft(project_id, base=tmp_path)
    assert restored["name"] == "画到一半"
    assert len(restored["nodes"]) == 2


def test_load_soft_does_not_validate(tmp_path) -> None:
    """宽松载入只保证 JSON 可读，结构问题留给页面提示。"""
    draft_id = store.save_payload({"nodes": [], "weird": True}, "随便", base=tmp_path)
    assert store.load_soft(draft_id, base=tmp_path)["weird"] is True


# ---------------------------------------------------------------- 列表


def test_list_projects_sorted_by_update_time(tmp_path) -> None:
    first = store.save(_graph(), "先存的", base=tmp_path)
    second = store.save(_graph(), "后存的", base=tmp_path)

    rows = store.list_projects(base=tmp_path)
    assert [row["id"] for row in rows] == [second, first]
    assert rows[0]["nodes"] == 6
    assert rows[0]["edges"] == 6
    assert rows[0]["updated_at"]


def test_list_projects_survives_broken_file(tmp_path) -> None:
    """一个半截 JSON 不能把整个历史列表搞崩（否则用户再也打不开任何项目）。"""
    store.save(_graph(), "好的", base=tmp_path)
    (tmp_path / "p_20260101_120000_abcd.flow.json").write_text('{"nodes": [', encoding="utf-8")
    (tmp_path / "别人的存档.flow.json").write_text("{}", encoding="utf-8")

    rows = store.list_projects(base=tmp_path)
    assert len(rows) == 1
    assert rows[0]["name"] == "好的"


def test_list_projects_on_missing_dir_returns_empty(tmp_path) -> None:
    assert store.list_projects(base=tmp_path / "not-there") == []


# ---------------------------------------------------------------- 删除


def test_delete_removes_file(tmp_path) -> None:
    project_id = store.save(_graph(), "待删", base=tmp_path)
    assert store.delete(project_id, base=tmp_path) is True
    assert store.list_projects(base=tmp_path) == []
    assert store.delete(project_id, base=tmp_path) is False  # 再删一次返回 False，不抛


def test_save_keeps_newest_first_even_within_same_tick(tmp_path) -> None:
    """同一刻连存两份，"刚存的"必须排第一。

    事故：全量跑时这条偶发失败 —— mtime 打平后退化成按 id 的随机后缀排序，
    用户会看到"我刚存的那份在第二"。`_mark_as_newest` 把 mtime 抬到最新+1ns。
    """
    ids = [store.save(_graph(), f"第{i}份", base=tmp_path) for i in range(5)]
    rows = store.list_projects(base=tmp_path)
    assert [row["id"] for row in rows] == list(reversed(ids))
