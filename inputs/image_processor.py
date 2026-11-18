"""手绘图像预处理（B8）：灰度、去噪、自适应二值化、透视矫正。

cv2 / numpy 为可选重依赖（requirements-cv.txt），全部**惰性导入**：
未安装时 import 本模块不报错，调用处理函数才抛 ``ImageProcessError``。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any


class ImageProcessError(Exception):
    """图像预处理失败（依赖缺失或图像无法解码）。"""


def _cv2() -> Any:
    try:
        import cv2
    except ImportError as exc:
        raise ImageProcessError(
            "缺少 opencv-python：请先 pip install -r requirements-cv.txt"
        ) from exc
    return cv2


def _np() -> Any:
    try:
        import numpy
    except ImportError as exc:
        raise ImageProcessError(
            "缺少 numpy：请先 pip install -r requirements-cv.txt"
        ) from exc
    return numpy


@dataclass
class PreprocessResult:
    """预处理产物：原图、灰度、二值（墨迹=白）、透视矫正后的二值图。"""

    original: Any
    gray: Any
    binary: Any
    corrected: Any


def load_image(image_bytes: bytes) -> Any:
    """从字节流解码图像（BGR）；失败抛 ImageProcessError。"""
    cv2, np = _cv2(), _np()
    data = np.frombuffer(image_bytes, dtype=np.uint8)
    img = cv2.imdecode(data, cv2.IMREAD_COLOR)
    if img is None:
        raise ImageProcessError("无法解码图像字节流（不是合法图片格式）")
    return img


def to_grayscale(img: Any) -> Any:
    """转灰度图。"""
    cv2 = _cv2()
    if img.ndim == 2:
        return img
    return cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)


def denoise(gray: Any) -> Any:
    """中值滤波去噪（对手绘扫描的椒盐噪声有效且保边）。

    3×3 中值会把 1px 细线整条抹掉——窗口 9 个像素里只有 1~2 个是墨，中值取到背景，
    细线直接消失，后续检测就是「一个形状都认不出」。所以先比滤波前后的墨迹量，
    掉得太多说明是细线图，宁可不滤波也不能把线洗掉。
    """
    cv2, np = _cv2(), _np()
    filtered = cv2.medianBlur(gray, 3)
    before = float(np.count_nonzero(gray < 128))
    after = float(np.count_nonzero(filtered < 128))
    if before and after < 0.6 * before:
        return gray
    return filtered


def binarize(gray: Any) -> Any:
    """自适应二值化：墨迹为白（255）、背景为黑，适应光照不均。"""
    cv2 = _cv2()
    return cv2.adaptiveThreshold(
        gray, 255, cv2.ADAPTIVE_THRESH_GAUSSIAN_C, cv2.THRESH_BINARY_INV, 31, 10
    )


def correct_perspective(img: Any) -> Any:
    """透视矫正：找最大四边形轮廓（纸张边缘）做 warpPerspective。

    找不到明显四边形时退化为最小外接矩形旋转矫正；仍失败则原样返回。
    """
    cv2, np = _cv2(), _np()
    gray = to_grayscale(img)
    blurred = cv2.GaussianBlur(gray, (5, 5), 0)
    edges = cv2.Canny(blurred, 50, 150)
    edges = cv2.dilate(edges, np.ones((3, 3), np.uint8), iterations=1)
    contours, _ = cv2.findContours(edges, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    if not contours:
        return img
    largest = max(contours, key=cv2.contourArea)
    if cv2.contourArea(largest) < 0.2 * img.shape[0] * img.shape[1]:
        return img
    peri = cv2.arcLength(largest, True)
    approx = cv2.approxPolyDP(largest, 0.02 * peri, True)
    if len(approx) == 4:
        src = approx.reshape(4, 2).astype(np.float32)
    else:
        rect = cv2.minAreaRect(largest)
        src = cv2.boxPoints(rect).astype(np.float32)
    width = int(max(np.linalg.norm(src[0] - src[1]), np.linalg.norm(src[2] - src[3])))
    height = int(max(np.linalg.norm(src[1] - src[2]), np.linalg.norm(src[3] - src[0])))
    if width < 10 or height < 10:
        return img
    dst = np.array([[0, 0], [width - 1, 0], [width - 1, height - 1], [0, height - 1]], dtype=np.float32)
    src = _order_points(src)
    matrix = cv2.getPerspectiveTransform(src, dst)
    return cv2.warpPerspective(img, matrix, (width, height))


def _order_points(points: Any) -> Any:
    """把四个角点排成 左上/右上/右下/左下 顺序。"""
    np = _np()
    rect = np.zeros((4, 2), dtype=np.float32)
    total = points.sum(axis=1)
    rect[0] = points[np.argmin(total)]
    rect[2] = points[np.argmax(total)]
    diff = np.diff(points, axis=1)
    rect[1] = points[np.argmin(diff)]
    rect[3] = points[np.argmax(diff)]
    return rect


def preprocess(image_bytes: bytes) -> PreprocessResult:
    """完整预处理流水线：解码 → 透视矫正 → 灰度 → 去噪 → 二值化。"""
    original = load_image(image_bytes)
    corrected = correct_perspective(original)
    gray = denoise(to_grayscale(corrected))
    binary = binarize(gray)
    return PreprocessResult(original=original, gray=gray, binary=binary, corrected=corrected)


__all__ = [
    "PreprocessResult", "ImageProcessError", "load_image", "to_grayscale",
    "denoise", "binarize", "correct_perspective", "preprocess",
]