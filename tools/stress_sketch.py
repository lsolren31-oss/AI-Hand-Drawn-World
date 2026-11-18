"""手绘识别鲁棒性压测：在合成图上做「畸变矩阵」，定位到底哪一阶段在崩。

跑法（必须带 cv2 的环境）：:

    .venv-cv/Scripts/python.exe tools/stress_sketch.py
    .venv-cv/Scripts/python.exe tools/stress_sketch.py --save   # 失败图存到 logs/stress_failures

判定分四层，便于归因：
- 形状：detect_shapes 的节点数与类别序列是否与预期一致
- 连线：detect_edges 的输出条数 / 端点是否与预期一致
- IR  ：to_graph 是否成功、diagnose_payload 是否零错误、逻辑诊断有无 error
- 代码：generate() 的产物能否编译执行
"""

from __future__ import annotations

import contextlib
import io
import pathlib
import sys
import traceback

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

import cv2  # noqa: E402
import numpy as np  # noqa: E402

from engines.code_generator import generate  # noqa: E402
from engines.logic_validator import validate_graph  # noqa: E402
from inputs.edge_detector import detect_edges  # noqa: E402
from inputs.image_processor import preprocess  # noqa: E402
from inputs.shape_detector import detect_shapes  # noqa: E402
from inputs.sketch_adapter import to_graph  # noqa: E402
from ir import Domain, diagnose_payload  # noqa: E402

EXPECTED_KINDS = ["rounded_rect", "rectangle", "diamond", "parallelogram", "rounded_rect"]

#: 逻辑坐标下的标准场景（一行 5 个节点、4 段箭头）
SCENE = [
    ("rounded_rect", 90, 150, 140, 74),
    ("rectangle", 320, 150, 150, 74),
    ("diamond", 570, 150, 160, 110),
    ("parallelogram", 810, 150, 150, 74),
    ("rounded_rect", 1030, 150, 140, 74),
]


def _jitter(points: np.ndarray, amount: float, rng: np.random.Generator) -> np.ndarray:
    """给顶点加手绘抖动，模仿真人画不直。"""
    if not amount:
        return points
    return points + rng.normal(0, amount, points.shape)


def _draw_shape(
    img: np.ndarray,
    kind: str,
    cx: float,
    cy: float,
    w: float,
    h: float,
    *,
    stroke: int,
    jitter: float,
    rng: np.random.Generator,
    filled: bool = False,
) -> None:
    """按类型画一个节点形状（空心为主，可切换实心）。"""
    black = (0, 0, 0)
    if kind in ("rectangle", "rounded_rect", "parallelogram"):
        if kind == "rectangle":
            pts = np.array(
                [[cx - w / 2, cy - h / 2], [cx + w / 2, cy - h / 2],
                 [cx + w / 2, cy + h / 2], [cx - w / 2, cy + h / 2]], np.float32
            )
        elif kind == "rounded_rect":
            cv2.ellipse(img, (int(cx), int(cy)), (int(w / 2), int(h / 2)), 0, 0, 360, black,
                        cv2.FILLED if filled else stroke)
            return
        else:
            skew = w * 0.18
            pts = np.array(
                [[cx - w / 2, cy + h / 2], [cx - w / 2 + skew, cy - h / 2],
                 [cx + w / 2, cy - h / 2], [cx + w / 2 - skew, cy + h / 2]], np.float32
            )
        poly = _jitter(pts, jitter, rng).astype(np.int32)
        # polylines 只接受 thickness>=0，实心必须走 fillPoly
        if filled:
            cv2.fillPoly(img, [poly], black)
        else:
            cv2.polylines(img, [poly], True, black, stroke)
    elif kind == "diamond":
        pts = np.array(
            [[cx, cy - h / 2], [cx + w / 2, cy], [cx, cy + h / 2], [cx - w / 2, cy]], np.float32
        )
        poly = _jitter(pts, jitter, rng).astype(np.int32)
        if filled:
            cv2.fillPoly(img, [poly], black)
        else:
            cv2.polylines(img, [poly], True, black, stroke)


