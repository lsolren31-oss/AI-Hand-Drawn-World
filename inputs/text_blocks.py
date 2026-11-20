"""文字块 → 节点种子（OCR 辅助通道）。

解决的场景：**框线太淡/断笔太多，轮廓法认不出节点，但字认得出来**。
实测样本（717×547 铅笔手绘）里内孔通道只认出 1 个真框，OCR 却稳定框出 19 处文字。
既然"字在这里"，节点就必然在这一带——于是用文字块直接当节点种子上报。

定位是**降级通道**：只用在内孔/填充块通道认出的节点不足 3 个时，
且与已识别形状按重叠度去重（有真实轮廓的优先，因为它能喂给连线检测做挖空）。

不追求"把那个框画出来"：实测这类样本的框线在二值图上是断的（投影剖面也无峰），
硬找轮廓只会得到一堆笔画碎片（汉字轮廓本身）。宁可承认"位置知道、形状不知道"，
把 kind 按文字语义猜（含问号→判断，开始/结束→圆角），并在 provenance 里标注低置信度。
"""

from __future__ import annotations

from dataclasses import dataclass

from inputs.image_processor import _np
from inputs.shape_detector import DetectedShape
from inputs.text_recognizer import TextRegion, is_noise_token

#: 判断分支上的标签，不是节点
BRANCH_LABELS = frozenset(
    {"是", "否", "y", "n", "yes", "no", "对", "错", "true", "false", "t", "f"}
)

#: 起始/终止语义（决定 START / END）
_START_WORDS = ("开始", "起点", "开始啦", "start")
_END_WORDS = ("结束", "终点", "end")

#: 判断语义（决定 CONDITION）
_CONDITION_HINTS = ("是否", "判断", "吗", "?", "？")

#: 单行文字的最小边长：低于这个尺寸基本是标点或笔画碎片
_MIN_SIDE = 8


@dataclass(frozen=True)
class TextSeed:
    """一个节点候选（由一行或多行文字合并而来）。"""

    text: str
    bbox: tuple[int, int, int, int]
    score: float

    @property
    def center(self) -> tuple[float, float]:
        """种子中心点。"""
        x, y, w, h = self.bbox
        return x + w / 2.0, y + h / 2.0


def split_regions(regions: list[TextRegion]) -> tuple[list[TextSeed], list[TextSeed]]:
    """把 OCR 区域拆成（节点文字候选, 分支标签）。

    分支标签必须剔掉：它们贴在连线中点上，混进节点会造成「一条边上冒出个节点」。
    "是否登录" 这类含"是否"的长文本不是分支标签——只有整条等于 是/否/Y/N 才算。
    """
    nodes: list[TextSeed] = []
    labels: list[TextSeed] = []
    for region in regions:
        text = region.text.strip()
        if is_noise_token(text):
            continue
        x, y, w, h = region.bbox
        if w < _MIN_SIDE or h < _MIN_SIDE:
            continue
        seed = TextSeed(text=text, bbox=region.bbox, score=region.score)
        if text.lower() in BRANCH_LABELS:
            labels.append(seed)
        else:
            nodes.append(seed)
    return nodes, labels


