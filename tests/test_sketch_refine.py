"""VLM 读数 → IR payload 的类型与表达式纠正（纯数据，不需要 cv2 / 网络）。

实测坑：一张手稿里三处圆角框都写着「结束」，VLM 只把最后一处标成 END，
另两处标 PROCESS。结构补齐随后给它们各接一条出边，长出 `结束 → 结束`，
一张读得完全正确的图最后卡在 E003（END 有多条出边）。

修法是两条叠加，缺一不可 —— 所以这里两条都测：
1. ``_refine_kind`` 按文字判定 START/END；
2. ``_build_node`` 的 ``forced_kind`` 让这个判定不被 role 覆盖
   （原来只有 role 是 first/last 的圆角矩形才算起止，中间位置的落回 PROCESS）。
"""

from __future__ import annotations

import pytest

from inputs.shape_detector import DetectedShape
from inputs.sketch_adapter import (
    _build_node,
    _clean_expr,
    _declare_expr_vars,
    _reading_to_payload,
    _refine_kind,
    _repair_structure,
)
from inputs.vlm_reader import SketchEdge, SketchNode, SketchReading
from ir.flow_ir import Domain


def _reading(labels: list[str], kinds: list[str],
             edges: list[tuple[int, int, str | None]]) -> SketchReading:
    """按标签 / 类型 / 下标边造一份读数（位置由 _reading_to_payload 补默认值）。"""
    return SketchReading(
        nodes=[SketchNode(label=lb, kind=kd, confidence=0.8)
               for lb, kd in zip(labels, kinds, strict=True)],
        edges=[SketchEdge(source=a, target=b, label=lb) for a, b, lb in edges],
    )


def _shape(kind: str) -> DetectedShape:
    return DetectedShape(kind=kind, bbox=(0, 0, 80, 40), center=(40.0, 20.0),
                         confidence=0.8, contour=None)


def _kinds(payload: dict) -> list[str]:
    return [n["kind"] for n in payload["nodes"]]


# ==================== _refine_kind：只认整词 ====================


@pytest.mark.parametrize("label, expected", [
    ("结束", "END"),
    ("结束。", "END"),        # 标点要吃掉
    (" END ", "END"),        # 大小写 / 空格
    ("完成", "END"),
    ("开始", "START"),
    ("Start", "START"),
])
def test_refine_kind_reads_whole_words(label: str, expected: str) -> None:
    assert _refine_kind("PROCESS", label) == expected


@pytest.mark.parametrize("label", ["结束判断", "判断是否结束", "开始处理", ""])
def test_refine_kind_leaves_partial_matches_alone(label: str) -> None:
    """「结束判断」是个判断节点，不是终点；整词匹配才改，含字就改会把图改坏。"""
    assert _refine_kind("PROCESS", label) == "PROCESS"


def test_refine_kind_never_touches_condition() -> None:
    """判断节点的类型由形状决定，文字再怎么像起止也不改。"""
    assert _refine_kind("CONDITION", "结束") == "CONDITION"


# ==================== forced_kind：不被 role 覆盖 ====================


def test_forced_end_wins_over_middle_role() -> None:
    """这就是漏掉的那一环：中间位置的圆角矩形，文字已判定 END，不能再落回 PROCESS。"""
    node = _build_node(_shape("rounded_rect"), "结束", 3, "middle", {}, "END")
    assert node["kind"] == "END"
    assert node["params"] == {}          # END 不该带 assign


def test_without_forced_kind_middle_rounded_rect_is_process() -> None:
    """不传 forced_kind 时保持原行为：中间位置的圆角矩形只能是普通流程节点。

    参数保留原文（常量赋值），不是 ``step3 = 0``——回放页要能看出这一步是什么。
    """
    node = _build_node(_shape("rounded_rect"), "做点事", 3, "middle", {})
    assert node["kind"] == "PROCESS"
    assert node["params"] == {"assign": "step3 = '做点事'"}


