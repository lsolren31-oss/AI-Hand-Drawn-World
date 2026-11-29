"""手绘链路的鲁棒性回归测试。

这些用例对应一组真实压测（logs/stress_sketch.py 的 26 例畸变矩阵）中暴露的缺陷，
每个用例锁住一个曾经静默失败的场景：

- 整行倾斜 → 节点阅读顺序被打乱（原来是固定 40px 分桶排序）
- 倾斜 → 连线方向兜底把整行箭头判反（原来兜底按 (y, x) 比较）
- 同一根线被切成两段 → 同一对节点出现 a→b 与 b→a 两条边
- 箭头方向判错 → 图结构自相矛盾（多条出边 / 成环）
- 1px 细线 → 中值滤波把线整条洗掉，一个形状都认不出
- 图里存在非法环 → 代码生成器在环上无限迭代，进程永久卡死
"""

from __future__ import annotations

import copy
import threading

import pytest


def _render_row(
    *,
    rotate: float = 0.0,
    stroke: int = 3,
    jitter: float = 0.0,
    seed: int = 11,
    filled: bool = False,
) -> bytes:
    """画一行 5 个节点 + 4 段向右箭头，返回 PNG 字节。

    ``filled=True`` 画成"涂黑的框"（实心图形）：这是压测矩阵里的第 23 例，
    曾经因为走错识别通道而整条链路失败，见 ``test_filled_blocks_pick_the_channel_that_sees_more``。
    """
    cv2 = pytest.importorskip("cv2")
    np = pytest.importorskip("numpy")

    rng = np.random.default_rng(seed)
    img = np.full((320, 1200, 3), 255, np.uint8)
    black = (0, 0, 0)
    scene = [
        ("rounded_rect", 90, 150, 140, 74),
        ("rectangle", 320, 150, 150, 74),
        ("diamond", 570, 150, 160, 110),
        ("parallelogram", 810, 150, 150, 74),
        ("rounded_rect", 1030, 150, 140, 74),
    ]
    thickness = cv2.FILLED if filled else stroke
    for kind, cx, cy, w, h in scene:
        if kind == "rounded_rect":
            cv2.ellipse(img, (cx, cy), (w // 2, h // 2), 0, 0, 360, black, thickness)
            continue
        if kind == "rectangle":
            corners = [[cx - w / 2, cy - h / 2], [cx + w / 2, cy - h / 2],
                       [cx + w / 2, cy + h / 2], [cx - w / 2, cy + h / 2]]
        elif kind == "diamond":
            corners = [[cx, cy - h / 2], [cx + w / 2, cy], [cx, cy + h / 2], [cx - w / 2, cy]]
        else:  # parallelogram
            skew = w * 0.18
            corners = [[cx - w / 2, cy + h / 2], [cx - w / 2 + skew, cy - h / 2],
                       [cx + w / 2, cy - h / 2], [cx + w / 2 - skew, cy + h / 2]]
        points = np.array(corners, np.float32)
        if jitter:
            points = points + rng.normal(0, jitter, points.shape)
        # polylines 只接受 thickness>=0，实心必须走 fillPoly
        if filled:
            cv2.fillPoly(img, [points.astype(np.int32)], black)
        else:
            cv2.polylines(img, [points.astype(np.int32)], True, black, stroke)

    for (_, cx1, cy1, w1, _), (_, cx2, cy2, w2, _) in zip(scene, scene[1:], strict=False):
        start = (cx1 + w1 / 2 + 8, cy1)
        end = (cx2 - w2 / 2 - 8, cy2)
        cv2.line(img, (int(start[0]), int(start[1])), (int(end[0]), int(end[1])), black, stroke)
        # 箭头两翼（画在终点一侧，箭头端墨迹更密）
        angle = np.arctan2(end[1] - start[1], end[0] - start[0])
        for delta in (2.7, -2.7):
            tip = (int(end[0] - 14 * np.cos(angle + delta)), int(end[1] - 14 * np.sin(angle + delta)))
            cv2.line(img, (int(end[0]), int(end[1])), tip, black, stroke)

    if rotate:
        matrix = cv2.getRotationMatrix2D((600, 160), rotate, 1.0)
        img = cv2.warpAffine(img, matrix, (1200, 320), borderValue=(255, 255, 255))
    ok, buf = cv2.imencode(".png", img)
    assert ok
    return bytes(buf.tobytes())


EXPECTED_KINDS = ["rounded_rect", "rectangle", "diamond", "parallelogram", "rounded_rect"]


def _detect(image: bytes):
    """预处理 → 形状 → 连线，返回 (shapes, edges)。"""
    pytest.importorskip("cv2")
    from inputs.edge_detector import detect_edges
    from inputs.image_processor import preprocess
    from inputs.shape_detector import detect_shapes

    processed = preprocess(image)
    shapes = detect_shapes(processed.binary)
    edges = detect_edges(processed.binary, shapes, {i: f"n{i}" for i in range(len(shapes))})
    return shapes, edges


def test_reading_order_survives_row_tilt() -> None:
    """整行倾斜时节点顺序必须仍是「从左到右」。

    固定像素分桶（round(y/40)）会让 1200px 宽的一行倾斜 3°（纵向跨 63px）被拆成两桶，
    顺序全乱，流程图节点就串错了。
    """
    for rotate in (0.0, 3.0, -3.0, 12.0, -12.0):
        shapes, _ = _detect(_render_row(rotate=rotate))
        kinds = [s.kind for s in shapes]
        assert kinds == EXPECTED_KINDS, f"rotate={rotate} 顺序/类别错：{kinds}"
        centers_x = [s.center[0] for s in shapes]
        assert centers_x == sorted(centers_x), f"rotate={rotate} 未按 x 递增：{centers_x}"


def test_edges_have_no_reversed_duplicate() -> None:
    """同一对节点不能同时存在 a→b 与 b→a：双向边会让后续拓扑修复无从下手。"""
    for rotate in (0.0, 3.0, 12.0):
        _, edges = _detect(_render_row(rotate=rotate))
        pairs = [(e.from_, e.to) for e in edges]
        assert len(pairs) == 4, f"rotate={rotate} 连线数不对：{pairs}"
        for source, target in pairs:
            assert (target, source) not in pairs, f"rotate={rotate} 出现反向重复边：{pairs}"


def test_edge_direction_stable_across_tilt() -> None:
    """倾斜不应改变箭头方向：否则整行会被判反。"""
    expected = {("n0", "n1"), ("n1", "n2"), ("n2", "n3"), ("n3", "n4")}
    assert {(e.from_, e.to) for e in _detect(_render_row(rotate=0.0))[1]} == expected
    for rotate in (3.0, -3.0, 12.0):
        found = {(e.from_, e.to) for e in _detect(_render_row(rotate=rotate))[1]}
        assert found == expected, f"rotate={rotate} 连线方向变了：{found}"


def _chain_payload(*, reversed_edges: set[int]) -> dict:
    """五节点链 + 一条可选反边，用于测拓扑修复。"""
    return {
        "nodes": [
            {"id": f"n{i}", "kind": "PROCESS", "label": f"步骤{i}",
             "params": {"assign": f"v{i} = {i}"}, "position": {"x": i * 100.0, "y": 0.0}}
            for i in range(5)
        ],
        "edges": [
            {"from": f"n{i + 1}", "to": f"n{i}"} if i in reversed_edges
            else {"from": f"n{i}", "to": f"n{i + 1}"}
            for i in range(4)
        ],
        "variables": {},
    }


def test_repair_orientation_fixes_reversed_chain() -> None:
    """箭头判反会把链变成「两条出边 / 成环」，拓扑修复必须把它翻回来。"""
    from inputs.sketch_adapter import _repair_orientation, _repair_structure, _topology_violations

    payload = _chain_payload(reversed_edges={1})  # n2→n1 反了
    broken = copy.deepcopy(payload)
    _repair_structure(broken)
    assert _topology_violations(broken) > 0, "这条反边本应破坏结构自洽性"
    _repair_orientation(payload)
    _repair_structure(payload)
    assert _topology_violations(payload) == 0
    assert ("n1", "n2") in {(e["from"], e["to"]) for e in payload["edges"]}


def test_repair_orientation_leaves_valid_graph_alone() -> None:
    """本来就自洽的图一条边都不许动。"""
    from inputs.sketch_adapter import _repair_orientation

    payload = _chain_payload(reversed_edges=set())
    before = [(e["from"], e["to"]) for e in payload["edges"]]
    _repair_orientation(payload)
    assert [(e["from"], e["to"]) for e in payload["edges"]] == before


def test_thin_stroke_survives_denoise() -> None:
    """1px 细线不能被中值滤波洗掉（曾经整幅图认不出任何形状）。"""
    pytest.importorskip("cv2")
    from inputs.image_processor import preprocess
    from inputs.shape_detector import detect_shapes

    processed = preprocess(_render_row(stroke=1))
    shapes = detect_shapes(processed.binary)
    assert [s.kind for s in shapes] == EXPECTED_KINDS


def test_generate_rejects_cycle_without_hanging() -> None:
    """带环的图必须立刻报 CodeGenError——曾经在环上无限迭代，进程永久卡死。"""
    from engines.code_generator import CodeGenError, generate
    from ir.flow_ir import Domain, Edge, FlowGraph, Node, NodeKind, Provenance

    graph = FlowGraph(
        domain=Domain.FLOWCHART,
        name="cyclic",
        nodes=[
            Node(id="n1", kind=NodeKind.START, label="开始"),
            Node(id="n2", kind=NodeKind.PROCESS, label="a", params={"assign": "x = 1"}),
            Node(id="n3", kind=NodeKind.PROCESS, label="b", params={"assign": "x = x + 1"}),
            Node(id="n4", kind=NodeKind.END, label="结束"),
        ],
        edges=[
            Edge(**{"from": "n1", "to": "n2"}),
            Edge(**{"from": "n2", "to": "n3"}),
            Edge(**{"from": "n3", "to": "n2"}),  # 非法回边
            Edge(**{"from": "n3", "to": "n4"}),
        ],
        provenance=Provenance(source="sketch", confidence=0.5, needs_review=True),
    )

    result: dict[str, BaseException] = {}

    def _run() -> None:
        try:
            generate(graph)
        except BaseException as exc:  # noqa: BLE001 - 测试要看具体异常
            result["error"] = exc

    worker = threading.Thread(target=_run, daemon=True)
    worker.start()
    worker.join(timeout=10)
    assert not worker.is_alive(), "generate() 在非法环上卡死了"
    assert isinstance(result.get("error"), CodeGenError), f"未报 CodeGenError：{result.get('error')!r}"
    assert "环" in str(result["error"])


def test_filled_blocks_pick_the_channel_that_sees_more() -> None:
    """涂黑的框（实心图形）必须走"能认全节点"的那条通道。

    回归自 26 例畸变矩阵第 23 例：为支持"电子彩图"加的填充块通道，判定条件是
    "填充块 ≥3 个就接管"，而涂黑的手绘框恰好只被它认出 3 个、被内孔通道认出 5 个。
    少认的 2 个框没被挖除，残留的填充体把连线挤成碎片，最后报"3 个节点、0 条连线"
    整条链路失败。矩阵不在 CI 里跑，所以一直没被发现（文档还写着 26/26 全过）。

    判定改成"两条通道谁认得多用谁"后才恢复。这条测试的作用就是把它拉进 CI。
    """
    pytest.importorskip("cv2")
    from inputs.sketch_adapter import to_graph
    from ir import Domain

    graph = to_graph(_render_row(filled=True), Domain.FLOWCHART)

    kinds = [node.kind.value for node in graph.nodes]
    assert len(kinds) == 5, f"实心图应认出 5 个节点，实际 {len(kinds)} 个：{kinds}"
    assert len(graph.edges) >= 4, f"实心图连线识别不足：{len(graph.edges)} 条"


def test_sketch_to_code_under_tilt() -> None:
    """端到端：倾斜手绘图 → IR → 代码，全程零错误。"""
    pytest.importorskip("cv2")
    import contextlib
    import io

    from engines.code_generator import generate
    from engines.logic_validator import validate_graph
    from inputs.sketch_adapter import to_graph
    from ir import Domain, diagnose_payload

    for rotate in (0.0, 3.0, -6.0):
        graph = to_graph(_render_row(rotate=rotate), Domain.FLOWCHART)
        assert not diagnose_payload(graph.to_dict()), f"rotate={rotate} 结构错误"
        assert not [i for i in validate_graph(graph) if i.severity == "error"], f"rotate={rotate} 逻辑错误"
        namespace: dict = {"__file__": __file__}
        with contextlib.redirect_stdout(io.StringIO()):
            exec(compile(generate(graph), "<sketch>", "exec"), namespace)
            namespace["solve"]()


def _encode(img) -> bytes:
    """编码成 PNG 字节。"""
    cv2 = pytest.importorskip("cv2")
    ok, buf = cv2.imencode(".png", img)
    assert ok
    return bytes(buf.tobytes())


def test_single_shape_sketch_reports_loudly() -> None:
    """只认出一个框时必须报错。

    真实样本踩过：一张 10 节点的手绘流程图只认出一个框、零条连线，
    `_repair_structure` 补成 START→END 两节点图——结构校验全过、代码也能跑，
    但什么都没表达。识别失败必须是显式异常，不能是"合法但空洞"的图。
    """
    cv2 = pytest.importorskip("cv2")
    np = pytest.importorskip("numpy")
    from inputs.sketch_adapter import SketchAdapterError
    from inputs.sketch_adapter import to_graph as sketch_to_graph
    from ir import Domain

    img = np.full((320, 480, 3), 255, np.uint8)
    cv2.rectangle(img, (150, 110), (330, 210), (0, 0, 0), 3)
    with pytest.raises(SketchAdapterError, match="节点形状"):
        sketch_to_graph(_encode(img), Domain.FLOWCHART)


def test_nodes_without_edges_report_loudly() -> None:
    """有节点但没有连线时必须报错：流程走向无从确定，不许瞎补。"""
    cv2 = pytest.importorskip("cv2")
    np = pytest.importorskip("numpy")
    from inputs.sketch_adapter import SketchAdapterError
    from inputs.sketch_adapter import to_graph as sketch_to_graph
    from ir import Domain

    img = np.full((320, 900, 3), 255, np.uint8)
    cv2.rectangle(img, (60, 110), (300, 210), (0, 0, 0), 3)
    cv2.rectangle(img, (560, 110), (800, 210), (0, 0, 0), 3)
    with pytest.raises(SketchAdapterError, match="连线"):
        sketch_to_graph(_encode(img), Domain.FLOWCHART)


def test_text_hint_boxes_cluster_one_region_per_label() -> None:
    """框里手写的字要被聚类成"一个节点一块"，供没有 OCR 时定位。

    手绘框大量不闭合（断笔、字压线），内孔通道认不出节点；字本身是稳定的小连通块，
    聚类后就能当位置证据。簇尺寸上限是必须的——不加会链式传播，把多个节点黏成一块。
    """
    cv2 = pytest.importorskip("cv2")
    np = pytest.importorskip("numpy")
    from inputs.image_processor import preprocess
    from inputs.sketch_adapter import _text_hint_boxes

    img = np.full((300, 900, 3), 255, np.uint8)
    for cx in (110, 330, 550, 770):
        cv2.rectangle(img, (cx - 70, 110), (cx + 70, 190), (0, 0, 0), 3)  # 框
        for k in range(3):  # 框里三个"字"
            cv2.rectangle(img, (cx - 30 + k * 20, 140), (cx - 18 + k * 20, 162), (0, 0, 0), 2)

    boxes = _text_hint_boxes(preprocess(_encode(img)).binary)

    assert len(boxes) == 4, f"应认出 4 个节点文字区域，实际 {len(boxes)}：{boxes}"
    xs = [box[0] + box[2] / 2 for box in boxes]
    assert xs == sorted(xs), "必须按阅读顺序（从左到右）返回"


#: 一张"读到字"的小图，用来验 VLM 通道把编号图换掉。
_LABELLED = {
    "schema_version": "1.0",
    "domain": "flowchart",
    "name": "vlm",
    "nodes": [
        {"id": "n0", "kind": "START", "label": "开始"},
        {"id": "n1", "kind": "PROCESS", "label": "注册", "params": {"assign": "msg = 'ok'"}},
        {"id": "n2", "kind": "END", "label": "结束"},
    ],
    "edges": [{"from": "n0", "to": "n1"}, {"from": "n1", "to": "n2"}],
    "variables": {},
    "provenance": {"source": "sketch", "confidence": 0.5, "needs_review": True},
}


def test_placeholder_labels_only_when_every_middle_node_is_numbered() -> None:
    """`节点N` 是"没读到字"的唯一证据，起止点的"开始/结束"不算数。

    判错的两种代价都要避免：把有字的图当没字（白等一次 VLM），
    或把没字的图当有字（交出一张空表，用户以为识别成功了）。
    """
    from inputs.sketch_adapter import _labels_are_placeholders
    from ir import parse_graph

    def _graph(nodes: list[dict]) -> object:
        payload = dict(_LABELLED, nodes=nodes)
        payload["edges"] = []
        return parse_graph(payload)

    numbered = _graph(
        [
            {"id": "n0", "kind": "START", "label": "开始"},
            {"id": "n1", "kind": "PROCESS", "label": "节点1", "params": {"assign": "msg = 'a'"}},
            {"id": "n2", "kind": "END", "label": "结束"},
        ]
    )
    assert _labels_are_placeholders(numbered) is True

    one_real = _graph(
        [
            {"id": "n0", "kind": "START", "label": "开始"},
            {"id": "n1", "kind": "PROCESS", "label": "节点1", "params": {"assign": "a = 1"}},
            {"id": "n2", "kind": "PROCESS", "label": "注册", "params": {"assign": "b = 2"}},
            {"id": "n3", "kind": "END", "label": "结束"},
        ]
    )
    assert _labels_are_placeholders(one_real) is False, "只要有一个真标签就不算没读到"

    only_ends = _graph(
        [
            {"id": "n0", "kind": "START", "label": "开始"},
            {"id": "n1", "kind": "END", "label": "结束"},
        ]
    )
    assert _labels_are_placeholders(only_ends) is False, "没有中间节点就谈不上「没读到字」"


def test_cv_that_read_no_text_hands_over_to_vlm(monkeypatch) -> None:
    """框和连线都在、字一个没读到 → 换 VLM 再读，不能交一张编号表。

    实测（B19 用户报的）：一张 22 框的电子流程图，缺 paddleocr 时 CV 用 0.2 秒
    "成功"返回，节点全叫 `节点0…节点19`。用户画的是字，拿回去的是一张空表——
    而且 CV 成功了就永远走不到 VLM，模型明明能读出来也轮不上。
    """
    pytest.importorskip("cv2")
    from types import SimpleNamespace

    import inputs.sketch_adapter as adapter
    from ir import Domain, parse_graph

    called: list[object] = []

    def _fake_vlm(image: object) -> tuple[object, str]:
        called.append(image)
        return SimpleNamespace(nodes=[1, 2, 3], edges=[1, 2]), ""

    monkeypatch.setattr(adapter, "_try_vlm", _fake_vlm)
    monkeypatch.setattr(
        adapter, "_to_graph_from_reading", lambda *a, **k: parse_graph(_LABELLED)
    )

    graph = adapter.to_graph(_render_row(), Domain.FLOWCHART)

    assert called, "标签全是编号时必须去问 VLM，不能直接返回"
    labels = [node.label for node in graph.nodes]
    assert "注册" in labels, f"返回的应是 VLM 读到的图，实际标签 {labels}"


def test_unlabeled_sketch_says_so_when_vlm_is_off(monkeypatch) -> None:
    """VLM 也没接上时不抛错（只画框不写字是合法输入），但不能装作识别成功。

    表现就是置信度压到地板 —— 侧栏会显示出来，人工校正页也会标 needs_review。
    """
    pytest.importorskip("cv2")
    import inputs.sketch_adapter as adapter
    from ir import Domain

    monkeypatch.setattr(adapter, "_try_vlm", lambda image: (None, "未配置 VLM"))
    graph = adapter.to_graph(_render_row(), Domain.FLOWCHART)

    assert graph.provenance.needs_review is True
    assert graph.provenance.confidence <= 0.2, "没读到字的图不能挂着 0.5 的置信度"


def test_accurate_mode_asks_vlm_before_local_ocr(monkeypatch) -> None:
    """`SKETCH_READ_MODE=accurate` 时不走本地 OCR，直接问 VLM。

    为什么只能整体二选一、不能"只复核读得不确定的节点"：同一张图上，
    读错的「是否安装校验」置信度 0.94，读对的「登录」只有 0.91 ——
    分数高低和读得对不对没有对应关系（OCR 对"像字的错字"一样自信）。
    既然挑不出可疑节点，就只能让用户选快（OCR）还是准（VLM）。
    """
    pytest.importorskip("cv2")
    from types import SimpleNamespace

    import inputs.sketch_adapter as adapter
    from ir import Domain, parse_graph

    called: list[object] = []

    def _fake_vlm(image: object) -> tuple[object, str]:
        called.append(image)
        return SimpleNamespace(nodes=[1, 2, 3], edges=[1, 2]), ""

    monkeypatch.setattr(adapter, "_try_vlm", _fake_vlm)
    monkeypatch.setattr(
        adapter, "_to_graph_from_reading", lambda *a, **k: parse_graph(_LABELLED)
    )
    monkeypatch.setattr(adapter, "_read_mode", lambda: "accurate")

    graph = adapter.to_graph(_render_row(), Domain.FLOWCHART)

    assert called, "accurate 模式必须先问 VLM，而不是先跑本地 OCR"
    assert "注册" in [node.label for node in graph.nodes]


def test_fast_mode_does_not_pay_for_vlm_when_local_ocr_reads_text(monkeypatch) -> None:
    """默认的 fast 模式：本地读到字就不再花钱问 VLM（40 秒 vs 12 秒）。

    反过来的错误也要防：把"读到字"的图也送去 VLM，等于每次识别都多等半分钟。
    """
    pytest.importorskip("cv2")

    import inputs.sketch_adapter as adapter
    from ir import Domain, parse_graph

    monkeypatch.setattr(adapter, "_read_mode", lambda: "fast")
    monkeypatch.setattr(
        adapter, "_to_graph_cv", lambda *a, **k: parse_graph(_LABELLED)
    )
    called: list[object] = []

    def _fake_vlm(image: object) -> tuple[None, str]:
        called.append(image)
        return None, "不该被调用"

    monkeypatch.setattr(adapter, "_try_vlm", _fake_vlm)

    adapter.to_graph(_render_row(), Domain.FLOWCHART)

    assert not called, "本地已经读到字，不该再去等 VLM"
