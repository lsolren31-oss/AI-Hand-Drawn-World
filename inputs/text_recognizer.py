"""节点文字识别（B10）：PaddleOCR 惰性接入。

paddleocr / paddlepaddle 为可选重依赖（requirements-cv.txt，numpy<2）。
未安装时 import 本模块不报错；调用识别才抛 ``OCRError``，
sketch_adapter 捕获后降级为空文字（手绘结果本就 needs_review=True）。
"""

from __future__ import annotations

import logging
from typing import Any

logger = logging.getLogger("inputs.text_recognizer")


class OCRError(Exception):
    """OCR 不可用或识别失败。"""


class TextRecognizer:
    """PaddleOCR 单例封装：首次调用才初始化模型（避免 import 期副作用）。"""

    def __init__(self, lang: str = "ch") -> None:
        """指定识别语言；模型延迟到首次调用才加载。"""
        self._lang = lang
        self._ocr: Any = None

    def _ensure_ocr(self) -> Any:
        if self._ocr is None:
            try:
                from paddleocr import PaddleOCR
            except ImportError as exc:
                raise OCRError(
                    "缺少 paddleocr：请先 pip install -r requirements-cv.txt"
                ) from exc
            try:
                self._ocr = PaddleOCR(use_angle_cls=True, lang=self._lang, show_log=False)
            except Exception as exc:
                raise OCRError(f"PaddleOCR 初始化失败：{exc}") from exc
        return self._ocr

    def recognize(self, image: Any) -> str:
        """识别整幅图（BGR ndarray 或图片路径），返回拼接后的文本。"""
        ocr = self._ensure_ocr()
        try:
            result = ocr.ocr(image, cls=True)
        except Exception as exc:
            raise OCRError(f"OCR 识别失败：{exc}") from exc
        return self._join_lines(result)

    def recognize_region(self, image: Any, bbox: tuple[int, int, int, int], pad: int = 4) -> str:
        """识别指定包围盒内的文字（节点内文字提取）。"""
        x, y, w, h = bbox
        height, width = image.shape[:2]
        x0, y0 = max(0, x - pad), max(0, y - pad)
        x1, y1 = min(width, x + w + pad), min(height, y + h + pad)
        if x1 <= x0 or y1 <= y0:
            return ""
        return self.recognize(image[y0:y1, x0:x1])

    @staticmethod
    def _join_lines(result: Any) -> str:
        lines: list[str] = []
        for page in result or []:
            for item in page or []:
                try:
                    text, score = item[1][0], float(item[1][1])
                except (TypeError, IndexError, ValueError):
                    continue
                if score >= 0.5 and text.strip():
                    lines.append(text.strip())
        return " ".join(lines)


#: 进程级共享识别器（模型加载昂贵，只初始化一次）
_DEFAULT_RECOGNIZER: TextRecognizer | None = None


def get_recognizer(lang: str = "ch") -> TextRecognizer:
    """取共享 TextRecognizer 实例。"""
    global _DEFAULT_RECOGNIZER
    if _DEFAULT_RECOGNIZER is None:
        _DEFAULT_RECOGNIZER = TextRecognizer(lang)
    return _DEFAULT_RECOGNIZER


def recognize_text(image: Any) -> str:
    """便捷函数：识别整幅图文字。"""
    return get_recognizer().recognize(image)


__all__ = ["TextRecognizer", "OCRError", "get_recognizer", "recognize_text"]