# ==================== 整条链路：三处「结束」 ====================


def test_three_end_labels_do_not_chain_into_each_other() -> None:
    """三处「结束」必须都成 END，且不互相接边。

    实测原样：开始 → S=0? →(Y) 得到一个方案 → 结束 / (N) S<0? →(Y) 失败的尝试 → 结束 /
    (N) going_down(S-1) →(S-2) →(S-3) → 结束。VLM 只认最后一处 END，
    另两处被补齐成 `结束 → 结束`。
    """
    reading = _reading(
        [
            "开始", "S=0?", "得到一个方案", "结束", "S<0?", "失败的尝试", "结束",
            "going_down(S-1)", "going_down(S-2)", "going_down(S-3)", "结束",
        ],
        [
            "START", "CONDITION", "PROCESS", "PROCESS", "CONDITION", "PROCESS", "PROCESS",
            "PROCESS", "PROCESS", "PROCESS", "END",
        ],
        [
            (0, 1, None), (1, 2, "是"), (1, 4, "否"), (2, 3, None), (3, 10, None),
            (4, 5, "是"), (5, 6, None), (6, 10, None), (4, 7, "否"),
            (7, 8, None), (8, 9, None), (9, 10, None),
        ],
    )
    payload = _reading_to_payload(reading, [], Domain.FLOWCHART)
    kinds = _kinds(payload)
    labels = [n["label"] for n in payload["nodes"]]

    end_ids = [n["id"] for n in payload["nodes"] if n["kind"] == "END"]
    assert len(end_ids) == 3, (
        f"三处「结束」都该是 END，实际 {list(zip(labels, kinds, strict=True))}"
    )

    _repair_structure(payload)
    # 关键断言：END 没有任何出边，尤其是没有 `结束 → 结束`
    out_of_end = [(e["from"], e["to"]) for e in payload["edges"] if e["from"] in end_ids]
    assert out_of_end == [], f"END 被接出了边 {out_of_end}"

    # 补齐之后每个 END 仍然有入边（不然是个悬空的终点）
    for eid in end_ids:
        assert any(e["to"] == eid for e in payload["edges"]), f"{eid} 没有入边"


def test_two_start_labels_only_keep_one_entry() -> None:
    """两个「开始」只留第一个：start_node 取谁不能靠运气。"""
    reading = _reading(
        ["开始", "做事", "开始"],
        ["START", "PROCESS", "START"],
        [(0, 1, None), (1, 2, None)],
    )
    payload = _reading_to_payload(reading, [], Domain.FLOWCHART)
    starts = [n["id"] for n in payload["nodes"] if n["kind"] == "START"]
    assert starts == ["n0"]


# ==================== 表达式清理 ====================


@pytest.mark.parametrize("raw, expected", [
    ("S=0?", "S==0"),          # 手写判断最常见的写法：单个 = 必须归一成 ==
    ("S<0?", "S<0"),
    ("a = b", "a == b"),       # 原有空格保留，只改符号
    ("x >= 1", "x >= 1"),      # 已经是比较运算符的不许动
    ("x != 1", "x != 1"),
    ("x <= 1 and y = 2", "x <= 1 and y == 2"),
])
def test_clean_expr_normalizes_single_equals(raw: str, expected: str) -> None:
    """手写判断里 `S=0?` 很常见，直接当赋值会让 E005 报"未声明变量"。"""
    assert _clean_expr(raw) == expected


def test_condition_declares_variables_it_uses() -> None:
    """图上没有"声明变量"的地方，表达式里的标识符按 int 占位，否则 E005 拦死。"""
    variables: dict[str, object] = {}
    _declare_expr_vars("S == 0", variables)
    assert variables == {"S": {"type": "int", "default": 0}}


def test_condition_does_not_declare_builtins() -> None:
    variables: dict[str, object] = {}
    _declare_expr_vars("len(items) > 0 and flag", variables)
    assert "len" not in variables
    assert set(variables) == {"items", "flag"}