def _draw_arrow(
    img: np.ndarray,
    start: tuple[float, float],
    end: tuple[float, float],
    *,
    stroke: int,
    jitter: float,
    rng: np.random.Generator,
    dashed: bool = False,
    curved: bool = False,
    head: float = 14.0,
) -> None:
    """画带箭头的连线（支持虚线 / 弧线 / 大头）。"""
    black = (0, 0, 0)
    if curved:
        ctrl = ((start[0] + end[0]) / 2, min(start[1], end[1]) - 70)
        t = np.linspace(0, 1, 40)
        xs = (1 - t) ** 2 * start[0] + 2 * (1 - t) * t * ctrl[0] + t**2 * end[0]
        ys = (1 - t) ** 2 * start[1] + 2 * (1 - t) * t * ctrl[1] + t**2 * end[1]
        pts = _jitter(np.stack([xs, ys], axis=1), jitter, rng).astype(np.int32)
    else:
        pts = _jitter(np.array([start, end], dtype=np.float32), jitter, rng).astype(np.int32)

    if dashed:
        for i in range(0, len(pts) - 1):
            if i % 2 == 0:
                cv2.line(img, tuple(pts[i]), tuple(pts[i + 1]), black, stroke)
    else:
        cv2.polylines(img, [pts], False, black, stroke)

    angle = np.arctan2(end[1] - start[1], end[0] - start[0])
    for delta in (2.7, -2.7):
        tip = (int(end[0] - head * np.cos(angle + delta)), int(end[1] - head * np.sin(angle + delta)))
        cv2.line(img, (int(end[0]), int(end[1])), tip, black, stroke)


def render(
    *,
    scale: float = 1.0,
    rotate: float = 0.0,
    stroke: int = 3,
    jitter: float = 0.0,
    noise: float = 0.0,
    blur: int = 0,
    ink: int = 0,
    bg: int = 255,
    perspective: float = 0.0,
    dashed: bool = False,
    curved: bool = False,
    filled: bool = False,
    head: float = 14.0,
    seed: int = 7,
) -> bytes:
    """按给定畸变参数渲染一张手绘流程图 PNG。"""
    rng = np.random.default_rng(seed)
    width, height = 1200, 320
    img = np.full((height, width, 3), bg, np.uint8)

    nodes = [(kind, cx, cy, w, h) for kind, cx, cy, w, h in SCENE]
    for kind, cx, cy, w, h in nodes:
        _draw_shape(img, kind, cx, cy, w, h, stroke=stroke, jitter=jitter, rng=rng, filled=filled)
    for (_, cx1, cy1, w1, _h1), (_, cx2, cy2, w2, _h2) in zip(nodes, nodes[1:], strict=False):
        _draw_arrow(
            img, (cx1 + w1 / 2 + 8, cy1), (cx2 - w2 / 2 - 8, cy2),
            stroke=stroke, jitter=jitter, rng=rng, dashed=dashed, curved=curved, head=head,
        )

    if scale != 1.0:
        img = cv2.resize(img, None, fx=scale, fy=scale, interpolation=cv2.INTER_AREA)
    if rotate:
        h, w = img.shape[:2]
        matrix = cv2.getRotationMatrix2D((w / 2, h / 2), rotate, 1.0)
        img = cv2.warpAffine(img, matrix, (w, h), borderValue=(int(bg),) * 3)
    if perspective:
        h, w = img.shape[:2]
        src = np.float32([[0, 0], [w, 0], [w, h], [0, h]])
        shift = perspective * min(w, h)
        dst = np.float32([[shift, shift * 0.4], [w - shift * 0.3, 0],
                          [w, h - shift * 0.5], [shift * 0.2, h]])
        img = cv2.warpPerspective(img, cv2.getPerspectiveTransform(src, dst), (w, h),
                                  borderValue=(int(bg),) * 3)
    if blur:
        img = cv2.GaussianBlur(img, (blur | 1, blur | 1), 0)
    if ink > 0:
        mask = (cv2.cvtColor(img, cv2.COLOR_BGR2GRAY) < 128)
        img[mask] = (ink, ink, ink)
    if noise > 0:
        img = np.clip(
            img.astype(np.int16) + rng.normal(0, noise, img.shape).astype(np.int16), 0, 255
        ).astype(np.uint8)

    ok, buf = cv2.imencode(".png", img)
    if not ok:
        raise RuntimeError("编码失败")
    return bytes(buf.tobytes())


def evaluate(image_bytes: bytes) -> dict:
    """跑完整链路，返回各阶段结论。"""
    out = {"shape": "", "edge": "", "ir": "", "code": "", "detail": ""}
    processed = preprocess(image_bytes)
    shapes = detect_shapes(processed.binary)
    kinds = [s.kind for s in shapes]
    out["shape"] = "OK" if kinds == EXPECTED_KINDS else f"{len(shapes)}个:{kinds}"

    node_ids = {i: f"n{i}" for i in range(len(shapes))}
    edges = detect_edges(processed.binary, shapes, node_ids)
    out["edge"] = "OK" if len(edges) == 4 else f"{len(edges)}条"

    try:
        graph = to_graph(image_bytes, Domain.FLOWCHART)
        errors = diagnose_payload(graph.to_dict())
        logic = [i for i in validate_graph(graph) if i.severity == "error"]
        out["ir"] = "OK" if not errors and not logic else f"{len(errors)+len(logic)}错"
        if logic:
            out["detail"] = "; ".join(f"{i.code}:{i.message[:36]}" for i in logic[:2])
        namespace: dict = {"__file__": __file__}
        exec(compile(generate(graph), "<stress>", "exec"), namespace)
        with contextlib.redirect_stdout(io.StringIO()):
            namespace["solve"]()
        out["code"] = "OK"
    except Exception as exc:  # noqa: BLE001 - 压测要记录而不是中断
        out["ir"] = out["ir"] or "异常"
        out["code"] = f"{type(exc).__name__}"
        out["detail"] = out["detail"] or str(exc)[:60]
    return out


