"""VLM 通道（inputs/vlm_reader.py + sketch_adapter 的 VLM 分支）单元测试。

全部离线：不发任何网络请求，读数用构造的 SketchReading 直接喂进去。
真实调用路径由 E:/OCR-Lab/try_vlm.py 手工验证，不进 CI。
"""

from __future__ import annotations

import pytest


def _reading(nodes, edges, notes=""):
    from inputs.vlm_reader import SketchEdge, SketchNode, SketchReading

    return SketchReading(
        nodes=[SketchNode(label=lbl, kind=kind, confidence=conf) for lbl, kind, conf in nodes],
        edges=[SketchEdge(source=a, target=b, label=lbl) for a, b, lbl in edges],
        notes=notes,
    )


# ---------------------------------------------------------------- parse_reading
def test_parse_reading_normalizes_and_rejects_bad_refs():
    from inputs.vlm_reader import parse_reading

    data = {
        "nodes": [
            {"id": "a", "kind": "start", "label": "首页", "confidence": 1.8},
            {"id": "b", "kind": "WHATEVER", "label": "拍照", "confidence": "0.8"},
            {"id": "c", "kind": "PROCESS", "label": "   "},          # 空标签 → 丢弃
        ],
        "edges": [
            {"from": "a", "to": "b", "label": "是"},
            {"from": "a", "to": "a"},                              # 自环 → 丢弃
            {"from": "a", "to": "zzz"},                            # 悬空引用 → 丢弃
        ],
    }
    reading = parse_reading(data)
    assert [n.label for n in reading.nodes] == ["首页", "拍照"]
    assert reading.nodes[0].kind == "START"          # 小写被归一化
    assert reading.nodes[0].confidence == 1.0        # 越界被截断
    assert reading.nodes[1].kind == "PROCESS"        # 非法类型回落
    assert reading.nodes[1].confidence == 0.8
    assert len(reading.edges) == 1
    assert (reading.edges[0].source, reading.edges[0].target) == (0, 1)


def test_parse_reading_raises_without_nodes():
    from inputs.vlm_reader import VLMError, parse_reading

    with pytest.raises(VLMError):
        parse_reading({"nodes": []})
    with pytest.raises(VLMError):
        parse_reading({"edges": []})


def test_read_sketch_requires_config():
    """没配 key 时必须抛 VLMNotConfiguredError，让上层静默回退到 CV。"""
    from config import Settings
    from inputs.vlm_reader import VLMNotConfiguredError, read_sketch

    settings = Settings(vlm_api_key="", vlm_model="deepseek-flash")
    with pytest.raises(VLMNotConfiguredError):
        read_sketch(None, settings=settings)


# ---------------------------------------------------------------- 位置对齐
def test_align_positions_prefers_ocr_box_on_label_match():
    from inputs.text_recognizer import TextRegion
    from inputs.vlm_reader import align_positions

    reading = _reading([("拍照框", "PROCESS", 0.9), ("个人界面", "PROCESS", 0.9)], [])
    # OCR 把「拍照框」读成「拍照颗」，但它框的位置是准的
    regions = [
        TextRegion(text="拍照颗", score=0.84, bbox=(114, 409, 106, 64)),
        TextRegion(text="个人界面", score=0.95, bbox=(597, 385, 102, 62)),
    ]
    positions, aligned = align_positions(reading, regions, [], (547, 717))
    assert aligned == [True, True]
    assert positions[0] == (114, 409, 106, 64)   # 用 OCR 的框，不用 VLM 猜的坐标
    assert positions[1] == (597, 385, 102, 62)


def test_align_positions_falls_back_when_no_evidence():
    from inputs.vlm_reader import align_positions

    reading = _reading([("完全没出现在图上的文字", "PROCESS", 0.5)], [])
    positions, aligned = align_positions(reading, [], [], (547, 717))
    assert aligned == [False]
    x, y, w, h = positions[0]
    assert 0 <= x < 717 and 0 <= y < 547 and w > 0 and h > 0


# ---------------------------------------------------------------- payload 构建
def test_reading_to_payload_maps_labels_and_ids():
    from inputs.sketch_adapter import _reading_to_payload
    from ir import Domain

    reading = _reading(
        [("首页", "START", 0.9), ("是否登录", "CONDITION", 0.9), ("登录界面", "PROCESS", 0.8)],
        [(0, 1, None), (1, 2, "是"), (1, 2, "否")],
    )
    payload = _reading_to_payload(reading, [(10, 20, 30, 40)] * 3, Domain.FLOWCHART)
    kinds = [n["kind"] for n in payload["nodes"]]
    assert kinds == ["START", "CONDITION", "PROCESS"]
    # 是/否 必须归一化成 True/False，否则 diagnose 报「条件边 label 必须是 True/False」
    labels = [e.get("label") for e in payload["edges"]]
    assert labels == [None, "True", "False"]
    assert all(e["type"] == "conditional" for e in payload["edges"][1:])
    assert payload["provenance"]["source"] == "sketch"   # IR 只认 text/sketch/canvas/manual


