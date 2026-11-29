"""AI 模板设计师：默认做新模板；库内选型作为手动备选保留。"""

from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path

import pytest

from config import Settings
from diagram.spec import load
from inputs import roadmap_director as director
from inputs.roadmap_templates import load_template

_NO_KEY = Settings()

_SPEC = {
    "title": "双轴图",
    "columns": [{"title": "维度一", "accent": "blue"}],
    "rows": [{"title": "阶段一", "cells": [{"paragraphs": ["占位"]}]}],
}


def _isolate_catalog(monkeypatch, tmp_path) -> None:
    monkeypatch.setattr(director, "_CATALOG", tmp_path / "catalog.json")
    monkeypatch.setattr(director, "_GENERATED", tmp_path / "generated")
    monkeypatch.setattr(director, "_ROOT", tmp_path)
    monkeypatch.setattr(director, "_PROJECT", tmp_path)
    (tmp_path / "catalog.json").write_text("[]", encoding="utf-8")


def _fake_llm(monkeypatch, payload) -> None:
    """让「调模型」确定性地返回指定对象（含 None / 字符串这类脏输出）。"""
    monkeypatch.setattr(
        "llm.client.LLMClient",
        lambda settings: type(
            "C", (), {"chat_json": lambda self, messages, schema: payload}
        )(),
    )


def _generated_files(tmp_path: Path) -> list[Path]:
    folder = tmp_path / "generated"
    return sorted(folder.glob("*.roadmap.json")) if folder.exists() else []


def _catalog(tmp_path: Path) -> list[dict]:
    return json.loads((tmp_path / "catalog.json").read_text(encoding="utf-8"))


def test_fallback_picks_a_template_by_keywords() -> None:
    """没模型时不能白屏：按关键词借一套现成骨架，并如实说明。"""
    cases = {
        "比较两种方案的优劣": "compare_vs",
        "诊断流程：是否异常再分流": "branch_decision",
        "多通路信号机制": "matrix_mechanism",
        "逐步筛选并留下证据": "evidence_chain",
    }
    for text, expected in cases.items():
        choice = director.choose(text=text, settings=_NO_KEY)
        assert choice.template_id == expected
        assert "关键词" in choice.reason
        assert not choice.created_new


def test_generate_creates_a_new_template_and_registers_it(monkeypatch, tmp_path) -> None:
    """默认路径：模型给出骨架 → 落盘 → 登记 → 返回，不是从库里挑。"""
    _isolate_catalog(monkeypatch, tmp_path)

    class _FakeClient:
        def __init__(self, settings):  # noqa: ANN001
            pass

        def chat_json(self, messages, schema):  # noqa: ANN001, ANN201
            return {"reason": "为双轴结构设计的单列模板", "spec": _SPEC}

    monkeypatch.setattr("llm.client.LLMClient", _FakeClient)
    choice = director.generate(text="双轴结构", settings=Settings(llm_api_key="k"))

    assert choice.created_new
    assert choice.template_id.startswith("ai_")
    assert choice.template.title == "双轴图"
    assert "双轴" in choice.reason
    assert (tmp_path / "generated" / f"{choice.template_id}.roadmap.json").exists()
    registered = json.loads((tmp_path / "catalog.json").read_text(encoding="utf-8"))
    assert [item["id"] for item in registered] == [choice.template_id]


def test_generate_accepts_a_bare_spec(monkeypatch, tmp_path) -> None:
    """模型直接给整份 spec（没套 spec 字段）也要接受。"""
    _isolate_catalog(monkeypatch, tmp_path)
    monkeypatch.setattr(
        "llm.client.LLMClient",
        lambda settings: type("C", (), {"chat_json": lambda self, m, s: {"reason": "直接给", **_SPEC}})(),
    )
    choice = director.generate(text="步骤", settings=Settings(llm_api_key="k"))
    assert choice.created_new and choice.template.title == "双轴图"


