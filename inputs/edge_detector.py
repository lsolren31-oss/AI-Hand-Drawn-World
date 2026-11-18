"""手绘连线检测（B11）：先节点后连线。

思路：把已识别节点的轮廓区域从二值图中挖掉，剩余墨迹即连线笔画；
对每条笔画取两端点，匹配到最近的节点形状；箭头端（墨迹更密）为终点。
分支标签（True/False/是/否）可选地用 OCR 在连线中点附近提取。
"""

from __future__ import annotations

import logging
from typing import Any

from inputs.image_processor import _cv2, _np
from inputs.shape_detector import DetectedShape
from inputs.text_recognizer import OCRError, TextRecognizer
from ir import Edge, EdgeType

logger = logging.getLogger("inputs.edge_detector")

_MIN_STROKE_LENGTH = 25.0   # 笔画弧长下限：过滤噪点
_MATCH_RADIUS = 45.0        # 端点到节点包围盒的最大匹配距离（像素）
_ARROW_WINDOW = 12          # 箭头端墨迹密度统计窗口半径

_LABEL_MAP = {"true": "True", "false": "False", "是": "True", "否": "False",
              "yes": "True", "no": "False", "y": "True", "n": "False"}


def _bbox_distance(point: tuple[float, float], bbox: tuple[int, int, int, int]) -> float:
    """点到包围盒的距离（盒内为 0）。"""
    x, y, w, h = bbox
    dx = max(x - point[0], 0.0, point[0] - (x + w))
    dy = max(y - point[1], 0.0, point[1] - (y + h))
    return (dx * dx + dy * dy) ** 0.5


def _stroke_endpoints(contour: Any) -> tuple[tuple[float, float], tuple[float, float]]:
    """取笔画轮廓上相距最远的两个点作为端点。"""
    points = contour.reshape(-1, 2)
    if len(points) > 60:
        points = points[:: max(1, len(points) // 60)]
    best, pair = -1.0, (points[0], points[0])
    for i in range(len(points)):
        for j in range(i + 1, len(points)):
            d = float(((points[i] - points[j]) ** 2).sum())
            if d > best:
                best, pair = d, (points[i], points[j])
    return tuple(pair[0]), tuple(pair[1])


def _ink_density(binary: Any, point: tuple[float, float]) -> int:
    """端点邻域墨迹像素数：箭头端明显更密。"""
    np = _np()
    h, w = binary.shape
    cx, cy = int(point[0]), int(point[1])
    x0, y0 = max(0, cx - _ARROW_WINDOW), max(0, cy - _ARROW_WINDOW)
    x1, y1 = min(w, cx + _ARROW_WINDOW), min(h, cy + _ARROW_WINDOW)
    return int(np.count_nonzero(binary[y0:y1, x0:x1]))


def _match_shape(
    point: tuple[float, float], shapes: list[DetectedShape], node_ids: dict[int, str]
) -> int | None:
    """端点匹配到最近的节点形状（跳过箭头），超距返回 None。"""
    best, best_dist = None, _MATCH_RADIUS
    for idx, shape in enumerate(shapes):
        if idx not in node_ids:
            continue
        dist = _bbox_distance(point, shape.bbox)
        if dist <= best_dist:
            best, best_dist = idx, dist
    return best


def _read_label(
    binary: Any,
    midpoint: tuple[float, float],
    recognizer: TextRecognizer | None,
    source_img: Any,
) -> str | None:
    """在连线中点附近 OCR 分支标签并归一化；失败返回 None。"""
    if recognizer is None or source_img is None:
        return None
    cx, cy = int(midpoint[0]), int(midpoint[1])
    box = (cx - 30, cy - 18, 60, 36)
    try:
        text = recognizer.recognize_region(source_img, box).strip().lower()
    except OCRError:
        return None
    return _LABEL_MAP.get(text)


def detect_edges(
    binary: Any,
    shapes: list[DetectedShape],
    node_ids: dict[int, str],
    recognizer: TextRecognizer | None = None,
    source_img: Any = None,
) -> list[Edge]:
    """检测节点间连线，输出端点合法的 Edge 列表（分支标签可缺省，由整合层补齐）。"""
    cv2 = _cv2()
    strokes_mask = binary.copy()
    for idx, shape in enumerate(shapes):
        if idx in node_ids and shape.contour is not None:
            cv2.drawContours(strokes_mask, [shape.contour], -1, 0, thickness=cv2.FILLED)
            x, y, w, h = shape.bbox
            cv2.rectangle(strokes_mask, (x - 6, y - 6), (x + w + 6, y + h + 6), 0, thickness=cv2.FILLED)

    contours, _ = cv2.findContours(strokes_mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    # 同一对节点可能被检出两条笔画（同一根线被切断后两端各自配对），方向还可能相反。
    # 按「无序节点对」归并，保留方向判得更笃定的那条，避免出现 a→b 与 b→a 并存。
    best: dict[frozenset, tuple[float, Edge]] = {}
    for contour in contours:
        if cv2.arcLength(contour, False) < _MIN_STROKE_LENGTH:
            continue
        end_a, end_b = _stroke_endpoints(contour)
        idx_a, idx_b = _match_shape(end_a, shapes, node_ids), _match_shape(end_b, shapes, node_ids)
        if idx_a is None or idx_b is None or idx_a == idx_b:
            continue
        # 箭头端（墨迹更密）为终点；密度接近时按阅读顺序（上/左为起点）
        density_a, density_b = _ink_density(binary, end_a), _ink_density(binary, end_b)
        if density_a > density_b * 1.3:
            start_idx, end_idx = idx_b, idx_a
        elif density_b > density_a * 1.3:
            start_idx, end_idx = idx_a, idx_b
        else:
            # 密度不够分明：按阅读顺序兜底，取排在前面的一端为起点。
            # 不能用 (y, x) 比较——整张图轻微倾斜时 y 会随 x 单调变化，
            # 兜底就会系统性地把整行箭头全部判反。
            if idx_a <= idx_b:
                start_idx, end_idx = idx_a, idx_b
            else:
                start_idx, end_idx = idx_b, idx_a
        from_id, to_id = node_ids[start_idx], node_ids[end_idx]

        midpoint = ((end_a[0] + end_b[0]) / 2, (end_a[1] + end_b[1]) / 2)
        label = _read_label(binary, midpoint, recognizer, source_img)
        is_branch = shapes[start_idx].kind == "diamond"
        if is_branch and label:
            edge = Edge(**{"from": from_id, "to": to_id, "label": label, "type": EdgeType.CONDITIONAL})
        else:
            edge = Edge(**{"from": from_id, "to": to_id})

        strength = abs(density_a - density_b) / max(density_a, density_b, 1)
        key = frozenset((from_id, to_id))
        if key not in best or strength > best[key][0]:
            best[key] = (strength, edge)
    return [edge for _strength, edge in best.values()]


__all__ = ["detect_edges"]