def test_reading_to_payload_gives_every_process_a_valid_assign():
    """PROCESS 节点必须带 assign，否则 A8 报 E005、生成代码跑起来 NameError。"""
    from inputs.sketch_adapter import _reading_to_payload
    from ir import Domain

    reading = _reading([("开始", "START", 0.9), ("随便一句话", "PROCESS", 0.8)], [(0, 1, None)])
    payload = _reading_to_payload(reading, [(0, 0, 40, 20)] * 2, Domain.FLOWCHART)
    process = payload["nodes"][1]
    assert "assign" in process["params"]
    assert payload["variables"]  # 占位变量已声明


# ---------------------------------------------------------------- 端到端（离线）
def _fake_processed():
    np = pytest.importorskip("numpy")

    class _Processed:
        corrected = np.full((300, 400, 3), 255, np.uint8)

    return _Processed()


def test_to_graph_from_reading_builds_valid_graph(monkeypatch):
    pytest.importorskip("numpy")
    from inputs import sketch_adapter as sa
    from inputs.vlm_reader import align_positions as real_align  # noqa: F401
    from ir import Domain

    monkeypatch.setattr(sa, "_select_binary", lambda _p: (None, []))
    reading = _reading(
        [("开始", "START", 0.9), ("拍照", "PROCESS", 0.9), ("结束", "END", 0.9)],
        [(0, 1, None), (1, 2, None)],
    )
    graph = sa._to_graph_from_reading(reading, _fake_processed(), None, Domain.FLOWCHART)
    assert [n.kind.value for n in graph.nodes] == ["START", "PROCESS", "END"]
    assert len(graph.edges) == 2
    assert graph.provenance.needs_review is True
    assert graph.provenance.source == "sketch"


def test_to_graph_from_reading_marks_fabricated_edges(monkeypatch):
    """补齐出来的边必须带 inferred=True，真实读到的边不能带。"""
    pytest.importorskip("numpy")
    from inputs import sketch_adapter as sa
    from ir import Domain

    monkeypatch.setattr(sa, "_select_binary", lambda _p: (None, []))
    # 有 START→PROCESS，但漏了 PROCESS→END，补齐会补出一条
    reading = _reading(
        [("开始", "START", 0.9), ("拍照", "PROCESS", 0.9), ("结束", "END", 0.9)],
        [(0, 1, None)],
    )
    graph = sa._to_graph_from_reading(reading, _fake_processed(), None, Domain.FLOWCHART)
    inferred = {e.inferred for e in graph.edges}
    assert inferred == {None, True}
    fabricated = [e for e in graph.edges if e.inferred]
    assert [(e.from_, e.to) for e in fabricated] == [("n1", "n2")]
    assert graph.provenance.confidence < 0.6   # 补过边就要降置信度


def test_to_graph_from_reading_refuses_to_fabricate_topology(monkeypatch):
    """连线缺太多时必须报错——补齐就成了编故事。"""
    pytest.importorskip("numpy")
    from inputs import sketch_adapter as sa
    from inputs.vlm_reader import SketchNode, SketchReading
    from ir import Domain

    monkeypatch.setattr(sa, "_select_binary", lambda _p: (None, []))
    # 10 个孤立节点、0 条边 → 补齐要造 11 条边，远超容忍上限
    reading = SketchReading(
        nodes=[SketchNode(label=f"n{i}", kind="PROCESS", confidence=0.8) for i in range(10)],
        edges=[],
    )
    with pytest.raises(sa.SketchAdapterError):
        sa._to_graph_from_reading(reading, _fake_processed(), None, Domain.FLOWCHART)


# ---------------------------------------------------------------- HTTP 参数兼容
def test_read_sketch_retries_without_temperature_when_model_rejects_it(monkeypatch):
    """新模型拒绝 temperature 时必须去掉重试，否则 VLM 通道对它 100% 失败。

    实测报错（kimi-k3）：
    ``Parameter 'temperature'=0.1 is not supported for kimi-k3 model``，HTTP 400。
    这类模型恰恰是断笔手绘的唯一救兵（CV 只能认 1 个节点、OCR 给不出结构），
    所以"整条通道直接不可用"的代价很高。
    """
    import requests

    from config import Settings
    from inputs import vlm_reader

    refused = (
        '{"error": {"code": "invalid_parameter_error", "message": '
        '"Parameter \'temperature\'=0.1 is not supported for kimi-k3 model."}}'
    )
    ok_body = {
        "choices": [{"message": {"content": '{"nodes": [{"label": "开始", "kind": "start"}], "edges": []}'}}]
    }

    class _Resp:
        def __init__(self, code: int, body: object) -> None:
            self.status_code = code
            self._body = body
            self.text = body if isinstance(body, str) else ""

        def json(self) -> object:
            return self._body

    queue = [_Resp(400, refused), _Resp(200, ok_body)]
    sent: list[dict] = []

    def fake_post(url, json=None, headers=None, timeout=None):  # noqa: ANN001, ANN201
        sent.append(dict(json))
        return queue[len(sent) - 1]

    monkeypatch.setattr(vlm_reader, "encode_image", lambda img, side: "data:image/png;base64,AAA")
    monkeypatch.setattr(requests, "post", fake_post)

    reading = vlm_reader.read_sketch(
        None, settings=Settings(vlm_api_key="k", vlm_model="kimi-k3", vlm_base_url="http://x")
    )

    assert len(sent) == 2, "应当只重试一次"
    assert "temperature" in sent[0]
    assert "temperature" not in sent[1], "重试时必须去掉被拒的参数"
    assert [node.label for node in reading.nodes] == ["开始"]




