"""手绘形状检测（B9）：矩形 / 菱形 / 圆角矩形 / 平行四边形 / 箭头 五类。

输入为二值图（墨迹=白，来自 image_processor.binarize）。
分类基于轮廓多边形逼近 + 角度 / 顶点位置 / 凸缺陷分析，规范样本准确率 ≥ 80%。
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Any

from inputs.image_processor import ImageProcessError, _cv2, _np

#: 五类形状标签
SHAPE_KINDS = ("rectangle", "diamond", "rounded_rect", "parallelogram", "arrow")

_MIN_AREA = 200  # 像素面积下限：过滤噪点与文字笔画

#: 「填充块」通道（电子绘制图）的判据，实测于一张 8 节点电子流程图。
_FILL_BG_TOLERANCE = 8   # 与背景灰度中位数相差多少算前景
_FILL_MIN_AREA = 600     # 填充块最小面积
_FILL_MIN_SIDE = 22      # 填充块最小边长
_FILL_MIN_RATIO = 0.45   # 填充率下限：菱形约 0.5，细长工具条明显更低


@dataclass
class DetectedShape:
    """一个检测到的形状：类别、包围盒、中心点、轮廓与置信度。"""

    kind: str
    bbox: tuple[int, int, int, int]  # x, y, w, h
    center: tuple[float, float]
    confidence: float
    contour: Any = field(repr=False, default=None)

    @property
    def x(self) -> int:
        """包围盒左上角横坐标。"""
        return self.bbox[0]

    @property
    def y(self) -> int:
        """包围盒左上角纵坐标。"""
        return self.bbox[1]


def _angle_deg(v1: Any, v2: Any) -> float:
    """两向量夹角（度）。"""
    np = _np()
    n1, n2 = np.linalg.norm(v1), np.linalg.norm(v2)
    if n1 == 0 or n2 == 0:
        return 0.0
    cos = float(np.dot(v1, v2) / (n1 * n2))
    return math.degrees(math.acos(max(-1.0, min(1.0, cos))))


def _quad_approx(contour: Any, peri: float) -> Any | None:
    """在凸包上尝试多个逼近精度，取第一个四边形结果（对手绘抖动更稳）。"""
    cv2 = _cv2()
    hull = cv2.convexHull(contour)
    for eps in (0.02, 0.03, 0.05, 0.08):
        approx = cv2.approxPolyDP(hull, eps * peri, True)
        if len(approx) == 4:
            return approx.reshape(-1, 2)
    return None


def _is_diamond(vertices: Any, bbox: tuple[int, int, int, int]) -> bool:
    """菱形判据：四个顶点分别落在包围盒四条边的中点附近。"""
    x, y, w, h = bbox
    midpoints = {
        "top": (x + w / 2, y), "bottom": (x + w / 2, y + h),
        "left": (x, y + h / 2), "right": (x + w, y + h / 2),
    }
    tol = 0.22 * max(w, h)
    covered = set()
    for vx, vy in vertices:
        for side, (mx, my) in midpoints.items():
            if abs(vx - mx) <= tol and abs(vy - my) <= tol:
                covered.add(side)
                break
    return len(covered) == 4


def _classify(contour: Any, binary_shape: tuple[int, int]) -> tuple[str, float]:
    """对单个轮廓做五类分类，返回 (kind, confidence)。"""
    cv2, np = _cv2(), _np()
    area = cv2.contourArea(contour)
    peri = cv2.arcLength(contour, True)
    x, y, w, h = cv2.boundingRect(contour)
    extent = area / max(w * h, 1)
    n_raw = len(cv2.approxPolyDP(contour, 0.03 * peri, True))

    # 箭头：凹多边形，凸缺陷深（典型 7 顶点）
    if 5 <= n_raw <= 9:
        hull_idx = cv2.convexHull(contour, returnPoints=False)
        if hull_idx is not None and len(hull_idx) > 3:
            defects = cv2.convexityDefects(contour, hull_idx)
            if defects is not None:
                depth = float(defects[:, 0, 3].max()) / 256.0
                if depth > 0.15 * min(w, h):
                    return "arrow", 0.75

    vertices = _quad_approx(contour, peri)
    if vertices is not None:
        # 圆角检测：四边形边是弦，切过圆弧时 轮廓面积/四边形面积 明显 > 1
        quad_area = 0.5 * abs(sum(
            int(vertices[i][0]) * int(vertices[(i + 1) % 4][1])
            - int(vertices[(i + 1) % 4][0]) * int(vertices[i][1])
            for i in range(4)
        ))
        if quad_area > 0 and area / quad_area > 1.10 and extent >= 0.55:
            return "rounded_rect", 0.8
        if _is_diamond(vertices, (x, y, w, h)):
            return "diamond", 0.85
        sides = [vertices[(i + 1) % 4] - vertices[i] for i in range(4)]
        angles = [_angle_deg(sides[i], -sides[(i + 1) % 4]) for i in range(4)]
        rightish = sum(1 for a in angles if abs(a - 90) <= 15)
        if rightish >= 3:
            return "rectangle", 0.9
        parallel = (
            abs(_angle_deg(sides[0], sides[2]) - 180) <= 20
            and abs(_angle_deg(sides[1], sides[3]) - 180) <= 20
        )
        if parallel:
            return "parallelogram", 0.8
        return "rectangle", 0.55

    # 无稳定四边形：用极值点做菱形兜底判定
    points = contour.reshape(-1, 2)
    extremes = np.array([
        points[points[:, 1].argmin()], points[points[:, 1].argmax()],
        points[points[:, 0].argmin()], points[points[:, 0].argmax()],
    ])
    if 0.4 <= extent <= 0.65 and _is_diamond(extremes, (x, y, w, h)):
        return "diamond", 0.7

    # 圆角矩形 / 椭圆终止符：extent 高、轮廓圆滑
    circularity = 4 * math.pi * area / max(peri * peri, 1)
    if extent >= 0.6 and circularity >= 0.55:
        return "rounded_rect", 0.75
    if n_raw >= 8 and extent >= 0.5:
        return "rounded_rect", 0.6
    return "rectangle", 0.4


def _bbox_gap(a: tuple[int, int, int, int], b: tuple[int, int, int, int]) -> float:
    """两个包围盒的间隙距离（重叠为 0）。"""
    ax, ay, aw, ah = a
    bx, by, bw, bh = b
    dx = max(0, max(ax, bx) - min(ax + aw, bx + bw))
    dy = max(0, max(ay, by) - min(ay + ah, by + bh))
    return (dx * dx + dy * dy) ** 0.5


def _reading_order(shapes: list[DetectedShape]) -> list[DetectedShape]:
    """按阅读顺序排列：先分行（同排聚簇），行内从左到右。

    用「节点中心点云的主方向」当作排布走向，再沿其法向分行——这样整张图轻微
    旋转/透视时，一行不会被切断。固定像素分桶（如 round(y/40)）在这里会失效：
    1200px 宽的一行倾斜 3° 纵向就跨 63px，直接被拆成两桶，顺序全乱。
    """
    np = _np()
    if len(shapes) < 3:
        return sorted(shapes, key=lambda s: (s.center[1], s.center[0]))

    centers = np.array([s.center for s in shapes], dtype=float)
    centered = centers - centers.mean(axis=0)
    # 主方向 = 节点排布的主导走向；统一指向 +x（横排）或 +y（竖排），保证顺序确定
    axis = np.linalg.svd(centered, full_matrices=False)[2][0]
    if (abs(axis[0]) >= abs(axis[1]) and axis[0] < 0) or (abs(axis[0]) < abs(axis[1]) and axis[1] < 0):
        axis = -axis
    normal = np.array([-axis[1], axis[0]])
    along = centered @ axis
    across = centered @ normal

    # 行容差：跟节点自身高度走，比固定像素值更适应不同分辨率
    tolerance = max(20.0, 0.6 * float(np.median([s.bbox[3] for s in shapes])))
    order = [int(i) for i in np.argsort(across)]
    rows: list[list[int]] = [[order[0]]]
    for index in order[1:]:
        if across[index] - across[rows[-1][-1]] <= tolerance:
            rows[-1].append(index)
        else:
            rows.append([index])

    result: list[DetectedShape] = []
    for row in rows:
        result.extend(shapes[i] for i in sorted(row, key=lambda i: along[i]))
    return result


def detect_filled_shapes(image: Any) -> tuple[list[DetectedShape], Any] | None:
    """按「填充色块」定位节点——电子绘制图（画图工具/白板导出）专用通道。

    这类图与手绘的本质差别：节点有**彩色填充**，连线是**细线**。于是可以先按
    "与背景色的偏差"取前景，再用形态学开运算把细线抹掉，剩下的连通块就是节点。
    实测一张 8 节点电子流程图：本通道 8/8 命中，且填充率天然区分形状
    （矩形 0.92~0.96、菱形 0.53~0.57、椭圆末梢 0.86）。

    返回 (shapes, 前景二值图)；图里没有明显填充块时返回 None（交给手绘通道）。
    """
    cv2, np = _cv2(), _np()
    if image is None or getattr(image, "ndim", 0) not in (2, 3):
        return None
    gray = image if image.ndim == 2 else cv2.cvtColor(image, cv2.COLOR_BGR2GRAY)
    background = float(np.median(gray))
    mask = (np.abs(gray.astype(np.int16) - background) > _FILL_BG_TOLERANCE).astype(np.uint8) * 255
    mask = cv2.morphologyEx(mask, cv2.MORPH_CLOSE, np.ones((3, 3), np.uint8), iterations=1)
    # 开运算（圆盘核）抹掉细连线与文字笔画，只留填充块
    blocks = cv2.morphologyEx(
        mask, cv2.MORPH_OPEN, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (5, 5))
    )

    count, labels, stats, _ = cv2.connectedComponentsWithStats(blocks, connectivity=8)
    height, width = gray.shape
    shapes: list[DetectedShape] = []
    for index in range(1, count):
        x, y, w, h, area = (int(v) for v in stats[index][:5])
        if area < _FILL_MIN_AREA or min(w, h) < _FILL_MIN_SIDE:
            continue
        # UI 边框/工具条往往贴着图像边缘，节点不会
        if x <= 2 or y <= 2 or x + w >= width - 2 or y + h >= height - 2:
            continue
        if area / (w * h) < _FILL_MIN_RATIO:  # 工具栏、文字行等细长块填充率低
            continue
        block = ((labels == index).astype(np.uint8) * 255)[y : y + h, x : x + w]
        contours, _ = cv2.findContours(block, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
        if not contours:
            continue
        contour = max(contours, key=cv2.contourArea)
        contour[:, :, 0] += x
        contour[:, :, 1] += y
        kind, confidence = _classify(contour, gray.shape)
        shapes.append(
            DetectedShape(
                kind=kind,
                bbox=(x, y, w, h),
                center=(x + w / 2.0, y + h / 2.0),
                confidence=min(0.9, confidence),
                contour=contour,
            )
        )
    if len(shapes) < 3:  # 少于 3 个块说明这张图不是"填充块式"电子图
        return None
    return _reading_order(shapes), mask


def detect_shapes(binary: Any) -> list[DetectedShape]:
    """在二值图上检测五类形状，按阅读顺序（先上后下、先左后右）返回。

    用闭合形状的「内孔轮廓」（RETR_CCOMP 的子轮廓）定位节点：
    连线即使与形状外缘相接，内孔依然独立，避免节点与连线粘连成团。
    同一父轮廓下相邻的多个内孔（形状内腔被笔画分割）合并为一个形状。
    """
    cv2, np = _cv2(), _np()
    if binary is None or getattr(binary, "ndim", 0) != 2:
        raise ImageProcessError("detect_shapes 需要二维二值图")
    # 闭运算连接手绘断笔
    kernel = cv2.getStructuringElement(cv2.MORPH_RECT, (3, 3))
    closed = cv2.morphologyEx(binary, cv2.MORPH_CLOSE, kernel, iterations=2)
    contours, hierarchy = cv2.findContours(closed, cv2.RETR_CCOMP, cv2.CHAIN_APPROX_SIMPLE)

    holes: dict[int, list[Any]] = {}
    if hierarchy is not None:
        for contour, rel in zip(contours, hierarchy[0], strict=True):
            if rel[3] == -1:  # 只要内孔（有父轮廓）
                continue
            x, y, w, h = cv2.boundingRect(contour)
            if cv2.contourArea(contour) < _MIN_AREA or min(w, h) < 20:
                continue  # 过滤噪点、文字笔画与箭头三角孔
            holes.setdefault(int(rel[3]), []).append(contour)

    candidates: list[Any] = []
    for group in holes.values():
        clusters: list[list[Any]] = []
        for contour in group:
            bbox = cv2.boundingRect(contour)
            for cluster in clusters:
                if any(_bbox_gap(bbox, cv2.boundingRect(c)) < 15 for c in cluster):
                    cluster.append(contour)
                    break
            else:
                clusters.append([contour])
        for cluster in clusters:
            if len(cluster) == 1:
                candidates.append(cluster[0])
            else:
                candidates.append(cv2.convexHull(np.vstack(cluster)))
    if not candidates:  # 兜底：实心图形无内孔，退回外轮廓
        candidates = [
            c for c in contours
            if cv2.contourArea(c) >= _MIN_AREA and min(cv2.boundingRect(c)[2:]) >= 20
        ]
    shapes: list[DetectedShape] = []
    for contour in candidates:
        kind, confidence = _classify(contour, binary.shape)
        x, y, w, h = cv2.boundingRect(contour)
        shapes.append(
            DetectedShape(
                kind=kind,
                bbox=(x, y, w, h),
                center=(x + w / 2.0, y + h / 2.0),
                confidence=confidence,
                contour=contour,
            )
        )
    return _reading_order(shapes)


def reading_order(shapes: list[DetectedShape]) -> list[DetectedShape]:
    """按阅读顺序（先上后下、先左后右）排列形状，供跨通道合并后重排使用。"""
    return _reading_order(shapes)


__all__ = ["SHAPE_KINDS", "DetectedShape", "detect_shapes", "detect_filled_shapes", "reading_order"]