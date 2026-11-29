"""节点文字识别（B10）：PaddleOCR 惰性接入，兼容 2.x / 3.x 两套 API。

paddleocr / paddlepaddle 为可选重依赖（requirements-cv.txt、requirements-ocr-gpu.txt）。
未安装时 import 本模块不报错；调用识别才抛 ``OCRError``，
sketch_adapter 捕获后降级为空文字（手绘结果本就 needs_review=True）。

设计要点：
1. **版本无关**：3.x 用 ``predict()`` + ``OCRResult``（dict 式），2.x 用 ``ocr()`` + 嵌套 list。
   这里自动探测，两套返回结构都能解析——避免"换个版本就静默返回空串"。
2. **不许静默失败**：遇到认不出的返回结构（例如将来 4.x 改字段名）直接抛 ``OCRError``，
   而不是让 ``_join_lines`` 走 except 分支吐空字符串。
3. **Windows 必须关 oneDNN**：Paddle 3.x 在 Windows CPU 上走 mkldnn 会抛
   ``ConvertPirAttribute2RuntimeAttribute not support``，故 CPU 路径默认 ``enable_mkldnn=False``。
"""

from __future__ import annotations

import logging
import os
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

logger = logging.getLogger("inputs.text_recognizer")

#: 纯符号噪声——OCR 会把箭头、装饰线当成"文字"返回（实测样本里的 ↓ → 都会被检出）。
#: 整条只由这些字符组成时直接丢弃，避免把 "↓" 当成节点标题。
_NOISE_CHARS = set("↓↑←→↔⇄⇅↕↔|/\\-_=~·.,;:!?()[]{}<>《》〈〉「」『』\"'`^*&%#@$")

#: 两端需要剥掉的箭头/装饰符（内部符号保留，如 "n > 0"）。
_TRIM_CHARS = "↓↑←→↔⇄⇅↕→ "

#: 最低置信度；低于此值视作噪声（保持历史行为，见 test_recognizer_join_lines_filters_low_score）
MIN_SCORE = 0.5


class OCRError(Exception):
    """OCR 不可用或识别失败。"""


@dataclass(frozen=True)
class TextRegion:
    """一段带坐标的识别结果（文字 + 置信度 + 包围盒）。

    手绘链路里坐标比文字本身更有用：文字块的位置就是节点位置，
    边的中点上是否压着一个"是/否"就是分支标签的判据。
    """

    text: str
    score: float
    bbox: tuple[int, int, int, int]  # x, y, w, h

    @property
    def center(self) -> tuple[float, float]:
        """文字块中心点。"""
        x, y, w, h = self.bbox
        return x + w / 2.0, y + h / 2.0


def is_noise_token(text: str) -> bool:
    """整条只由箭头/标点组成的 token 视为噪声（OCR 会把 ↓ → 当文字返回）。"""
    t = text.strip()
    if not t:
        return True
    return all(ch in _NOISE_CHARS or ch.isspace() for ch in t)


def _prefer_gpu() -> bool:
    """是否用 GPU：环境变量 SKETCH_OCR_DEVICE=cpu|gpu 优先，否则看 paddle 是否带 CUDA。"""
    env = os.getenv("SKETCH_OCR_DEVICE", "").strip().lower()
    if env in {"cpu", "gpu"}:
        return env == "gpu"
    try:
        import paddle

        return bool(paddle.device.is_compiled_with_cuda() and paddle.device.cuda.device_count() > 0)
    except Exception:  # 没装 paddle / 编译不带 CUDA / API 变动
        return False