def test_align_positions_uses_hint_boxes_when_no_ocr():
    """没有 OCR 时，文字簇（hints）也要能落位，否则只能退回网格。

    这是手绘链路的实际处境：paddleocr 未装 → regions 空、shapes 只认出 1 个框，
    位置对齐长期是 0/N，画出来跟原图完全不像。hints 让位置在无 OCR 时也能落地。
    """
    from inputs.vlm_reader import align_positions

    reading = _reading(
        [("首页", "PROCESS", 0.8), ("拍照", "PROCESS", 0.8), ("结束", "END", 0.8)], []
    )
    hints = [(100, 40, 60, 20), (100, 120, 60, 20), (100, 200, 60, 20)]

    positions, aligned = align_positions(reading, [], [], (400, 300), hints=hints)

    assert aligned == [True, True, True], "有 hints 就不该退回网格"
    assert positions == hints, "保序配对：节点顺序应与文字区域顺序一致"


def test_align_positions_prefers_text_evidence_over_hints():
    """有 OCR 文字证据时优先按文字匹配，不能让空间线索抢走。"""
    from inputs.vlm_reader import align_positions

    class _Region:
        def __init__(self, text: str, bbox: tuple[int, int, int, int]) -> None:
            self.text = text
            self.bbox = bbox

    reading = _reading([("判断素数", "CONDITION", 0.9), ("输出", "OUTPUT", 0.9)], [])
    ocr = [_Region("判断素数", (300, 200, 90, 24))]
    hints = [(20, 20, 60, 20), (20, 60, 60, 20), (20, 100, 60, 20)]

    positions, aligned = align_positions(reading, ocr, [], (400, 300), hints=hints)

    assert positions[0] == (300, 200, 90, 24), "文字对得上的节点必须用 OCR 框"
    assert all(aligned), "剩下的节点由 hints 补位"


def test_read_sketch_disables_thinking_by_default(monkeypatch):
    """读图默认关掉"思考链"：开着实测 90~130 秒，关掉 12~17 秒。

    读图任务是"看一眼说结构"，不需要长链条推理；慢到两分钟用户只会以为程序卡死。
    """
    import requests

    from config import Settings
    from inputs import vlm_reader

    ok = {"choices": [{"message": {"content": '{"nodes": [{"label": "首页"}], "edges": []}'}}]}

    class _Resp:
        status_code = 200
        text = ""

        def json(self):
            return ok

    sent: list[dict] = []
    monkeypatch.setattr(vlm_reader, "encode_image", lambda img, side: "data:image/png;base64,AAA")
    monkeypatch.setattr(
        requests, "post", lambda url, json=None, headers=None, timeout=None: (
            sent.append(dict(json)) or _Resp()
        )
    )

    vlm_reader.read_sketch(
        None, settings=Settings(vlm_api_key="k", vlm_model="kimi-k3", vlm_base_url="http://x")
    )

    assert sent[0].get("enable_thinking") is False, "默认必须关掉思考"


def test_read_sketch_retries_without_thinking_when_model_rejects_it(monkeypatch):
    """模型不认 enable_thinking 时要去掉它重试，而不是整条通道失败。"""
    import requests

    from config import Settings
    from inputs import vlm_reader

    refused = '{"error": {"message": "unknown field enable_thinking"}}'
    ok = {"choices": [{"message": {"content": '{"nodes": [{"label": "首页"}], "edges": []}'}}]}

    class _Resp:
        def __init__(self, code, body, text=""):
            self.status_code = code
            self._body = body
            self.text = text

        def json(self):
            return self._body

    queue = [_Resp(400, {}, refused), _Resp(200, ok)]
    sent: list[dict] = []
    monkeypatch.setattr(vlm_reader, "encode_image", lambda img, side: "data:image/png;base64,AAA")
    monkeypatch.setattr(
        requests, "post", lambda url, json=None, headers=None, timeout=None: (
            sent.append(dict(json)) or queue[len(sent) - 1]
        )
    )

    reading = vlm_reader.read_sketch(
        None, settings=Settings(vlm_api_key="k", vlm_model="kimi-k3", vlm_base_url="http://x")
    )

    assert len(sent) == 2
    assert "enable_thinking" in sent[0]
    assert "enable_thinking" not in sent[1]
    assert [node.label for node in reading.nodes] == ["首页"]


