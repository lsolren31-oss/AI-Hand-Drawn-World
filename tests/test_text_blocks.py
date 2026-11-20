"""文字块 → 节点种子（inputs/text_blocks.py）的单元测试。

全部是纯逻辑，不需要 paddle / cv2：OCR 结果用构造的 TextRegion 喂进去。
真实模型路径由 test_parser.py 的 RUN_OCR_TESTS=1 用例覆盖。
"""

from __future__ import annotations

import pytest


def _region(text: str, bbox: tuple[int, int, int, int], score: float = 0.9):
    from inputs.text_recognizer import TextRegion

    return TextRegion(text=text, score=score, bbox=bbox)


def test_split_regions_drops_branch_labels_and_noise():
    from inputs.text_blocks import split_regions

    regions = [
        _region("拍照", (100, 200, 60, 30)),
        _region("是", (300, 250, 20, 20)),
        _region("否", (400, 250, 20, 20)),
        _region("↓", (150, 100, 12, 30)),      # 箭头噪声
        _region("·", (10, 10, 4, 4)),           # 太小
        _region("是否登录", (500, 300, 80, 30)),
    ]
    nodes, labels = split_regions(regions)
    assert [n.text for n in nodes] == ["拍照", "是否登录"]
    # "是否登录" 含"是否"但是节点，不能当分支标签；只有整条等于 是/否 才算
    assert [lb.text for lb in labels] == ["是", "否"]


def test_merge_multiline_merges_two_line_label():
    from inputs.text_blocks import merge_multiline, split_regions

    nodes, _ = split_regions([
        _region("背景", (110, 96, 40, 26)),
        _region("可触摸", (108, 126, 88, 30)),   # 紧接下一行、左对齐
        _region("拍照", (100, 220, 60, 30)),     # 隔得很远，不该被并进来
    ])
    merged = merge_multiline(nodes)
    assert [s.text for s in merged] == ["背景可触摸", "拍照"]
    assert merged[0].bbox[1] == 96 and merged[0].bbox[3] > 26  # 高度覆盖两行


def test_merge_multiline_does_not_chain_a_column():
    """回归：曾把「是否登录 / 是 / 拍照颗」整列粘成一个节点，直接少两个节点。"""
    from inputs.text_blocks import merge_multiline, split_regions

    nodes, _ = split_regions([
        _region("是否登录", (108, 315, 84, 42)),
        _region("拍照颗", (114, 409, 106, 64)),  # 间隙 52px，远超 0.45×42
    ])
    merged = merge_multiline(nodes)
    assert [s.text for s in merged] == ["是否登录", "拍照颗"]


def test_kind_from_text():
    from inputs.text_blocks import kind_from_text

    assert kind_from_text("开始") == "rounded_rect"
    assert kind_from_text("结束") == "rounded_rect"
    assert kind_from_text("是否登录") == "diamond"
    assert kind_from_text("审批通过？") == "diamond"
    assert kind_from_text("拍照") == "rectangle"


def test_to_shapes_pads_and_clamps():
    from inputs.text_blocks import to_shapes

    regions = [
        _region("提交", (5, 5, 40, 20)),
        _region("结束", (700, 530, 40, 20)),  # 右下越界 23px / 3px
    ]
    shapes, labels = to_shapes(regions, image_shape=(547, 717))
    assert len(shapes) == 2 and labels == []
    first = shapes[0]
    # 左上角被裁到 0，不能出现负坐标
    assert first.bbox[0] == 0 and first.bbox[1] == 0
    # 右下越界也要裁进图内
    x, y, w, h = shapes[1].bbox
    assert x + w <= 717 and y + h <= 547
    # OCR 通道没有轮廓证据，置信度必须压低，且轮廓非空（供连线检测挖空）
    assert all(s.confidence <= 0.3 for s in shapes)
    assert all(s.contour is not None for s in shapes)