def test_vlm_generate_uses_the_draft(monkeypatch, tmp_path) -> None:
    """传图片时走视觉模型做模板，且结果同样落盘登记。"""
    _isolate_catalog(monkeypatch, tmp_path)
    monkeypatch.setattr(
        "inputs.vlm_reader.ask_json",
        lambda system, user_text, image_url, conf: {"reason": "按草稿设计了卡片图", "spec": _SPEC},
    )
    choice = director.generate(
        image_url="data:image/png;base64,AA==",
        settings=Settings(vlm_api_key="k", vlm_model="demo", vlm_base_url="https://example.com/v1"),
    )
    assert choice.created_new
    assert "草稿" in choice.reason


def test_manual_select_mode_still_works(monkeypatch) -> None:
    """手动指定"从库里选"时保留旧行为，不新建模板。"""
    class _FakeClient:
        def __init__(self, settings):  # noqa: ANN001
            pass

        def chat_json(self, messages, schema):  # noqa: ANN001, ANN201
            return {"template_id": "branch_decision", "reason": "有分流判断", "spec": None}

    monkeypatch.setattr("llm.client.LLMClient", _FakeClient)
    choice = director.choose(
        text="先判断再处理", settings=Settings(llm_api_key="k"), mode="select"
    )
    assert choice.template_id == "branch_decision"
    assert choice.template.style == load_template("branch_decision").style
    assert not choice.created_new


# ---------------------------------------------------------------- 失败边界


@pytest.mark.parametrize(
    "bad_spec",
    [
        {"reason": "没有 spec"},
        {"reason": "标题丢了", "spec": {"columns": [{"title": "列"}]}},
        {"reason": "外观不认识", "spec": {**_SPEC, "style": "不存在的模板"}},
        {"reason": "一行全空", "spec": {
            "title": "空行",
            "columns": [{"title": "列"}],
            "rows": [{"title": "空", "cells": [None]}],
        }},
    ],
)
def test_invalid_spec_falls_back_without_dirty_files(
    monkeypatch, tmp_path, bad_spec
) -> None:
    """模型给的骨架不合法时退回现有模板，绝不写半个模板/登记表。"""
    _isolate_catalog(monkeypatch, tmp_path)
    _fake_llm(monkeypatch, bad_spec)

    choice = director.generate(text="流程", settings=Settings(llm_api_key="k"))

    assert not choice.created_new
    assert _generated_files(tmp_path) == []
    assert _catalog(tmp_path) == [], "非法 spec 不能污染 catalog"


def test_oversized_spec_is_clamped_instead_of_discarded(monkeypatch, tmp_path) -> None:
    """真模型实测会给 5 列：砍到 4 列保住它的结构设计，而不是退回通用模板。"""
    _isolate_catalog(monkeypatch, tmp_path)
    spec = {
        "title": "五通道机制",
        "columns": [{"title": f"通道{i}", "accent": "blue"} for i in range(5)],
        "rows": [
            {"title": "第一行", "cells": [{"paragraphs": ["占位"]}] * 5},
            {"title": "第二行", "cells": [{"paragraphs": ["占位"]}]},
        ],
    }
    _fake_llm(monkeypatch, {"reason": "多通路", "spec": spec})

    choice = director.generate(text="多通路", settings=Settings(llm_api_key="k"))

    assert choice.created_new
    assert len(choice.template.columns) == 4
    assert all(len(row.cells) == 4 for row in choice.template.rows)
    assert "收敛到 4" in choice.reason


def test_dirty_note_shapes_are_repaired(monkeypatch, tmp_path) -> None:
    """真模型会把参数框写成字符串、空数组，或塞在格子里：都要能救回来。"""
    _isolate_catalog(monkeypatch, tmp_path)
    spec = {
        "title": "带参数框",
        "columns": [{"title": "步骤"}, {"title": "验证"}],
        "rows": [
            {"title": "第一步", "note": "5000 rpm 离心 10 min", "cells": [
                {"paragraphs": ["占位"]}, {"paragraphs": ["占位"]},
            ]},
            {"title": "第二步", "note": {"title": "参数", "items": []}, "cells": [
                {"paragraphs": ["占位"], "note": "37℃ 摇培"},
                {"paragraphs": ["占位"], "note": {"items": ["16 h"]}},
            ]},
        ],
    }
    _fake_llm(monkeypatch, {"reason": "带参数", "spec": spec})

    choice = director.generate(text="流程", settings=Settings(llm_api_key="k"))

    assert choice.created_new
    assert choice.template.rows[0].note.items == ["5000 rpm 离心 10 min"]
    assert choice.template.rows[1].note.items == ["37℃ 摇培", "16 h"]