def merge_multiline(seeds: list[TextSeed]) -> list[TextSeed]:
    """把同一节点内的多行文字合并（如「背景」+「可触摸?」= 一个节点）。

    合并条件卡得很死，因为**过度合并比不合并更糟**：曾把「是否登录 / 是 / 拍照颗」
    整列粘成一个节点，节点数直接少两个。所以要求：
    - 纵向相邻（间隙 ≤ 上方行高的 0.45 倍），
    - 横向基本对齐（重叠 ≥ 较窄者宽度的 60%），
    - 两行高度接近（±40%），
    - 合并后总行数 ≤ 3、总高 ≤ 3 倍中位行高。
    """
    if not seeds:
        return []
    heights = sorted(s.bbox[3] for s in seeds)
    median_h = heights[len(heights) // 2]

    ordered = sorted(seeds, key=lambda s: (s.bbox[1], s.bbox[0]))
    groups: list[list[TextSeed]] = []
    for seed in ordered:
        for group in groups:
            head = group[-1]
            hx, hy, hw, hh = head.bbox
            sx, sy, sw, sh = seed.bbox
            overlap = min(hx + hw, sx + sw) - max(hx, sx)
            gap = sy - (hy + hh)
            similar_height = abs(sh - hh) <= 0.4 * max(sh, hh)
            if (
                similar_height
                and -0.3 * hh <= gap <= 0.45 * hh
                and overlap >= 0.6 * min(hw, sw)
                and len(group) < 3
            ):
                y0, y1 = min(hy, sy), max(hy + hh, sy + sh)
                if y1 - y0 <= 3 * median_h:  # 合并后别长成一列
                    group.append(seed)
                    break
        else:
            groups.append([seed])

    merged: list[TextSeed] = []
    for group in groups:
        x0 = min(s.bbox[0] for s in group)
        y0 = min(s.bbox[1] for s in group)
        x1 = max(s.bbox[0] + s.bbox[2] for s in group)
        y1 = max(s.bbox[1] + s.bbox[3] for s in group)
        merged.append(
            TextSeed(
                text="".join(s.text for s in group),
                bbox=(x0, y0, x1 - x0, y1 - y0),
                score=min(s.score for s in group),
            )
        )
    return sorted(merged, key=lambda s: (s.bbox[1], s.bbox[0]))


def kind_from_text(text: str) -> str:
    """按文字语义猜形状类别：圆角（起止）/ 菱形（判断）/ 矩形（处理）。

    只用于 OCR 通道——正常通道的 kind 来自轮廓几何，不要用这个覆盖它。
    """
    lowered = text.strip().lower()
    if any(word in lowered for word in _START_WORDS + _END_WORDS):
        return "rounded_rect"
    if any(hint in lowered for hint in _CONDITION_HINTS):
        return "diamond"
    return "rectangle"


def to_shapes(
    regions: list[TextRegion],
    image_shape: tuple[int, int],
    pad_ratio: float = 0.5,
    width_factor: float = 2.5,
    base_confidence: float = 0.3,
) -> tuple[list[DetectedShape], list[TextSeed]]:
    """OCR 区域 → DetectedShape 列表（附分支标签，供连线检测复用）。

    Args:
        regions: OCR 带坐标结果。
        image_shape: (height, width)，用于把包围盒裁进图内。
        pad_ratio: 上下留白 = 文字高度 × 该比例。
        width_factor: 节点宽度上限 = 中位文字高度 × 该倍数。**必须限宽**：OCR 的
            文本行会把"→创意→"这种带箭头的整行框在一起（实测 246px 宽），
            直接按文字框当节点会把左右相邻的节点一起吞掉。
        base_confidence: 该通道置信度上限——它没有轮廓证据，不应高于几何通道。

    Returns:
        (节点形状列表, 分支标签列表)
    """
    height, width = image_shape[:2]
    nodes, labels = split_regions(regions)
    merged = merge_multiline(nodes)
    if not merged:
        return [], labels

    heights = sorted(seed.bbox[3] for seed in merged)
    median_h = max(8, heights[len(heights) // 2])
    max_width = int(median_h * width_factor)

    shapes: list[DetectedShape] = []
    for seed in merged:
        x, y, w, h = seed.bbox
        # 过宽的行（字+箭头混在一起）向中心收窄，避免吞掉邻居
        if w > max_width:
            center_x = x + w / 2.0
            x = int(center_x - max_width / 2.0)
            w = max_width
        pad = max(4, int(h * pad_ratio))
        bx, by = max(0, x - pad), max(0, y - pad)
        bw = min(width - bx, w + 2 * pad)
        bh = min(height - by, h + 2 * pad)
        if bw <= 0 or bh <= 0:
            continue
        # 矩形轮廓是给连线检测「挖空」用的：不挖掉节点区域，节点自身的
        # 文字笔画会被当成连线笔画端到端匹配，凭空长出假边。
        contour = _np().array(
            [[[bx, by]], [[bx + bw, by]], [[bx + bw, by + bh]], [[bx, by + bh]]]
        )
        shapes.append(
            DetectedShape(
                kind=kind_from_text(seed.text),
                bbox=(bx, by, int(bw), int(bh)),
                center=(bx + bw / 2.0, by + bh / 2.0),
                confidence=min(base_confidence, seed.score),
                contour=contour,
            )
        )
    return shapes, labels


def overlap_ratio(a: tuple[int, int, int, int], b: tuple[int, int, int, int]) -> float:
    """交集面积 / 较小者面积；用来判断两个候选是不是同一个节点。"""
    ax, ay, aw, ah = a
    bx, by, bw, bh = b
    ix = min(ax + aw, bx + bw) - max(ax, bx)
    iy = min(ay + ah, by + bh) - max(ay, by)
    if ix <= 0 or iy <= 0:
        return 0.0
    inter = ix * iy
    return inter / max(1, min(aw * ah, bw * bh))


def merge_with_shapes(
    shapes: list[DetectedShape],
    text_shapes: list[DetectedShape],
    threshold: float = 0.35,
    text_threshold: float = 0.25,
) -> tuple[list[DetectedShape], int]:
    """把 OCR 种子并入已识别形状：重叠则丢弃（保留有真实轮廓的那个）。

    两类比较用不同阈值：
    - 与**几何形状**比较用 ``threshold``（0.35）——几何框更紧，容忍度可以高些；
    - 与**另一个文字种子**比较用更严的 ``text_threshold``（0.25）——文字框两两
      重叠很常见（同一节点的两行字、框住"是"的同时蹭到了箭头），不严就会
      把同一个节点报两遍。

    Returns:
        (合并后的形状列表, 新增个数)
    """
    existing = [s for s in shapes if s.kind != "arrow"]
    geometry_count = len(existing)
    added = 0
    result = list(shapes)
    for candidate in text_shapes:
        duplicated = False
        for index, other in enumerate(existing):
            limit = text_threshold if index >= geometry_count else threshold
            if overlap_ratio(candidate.bbox, other.bbox) >= limit:
                duplicated = True
                break
        if duplicated:
            continue
        result.append(candidate)
        existing.append(candidate)
        added += 1
    return result, added


__all__ = [
    "BRANCH_LABELS",
    "TextSeed",
    "kind_from_text",
    "merge_multiline",
    "merge_with_shapes",
    "overlap_ratio",
    "split_regions",
    "to_shapes",
]