def test_merge_with_shapes_keeps_real_contour():
    from inputs.shape_detector import DetectedShape
    from inputs.text_blocks import merge_with_shapes, to_shapes

    real = DetectedShape(kind="rectangle", bbox=(100, 100, 80, 50),
                         center=(140.0, 125.0), confidence=0.9, contour=None)
    text_shapes, _ = to_shapes([
        _region("拍照", (110, 110, 50, 25)),   # 与真实框重叠 → 丢弃
        _region("登录", (400, 300, 50, 25)),   # 独立位置 → 补入
    ], image_shape=(547, 717))
    merged, added = merge_with_shapes([real], text_shapes)
    assert added == 1
    assert len(merged) == 2
    assert merged[0] is real  # 真实轮廓保留在前，索引不变


def test_page_regions_parses_both_generations():
    np = pytest.importorskip("numpy")
    from inputs.text_recognizer import TextRecognizer

    # 3.x：dict 式 OCRResult，带 dt_polys
    page_v3 = {
        "rec_texts": ["拍照", "↓"],
        "rec_scores": [0.98, 0.9],
        "dt_polys": [np.array([[10, 20], [60, 20], [60, 50], [10, 50]]),
                     np.array([[70, 20], [82, 20], [82, 50], [70, 50]])],
    }
    regions = TextRecognizer._page_regions(page_v3)
    assert [(r.text, r.bbox) for r in regions] == [("拍照", (10, 20, 50, 30))]

    # 2.x：[[box, (text, score)], ...]
    page_v2 = [[[[10, 20], [60, 20], [60, 50], [10, 50]], ("登录", 0.95)]]
    regions = TextRecognizer._page_regions(page_v2)
    assert [(r.text, r.bbox) for r in regions] == [("登录", (10, 20, 50, 30))]


def test_page_regions_rejects_unknown_structure():
    """认不出的返回结构必须报错，不能静默返回空——这正是 2.x/3.x 迁移期的坑。"""
    from inputs.text_recognizer import OCRError, TextRecognizer

    with pytest.raises(OCRError):
        TextRecognizer._page_regions({"blocks": []})


def test_repair_structure_reports_fabricated_count():
    """补齐必须自报"编了几条边"，并给这些边打 inferred 标记。"""
    from inputs.sketch_adapter import _repair_structure

    # 两个孤立节点、零连线 → 补齐要造 START/END + 串链
    payload = {
        "nodes": [
            {"id": "n0", "kind": "PROCESS", "label": "a", "params": {}},
            {"id": "n1", "kind": "PROCESS", "label": "b", "params": {}},
        ],
        "edges": [],
    }
    assert _repair_structure(payload) > 0
    # 补出来的边必须能被前端识别出来（否则用户看到的"连线"都是假的却无从分辨）
    assert all(edge.get("inferred") is True for edge in payload["edges"])


def test_repair_structure_keeps_real_edges_unmarked():
    """图上真实识别出来的边不允许被误标 inferred。"""
    from inputs.sketch_adapter import _repair_structure

    ok = {
        "nodes": [
            {"id": "s", "kind": "START", "label": "开始", "params": {}},
            {"id": "n0", "kind": "PROCESS", "label": "a", "params": {}},
            {"id": "e", "kind": "END", "label": "结束", "params": {}},
        ],
        "edges": [{"from": "s", "to": "n0"}, {"from": "n0", "to": "e"}],
    }
    assert _repair_structure(ok) == 0
    assert all("inferred" not in edge for edge in ok["edges"])


def test_inferred_edge_round_trips_through_ir():
    """inferred 要能过 parse_graph，且只在为 True 时出现在序列化结果里。"""
    from ir import parse_graph

    payload = {
        "schema_version": "1.0",
        "domain": "flowchart",
        "name": "t",
        "nodes": [
            {"id": "s", "kind": "START", "label": "开始", "params": {}},
            {"id": "e", "kind": "END", "label": "结束", "params": {}},
        ],
        "edges": [
            {"from": "s", "to": "e", "inferred": True},
        ],
        "variables": {},
        "provenance": {"source": "sketch", "confidence": 0.3, "needs_review": True},
    }
    graph = parse_graph(payload)
    assert graph.edges[0].inferred is True
    dumped = graph.edges[0].model_dump(by_alias=True, mode="json", exclude_none=True)
    assert dumped["inferred"] is True

    # 普通边不背这个字段，序列化结果里干净
    from ir import Edge

    plain = Edge(**{"from": "s", "to": "e"}).model_dump(
        by_alias=True, mode="json", exclude_none=True
    )
    assert "inferred" not in plain