@pytest.mark.parametrize("payload", [None, [], "我拒绝回答", {"reason": "只有理由"}])
def test_garbage_model_output_falls_back(monkeypatch, tmp_path, payload) -> None:
    """模型返回 null / 数组 / 解释文字时按兜底走，不能炸在 .get() 上。"""
    _isolate_catalog(monkeypatch, tmp_path)
    _fake_llm(monkeypatch, payload)

    choice = director.generate(text="步骤", settings=Settings(llm_api_key="k"))

    assert not choice.created_new
    assert choice.template_id
    assert _generated_files(tmp_path) == []
    assert _catalog(tmp_path) == []


@pytest.mark.parametrize(
    ("payload", "expected"),
    [
        ({"spec": {"title": "缺列"}}, "骨架不合法"),
        (RuntimeError("网络断了"), "没调通"),
    ],
)
def test_fallback_reason_names_the_actual_failure(
    monkeypatch, tmp_path, payload, expected
) -> None:
    """横幅要说清是调用失败还是输出不合法，不能一律说"无模型可用"。"""
    _isolate_catalog(monkeypatch, tmp_path)
    if isinstance(payload, Exception):
        def _chat(self, messages, schema):  # noqa: ANN001, ANN201
            raise payload

        monkeypatch.setattr(
            "llm.client.LLMClient",
            lambda settings: type("C", (), {"chat_json": _chat})(),
        )
    else:
        _fake_llm(monkeypatch, payload)

    choice = director.generate(text="流程", settings=Settings(llm_api_key="k"))
    assert expected in choice.reason
    assert "没配置模型" not in choice.reason


def test_select_mode_survives_garbage_output(monkeypatch) -> None:
    """手动选型走同一条兜底：脏输出不该让页面报错。"""
    _fake_llm(monkeypatch, None)
    choice = director.choose(
        text="先判断再处理", settings=Settings(llm_api_key="k"), mode="select"
    )
    assert not choice.created_new
    assert choice.template.title


def test_corrupt_catalog_is_never_overwritten(monkeypatch, tmp_path) -> None:
    """登记表坏 JSON 时宁可兜底，也不能静默清空用户所有模板。"""
    _isolate_catalog(monkeypatch, tmp_path)
    broken = '{"不是": "数组"'
    (tmp_path / "catalog.json").write_text(broken, encoding="utf-8")
    _fake_llm(monkeypatch, {"reason": "合法", "spec": _SPEC})

    choice = director.generate(text="流程", settings=Settings(llm_api_key="k"))

    assert not choice.created_new
    assert (tmp_path / "catalog.json").read_text(encoding="utf-8") == broken
    assert _generated_files(tmp_path) == []


def test_ids_do_not_collide_in_the_same_second(monkeypatch, tmp_path) -> None:
    """同一秒连续生成两套模板：uuid 后缀保证后者不覆盖前者。"""
    _isolate_catalog(monkeypatch, tmp_path)

    class _FrozenClock:
        @staticmethod
        def now():
            return datetime(2026, 1, 1, 0, 0, 0)

    monkeypatch.setattr(director, "datetime", _FrozenClock)
    _fake_llm(monkeypatch, {"reason": "同秒", "spec": _SPEC})

    first = director.generate(text="a", settings=Settings(llm_api_key="k"))
    second = director.generate(text="b", settings=Settings(llm_api_key="k"))

    assert first.template_id != second.template_id
    assert len(_generated_files(tmp_path)) == 2
    assert {item["id"] for item in _catalog(tmp_path)} == {
        first.template_id, second.template_id
    }