CASES: list[tuple[str, str, dict]] = [
    ("基线", "干净渲染", {}),
    ("尺度", "0.6x", {"scale": 0.6}),
    ("尺度", "0.8x", {"scale": 0.8}),
    ("尺度", "1.3x", {"scale": 1.3}),
    ("旋转", "+3°", {"rotate": 3}),
    ("旋转", "-6°", {"rotate": -6}),
    ("旋转", "+12°", {"rotate": 12}),
    ("笔宽", "1px", {"stroke": 1}),
    ("笔宽", "2px", {"stroke": 2}),
    ("笔宽", "6px", {"stroke": 6}),
    ("手抖", "jitter=2", {"jitter": 2.0}),
    ("手抖", "jitter=4", {"jitter": 4.0}),
    ("噪声", "σ=10", {"noise": 10}),
    ("噪声", "σ=25", {"noise": 25}),
    ("模糊", "k=3", {"blur": 3}),
    ("模糊", "k=7", {"blur": 7}),
    ("低对比", "墨迹=120", {"ink": 120}),
    ("低对比", "墨迹=170/底=230", {"ink": 170, "bg": 230}),
    ("透视", "0.04", {"perspective": 0.04}),
    ("虚线", "虚线箭头", {"dashed": True}),
    ("弧线", "弯曲连线", {"curved": True}),
    ("箭头", "小箭头 head=9", {"head": 9}),
    ("箭头", "大箭头 head=22", {"head": 22}),
    ("实心", "实心图形", {"filled": True}),
    ("组合", "0.8x+旋转6°+噪声15", {"scale": 0.8, "rotate": 6, "noise": 15}),
    ("组合", "0.6x+模糊3+低对比", {"scale": 0.6, "blur": 3, "ink": 140}),
]


def _disable_ocr() -> None:
    """压测只关心形状/连线：禁掉 OCR，避免模型加载与联网下载把跑批拖住。"""
    import logging

    import inputs.text_recognizer as tr

    def _raise(self):
        raise tr.OCRError("压测禁用 OCR")

    tr.TextRecognizer._ensure_ocr = _raise
    logging.getLogger("inputs.sketch_adapter").setLevel(logging.ERROR)


def main() -> int:
    _disable_ocr()
    save = "--save" in sys.argv
    out_dir = pathlib.Path(__file__).resolve().parent / "stress_failures"
    if save:
        out_dir.mkdir(exist_ok=True)

    rows: list[tuple] = []
    failed = 0
    for family, label, params in CASES:
        try:
            image = render(**params)
            result = evaluate(image)
            ok = all(result[key] == "OK" for key in ("shape", "edge", "ir", "code"))
            if not ok:
                failed += 1
                if save:
                    (out_dir / f"{family}_{label}.png".replace("/", "_")).write_bytes(image)
            rows.append((family, label, result["shape"], result["edge"], result["ir"],
                         result["code"], "OK" if ok else "FAIL", result["detail"]))
        except Exception as exc:  # noqa: BLE001
            failed += 1
            traceback.print_exc()
            rows.append((family, label, "-", "-", "异常", type(exc).__name__, "FAIL", str(exc)[:40]))

    header = ("族", "变体", "形状", "连线", "IR", "代码", "结论", "备注")
    widths = [max(len(str(r[i])) for r in [header, *rows]) for i in range(len(header))]
    widths = [min(w, 34) for w in widths]
    print(" | ".join(str(h).ljust(w) for h, w in zip(header, widths, strict=True)))
    print("-" * (sum(widths) + 3 * len(widths)))
    for row in rows:
        print(" | ".join(str(v)[:34].ljust(w) for v, w in zip(row, widths, strict=True)))
    print(f"\n合计 {len(CASES)} 例，失败 {failed}，通过率 {(len(CASES)-failed)/len(CASES):.0%}")
    if save:
        print(f"失败样本已存：{out_dir}")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