class TextRecognizer:
    """PaddleOCR 单例封装：首次调用才初始化模型（避免 import 期副作用）。"""

    def __init__(self, lang: str = "ch", use_gpu: bool | None = None) -> None:
        """指定识别语言；模型延迟到首次调用才加载。

        Args:
            lang: PaddleOCR 语言代码，默认中文。
            use_gpu: 强制指定设备；None 表示自动（有 CUDA 版 paddle 就用 GPU）。
        """
        self._lang = lang
        self._use_gpu = use_gpu
        self._ocr: Any = None
        self._is_v3: bool = False

    # ------------------------------------------------------------------ 初始化
    def _ensure_ocr(self) -> Any:
        if self._ocr is not None:
            return self._ocr
        try:
            from paddleocr import PaddleOCR
        except ImportError as exc:
            raise OCRError(
                "缺少 paddleocr：请先 pip install -r requirements-cv.txt"
                "（GPU 加速见 requirements-ocr-gpu.txt）"
            ) from exc

        gpu = self._use_gpu if self._use_gpu is not None else _prefer_gpu()
        errors: list[str] = []

        # 3.x 优先：predict 接口、显式设备、可关 oneDNN
        v3_kwargs: dict[str, Any] = {
            "lang": self._lang,
            "device": "gpu" if gpu else "cpu",
            "use_doc_orientation_classify": False,
            "use_doc_unwarping": False,
            # 必须关：方向分类器对正排手写文字帮倒忙——实测同一张图开启后
            # 「创意」被判成 180° 反转读成「音」，还吞掉三行字（有效文本 16 → 13）。
            "use_textline_orientation": False,
            "enable_mkldnn": False,  # Windows + CPU 的 oneDNN 崩溃见模块 docstring
        }
        try:
            self._ocr = PaddleOCR(**v3_kwargs)
            self._is_v3 = True
            return self._ocr
        except (TypeError, ValueError) as exc:
            errors.append(f"3.x 参数不被接受：{exc}")

        # 2.x 兜底：use_angle_cls / use_gpu / show_log
        v2_kwargs: dict[str, Any] = {
            "lang": self._lang,
            "use_angle_cls": True,
            "use_gpu": gpu,
            "show_log": False,
            "enable_mkldnn": False,
        }
        try:
            self._ocr = PaddleOCR(**v2_kwargs)
            self._is_v3 = False
            return self._ocr
        except Exception as exc:  # 2.x 的失败原因五花八门，统一收口
            errors.append(f"2.x 参数不被接受：{exc}")

        raise OCRError("PaddleOCR 初始化失败：" + "；".join(errors))

    # ------------------------------------------------------------------ 识别
    def recognize(self, image: Any) -> str:
        """识别整幅图（BGR ndarray 或图片路径），返回拼接后的文本。"""
        ocr = self._ensure_ocr()
        try:
            if hasattr(ocr, "predict"):  # 3.x（也兼容带 predict 的自定义桩）
                result = ocr.predict(image)
            else:  # 2.x
                result = ocr.ocr(image, cls=True)
        except Exception as exc:
            raise OCRError(f"OCR 识别失败：{exc}") from exc
        return self._join_lines(result)

    def recognize_regions(self, image: Any, min_score: float = MIN_SCORE) -> list[TextRegion]:
        """识别整幅图并**保留坐标**，返回文字区域列表（按阅读顺序：先上后下、先左后右）。

        与 :meth:`recognize` 的区别只在于要不要坐标：只要文字时用前者（少一次装箱），
        需要拿文字位置反推节点/分支标签时用这个。
        """
        ocr = self._ensure_ocr()
        try:
            if hasattr(ocr, "predict"):
                result = ocr.predict(image)
            else:
                result = ocr.ocr(image, cls=True)
        except Exception as exc:
            raise OCRError(f"OCR 识别失败：{exc}") from exc

        pages = [result] if isinstance(result, Mapping) else result
        regions: list[TextRegion] = []
        for page in pages or []:
            if page is None:
                continue
            regions.extend(self._page_regions(page, min_score))
        return sorted(regions, key=lambda r: (r.bbox[1], r.bbox[0]))

    def recognize_region(self, image: Any, bbox: tuple[int, int, int, int], pad: int = 4) -> str:
        """识别指定包围盒内的文字（节点内文字提取）。

        **刻意不放大**。试过把 60×80 的菱形框放大到短边 96px：同一块区域原尺寸直读
        是「手机号校验」（全对），放大后变成「手机号校装」（错一个字）；另一个菱形
        从「是否安装校验」直接变成空串。原因是插值把笔画糊了，检测框反而切歪。

        小区域单独送 OCR 本来就比整页识别准——没有旁边几十个字干扰。要提升
        小字识别率，正确方向是让用户给更大的图，而不是在这层做超分。
        """
        x, y, w, h = bbox
        height, width = image.shape[:2]
        x0, y0 = max(0, x - pad), max(0, y - pad)
        x1, y1 = min(width, x + w + pad), min(height, y + h + pad)
        if x1 <= x0 or y1 <= y0:
            return ""
        return self.recognize(image[y0:y1, x0:x1])

    # ------------------------------------------------------------------ 解析
    @staticmethod
    def _join_lines(result: Any) -> str:
        """把 2.x 嵌套 list / 3.x OCRResult 统一解析成一行文本。"""
        if not result:
            return ""
        # 3.x 若传入单个 OCRResult（dict 式），包一层
        pages = [result] if isinstance(result, Mapping) else result

        lines: list[str] = []
        for page in pages or []:
            if page is None:
                continue
            lines.extend(TextRecognizer._page_texts(page))
        return " ".join(t for t in lines if t)

    @staticmethod
    def _page_texts(page: Any) -> list[str]:
        """解析单页：3.x 的 rec_texts/rec_scores，或 2.x 的 [box, (text, score)]。"""
        if isinstance(page, Mapping):
            texts = page.get("rec_texts")
            if texts is None:
                # 认不出的结构必须显式报错，绝不静默返回空串
                raise OCRError(f"未知的 OCR 返回结构：keys={list(page)[:8]}")
            scores = page.get("rec_scores") or []
            out: list[str] = []
            for i, text in enumerate(texts):
                score = float(scores[i]) if i < len(scores) else 1.0
                cleaned = TextRecognizer._clean(str(text))
                if score >= MIN_SCORE and cleaned:
                    out.append(cleaned)
            return out

        if not isinstance(page, Sequence) or isinstance(page, (str, bytes)):
            return []

        out = []
        for item in page:
            try:
                text, score = item[1][0], float(item[1][1])
            except (TypeError, IndexError, ValueError):
                continue
            cleaned = TextRecognizer._clean(str(text))
            if score >= MIN_SCORE and cleaned:
                out.append(cleaned)
        return out

    @staticmethod
    def _page_regions(page: Any, min_score: float = MIN_SCORE) -> list[TextRegion]:
        """解析单页并保留坐标：3.x 取 rec_texts+dt_polys，2.x 取 [box, (text, score)]。"""
        regions: list[TextRegion] = []

        if isinstance(page, Mapping):
            texts = page.get("rec_texts")
            if texts is None:
                raise OCRError(f"未知的 OCR 返回结构：keys={list(page)[:8]}")
            scores = page.get("rec_scores") or []
            polys = page.get("dt_polys") or page.get("rec_polys") or []
            for i, text in enumerate(texts):
                score = float(scores[i]) if i < len(scores) else 1.0
                cleaned = TextRecognizer._clean(str(text))
                if score < min_score or not cleaned or i >= len(polys):
                    continue
                bbox = TextRecognizer._poly_bbox(polys[i])
                if bbox is not None:
                    regions.append(TextRegion(cleaned, score, bbox))
            return regions

        if not isinstance(page, Sequence) or isinstance(page, (str, bytes)):
            return []

        for item in page:
            try:
                box, (text, score) = item[0], item[1]
                score = float(score)
            except (TypeError, IndexError, ValueError):
                continue
            cleaned = TextRecognizer._clean(str(text))
            if score < min_score or not cleaned:
                continue
            bbox = TextRecognizer._poly_bbox(box)
            if bbox is not None:
                regions.append(TextRegion(cleaned, score, bbox))
        return regions

    @staticmethod
    def _poly_bbox(poly: Any) -> tuple[int, int, int, int] | None:
        """四点（或多点）多边形 → 轴对齐包围盒。"""
        try:
            np = __import__("numpy")
            points = np.array(poly, dtype=float).reshape(-1, 2)
        except Exception:  # 没有 numpy / 形状怪：直接放弃这一条
            return None
        if points.size == 0:
            return None
        x0, y0 = points[:, 0].min(), points[:, 1].min()
        x1, y1 = points[:, 0].max(), points[:, 1].max()
        return int(x0), int(y0), int(x1 - x0), int(y1 - y0)

    @staticmethod
    def _clean(text: str) -> str:
        """去掉整条形如 "↓" / "→" 的噪声 token，并剥掉两端箭头。"""
        if is_noise_token(text):
            return ""
        return text.strip().strip(_TRIM_CHARS).strip()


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


__all__ = [
    "TextRecognizer",
    "TextRegion",
    "OCRError",
    "is_noise_token",
    "get_recognizer",
    "recognize_text",
]