def test_generate_localizes_image_paths(monkeypatch, tmp_path) -> None:
    """模型写的 assets/xxx.png 要搬进生成模板目录，重载后图还在。"""
    _isolate_catalog(monkeypatch, tmp_path)
    source = tmp_path / "assets" / "figure.png"
    source.parent.mkdir(parents=True, exist_ok=True)
    source.write_bytes(
        (Path(__file__).resolve().parent.parent / "data" / "examples" / "assets" / "gel.png")
        .read_bytes()
    )
    spec = {
        "title": "带图模板",
        "columns": [{"title": "列"}],
        "rows": [{
            "title": "阶段",
            "cells": [{"paragraphs": ["占位"], "image": {"path": "assets/figure.png"}}],
        }],
    }
    _fake_llm(monkeypatch, {"reason": "按草稿", "spec": spec})

    choice = director.generate(text="草稿", settings=Settings(llm_api_key="k"))

    assert choice.created_new
    assets = list((tmp_path / "generated" / "assets").glob("*figure.png"))
    assert len(assets) == 1
    assert assets[0].name.startswith(f"{choice.template_id}_"), "图片要带模板 id，防止互相覆盖"
    saved = _generated_files(tmp_path)[0]
    assert json.loads(saved.read_text(encoding="utf-8"))["rows"][0]["cells"][0]["image"]["path"] == f"assets/{assets[0].name}"
    assert load(saved).rows[0].cells[0].image is not None, "存盘稿必须能按 generated/ 读回去"


def test_two_templates_do_not_overwrite_each_others_image(monkeypatch, tmp_path) -> None:
    """同名贴图生成两次：两份都要留着，后一次不能改掉前一张模板的图。"""
    _isolate_catalog(monkeypatch, tmp_path)
    source = tmp_path / "assets" / "figure.png"
    source.parent.mkdir(parents=True, exist_ok=True)
    source.write_bytes(b"first")
    spec = {
        "title": "带图模板",
        "columns": [{"title": "列"}],
        "rows": [{"title": "阶段", "cells": [{
            "paragraphs": ["占位"], "image": {"path": "assets/figure.png"}
        }]}],
    }
    _fake_llm(monkeypatch, {"reason": "重名", "spec": spec})

    first = director.generate(text="a", settings=Settings(llm_api_key="k"))
    source.write_bytes(b"second")
    second = director.generate(text="b", settings=Settings(llm_api_key="k"))

    assert first.template_id != second.template_id
    assert len(list((tmp_path / "generated" / "assets").glob("*figure.png"))) == 2
    first_path = first.template.rows[0].cells[0].image.path
    second_path = second.template.rows[0].cells[0].image.path
    assert first_path != second_path
    assert (tmp_path / "generated" / first_path).read_bytes() == b"first"
    assert (tmp_path / "generated" / second_path).read_bytes() == b"second"


def test_catalog_write_failure_leaves_no_orphan(monkeypatch, tmp_path) -> None:
    """登记失败时撤销已写的模板文件，不留下 catalog 查不到的孤儿。"""
    _isolate_catalog(monkeypatch, tmp_path)
    _fake_llm(monkeypatch, {"reason": "合法", "spec": _SPEC})
    atomic = director._atomic_write

    def _boom(path, text):
        if path.name == "catalog.json":
            raise OSError("磁盘满了")
        return atomic(path, text)

    monkeypatch.setattr(director, "_atomic_write", _boom)

    choice = director.generate(text="流程", settings=Settings(llm_api_key="k"))

    assert not choice.created_new
    assert _generated_files(tmp_path) == []


def test_generated_template_names_stay_distinct(monkeypatch, tmp_path) -> None:
    """同一套骨架连做两次：两个模板的名字也不能撞。

    真实事故：真实模型冒烟两次给出同一个标题，catalog 里出现两项
    「多泳道条带对照分析模板」——下拉里看起来一模一样，测试也挂。
    """
    _isolate_catalog(monkeypatch, tmp_path)
    spec = {"title": "多泳道条带对照分析模板", **{k: v for k, v in _SPEC.items() if k != "title"}}
    _fake_llm(monkeypatch, {"reason": "同名", "spec": spec})

    first = director.generate(text="草稿一", settings=Settings(llm_api_key="k"))
    second = director.generate(text="草稿二", settings=Settings(llm_api_key="k"))

    names = [item["name"] for item in _catalog(tmp_path)]
    assert len(names) == len(set(names)), names
    assert first.name != second.name, "两次生成的返回名也要区分开"
    assert names[0] == first.name
    assert names[1] == second.name
    assert names[1].startswith("多泳道条带对照"), names[1]
    assert "~2" in names[1], names[1]
