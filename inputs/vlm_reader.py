"""手绘图读图（VLM 通道，可选）。

**职责边界（写死，别越界）**：
1. 只回答三件事——有哪些节点、每个节点写什么、谁连到谁；
2. **不输出坐标**。实测 VLM 的空间定位不可靠（同一批节点 y 方向系统性偏 18~75px，
   且偏差量不固定，不是简单缩放），坐标一律由 CV 形状 / OCR 文字块提供；
3. **不生成 params / 代码 / 表达式**。那部分继续交给 ``sketch_adapter._build_node``，
   避免模型顺手编出一段跑不通的代码。

为什么需要这一层：手绘样本上 CV 只认出 1 个节点、0 条边（框线断笔），
OCR 字级约 70% 且给不出结构；VLM 能直接读出 12 节点 / 11 边（含"是/否"分支）。
三者互补：CV 给像素证据、OCR 给字、VLM 给结构。

未配置 ``VLM_API_KEY`` / ``VLM_MODEL`` 时不发起任何网络请求，调用方据此走回退路径。
"""

from __future__ import annotations

import base64
import json
import logging
from dataclasses import dataclass, field
from typing import Any

from config import get_settings

logger = logging.getLogger("inputs.vlm_reader")

#: 服务商默认地址（均走 OpenAI 兼容协议）；VLM_BASE_URL 为空时按模型名前缀猜
_PROVIDER_HINTS: tuple[tuple[str, str], ...] = (
    ("deepseek", "https://api.deepseek.com"),
    ("qwen", "https://dashscope.aliyuncs.com/compatible-mode/v1"),
    ("glm", "https://open.bigmodel.cn/api/paas/v4"),
    ("doubao", "https://ark.cn-beijing.volces.com/api/v3"),
    ("gpt", "https://api.openai.com/v1"),
    ("moonshot", "https://api.moonshot.cn/v1"),
)

#: 认得的节点类型；与 IR 的 NodeKind 对齐
VALID_KINDS = ("START", "END", "CONDITION", "PROCESS", "INPUT", "OUTPUT")

SYSTEM_PROMPT = """你是手绘流程图的结构化专家。用户给你一张手绘（铅笔/圆珠笔、可能潦草、
线框不闭合、有涂改）的流程图照片，你要把它读成机器可用的结构。

只做三件事：找出有哪些节点、每个节点写的是什么、谁连到谁。

规则（必须遵守）：
1. 只报图上真实存在的东西。看不清就标低 confidence，绝对不要"为了完整"编造节点或连线。
2. 节点 kind 只能取：START（开始/起点）、END（结束/终点）、CONDITION（判断，通常菱形、
   带问号或"是否"）、PROCESS（普通处理步骤）、INPUT（输入）、OUTPUT（输出）。
3. 不需要给坐标，也不要猜坐标——位置由另一个模块负责。
4. 边必须用节点 id 引用，不允许引用不存在的 id，不允许自环。
5. 判断节点的两条出边必须带 label：图上写"是/否"就填"是"/"否"，写"Y/N"就填"Y"/"N"，
   没写就填 null。
6. 手写字容易混淆（例："框"像"颗"、"辑"像"表"、"可触摸交互"被压扁成"可完"）。
   请结合流程图语境推断合理的中文短语，而不是照抄像素形状。
7. 箭头方向要看清：箭头指向的那个节点才是 to。

输出严格 JSON（不要任何解释、不要 markdown 围栏）：
{
  "nodes": [
    {"id": "n1", "kind": "START", "label": "首页", "confidence": 0.9}
  ],
  "edges": [
    {"from": "n1", "to": "n2", "label": null, "confidence": 0.8}
  ],
  "notes": "看不清或存疑的地方写在这里"
}"""


class VLMError(Exception):
    """VLM 调用或解析失败。"""


class VLMNotConfiguredError(VLMError):
    """未配置 VLM_API_KEY / VLM_MODEL 时抛出；调用方应回退到 CV 通道。"""


@dataclass
class SketchNode:
    """VLM 读到的一个节点（无坐标）。"""

    label: str
    kind: str
    confidence: float


@dataclass
class SketchEdge:
    """VLM 读到的一条边，端点用节点下标引用。"""

    source: int
    target: int
    label: str | None = None
    confidence: float = 0.5


@dataclass
class SketchReading:
    """一张图的完整读数。"""

    nodes: list[SketchNode] = field(default_factory=list)
    edges: list[SketchEdge] = field(default_factory=list)
    notes: str = ""


def _resolve_base_url(model: str, configured: str) -> str:
    """确定 base_url：显式配置优先，否则按模型名前缀猜。"""
    if configured:
        return configured.rstrip("/")
    lowered = model.lower()
    for prefix, url in _PROVIDER_HINTS:
        if prefix in lowered:
            return url
    raise VLMNotConfiguredError(
        f"无法从模型名 {model!r} 推断服务商地址，请设置 VLM_BASE_URL"
    )


def encode_image(image: Any, max_side: int = 1400) -> str:
    """BGR ndarray → data URL；长边压到 max_side 以内（手绘图信息量在 1200px 就到顶）。"""
    from inputs.image_processor import _cv2

    cv2 = _cv2()
    height, width = image.shape[:2]
    longest = max(height, width)
    if longest > max_side:
        scale = max_side / longest
        image = cv2.resize(
            image, (max(1, int(width * scale)), max(1, int(height * scale))),
            interpolation=cv2.INTER_AREA,
        )
    ok, buffer = cv2.imencode(".png", image)
    if not ok:
        raise VLMError("图片编码失败")
    return "data:image/png;base64," + base64.b64encode(buffer.tobytes()).decode()


def parse_reading(data: dict[str, Any]) -> SketchReading:
    """把模型输出的 dict 规整成 SketchReading（校验 id 引用、剔除自环与非法类型）。"""
    raw_nodes = data.get("nodes")
    if not isinstance(raw_nodes, list) or not raw_nodes:
        raise VLMError(f"VLM 输出里没有 nodes：{json.dumps(data, ensure_ascii=False)[:200]}")

    nodes: list[SketchNode] = []
    index_of: dict[str, int] = {}
    for index, item in enumerate(raw_nodes):
        if not isinstance(item, dict):
            continue
        label = str(item.get("label") or "").strip()
        if not label:
            continue  # 没文字又没内容的节点无法参与后续构建
        kind = str(item.get("kind") or "PROCESS").upper()
        if kind not in VALID_KINDS:
            kind = "PROCESS"
        try:
            confidence = float(item.get("confidence", 0.5))
        except (TypeError, ValueError):
            confidence = 0.5
        key = str(item.get("id") or f"n{index}")
        index_of[key] = len(nodes)
        nodes.append(SketchNode(label=label, kind=kind, confidence=max(0.0, min(1.0, confidence))))

    edges: list[SketchEdge] = []
    for item in data.get("edges") or []:
        if not isinstance(item, dict):
            continue
        source = index_of.get(str(item.get("from")))
        target = index_of.get(str(item.get("to")))
        if source is None or target is None or source == target:
            continue
        label = item.get("label")
        label = str(label).strip() if label else None
        try:
            confidence = float(item.get("confidence", 0.5))
        except (TypeError, ValueError):
            confidence = 0.5
        edges.append(
            SketchEdge(source=source, target=target, label=label or None, confidence=confidence)
        )

    if not nodes:
        raise VLMError("VLM 没有解析出任何有效节点")
    return SketchReading(nodes=nodes, edges=edges, notes=str(data.get("notes") or ""))



#: 模型可能不认的可选请求参数：报错里提到哪个就从请求里去掉哪个重试。
_OPTIONAL_PARAMS = ("temperature", "enable_thinking")


def _drop_rejected_param(payload: dict[str, Any], error_text: str) -> str | None:
    """从错误响应里认出"被拒的参数"，把它从 payload 里删掉，返回参数名。"""
    lowered = error_text.lower()
    for key in _OPTIONAL_PARAMS:
        if key in lowered and key in payload:
            payload.pop(key)
            return key
    return None

def read_sketch(image: Any, settings: Any | None = None) -> SketchReading:
    """调用 VLM 读图，返回结构化读数。

    Args:
        image: BGR ndarray（已做透视矫正的图即可）。
        settings: 可选配置快照，缺省取全局配置。

    Raises:
        VLMNotConfiguredError: 没配 key 或模型名——调用方应回退到 CV 通道。
        VLMError: 网络、HTTP、JSON 解析失败。
    """
    conf = settings or get_settings()
    if not conf.vlm_ready:
        raise VLMNotConfiguredError("未配置 VLM_API_KEY / VLM_MODEL，跳过 VLM 通道")

    model = conf.vlm_model
    base = _resolve_base_url(model, conf.vlm_base_url)
    image_url = encode_image(image, getattr(conf, "vlm_max_side", 1400))

    payload = {
        "model": model,
        "messages": [
            {"role": "system", "content": SYSTEM_PROMPT},
            {
                "role": "user",
                "content": [
                    {"type": "image_url", "image_url": {"url": image_url}},
                    {"type": "text", "text": "请把这张手绘流程图读成 JSON。"},
                ],
            },
        ],
        "temperature": 0.1,
    }
    if getattr(conf, "vlm_disable_thinking", True):
        # 读图是"看一眼说结构"，不需要长链条推理。开着思考时实测 90~130 秒，
        # 关掉后 1~2 秒——这直接决定用户是在等结果还是在怀疑程序卡死。
        payload["enable_thinking"] = False
    headers = {
        "Authorization": f"Bearer {conf.vlm_api_key}",
        "Content-Type": "application/json",
    }

    import requests

    def _post(body: dict[str, Any]) -> Any:
        """发一次请求；网络层异常统一包成 VLMError。"""
        try:
            return requests.post(
                f"{base}/chat/completions",
                json=body,
                headers=headers,
                timeout=conf.vlm_timeout,
            )
        except requests.RequestException as exc:
            raise VLMError(f"VLM 请求失败：{type(exc).__name__}: {exc}") from exc

    response = _post(payload)
    # 兼容性兜底：新模型会直接拒收某些可选参数（如 kimi-k3 报
    # "Parameter 'temperature'=0.1 is not supported" / 不认 enable_thinking）。
    # 报错提到哪个就去掉哪个重试——否则整条 VLM 通道对这类模型是 100% 失败，
    # 而它恰恰是断笔手绘的唯一救兵。
    for _ in range(len(_OPTIONAL_PARAMS)):
        if response.status_code != 400:
            break
        dropped = _drop_rejected_param(payload, response.text)
        if dropped is None:
            break
        logger.warning("VLM 模型 %s 不接受 %s，去掉该参数后重试", model, dropped)
        response = _post(payload)
    if response.status_code != 200:
        raise VLMError(f"VLM 返回 HTTP {response.status_code}：{response.text[:300]}")

    try:
        content = response.json()["choices"][0]["message"]["content"]
    except (KeyError, IndexError, ValueError) as exc:
        raise VLMError(f"VLM 响应结构异常：{response.text[:300]}") from exc

    from llm.client import LLMError, extract_json

    try:
        data = extract_json(content)
    except LLMError as exc:
        raise VLMError(f"VLM 输出不是合法 JSON：{exc}") from exc

    reading = parse_reading(data)
    logger.info(
        "VLM 读图完成 model=%s 节点=%d 边=%d", model, len(reading.nodes), len(reading.edges)
    )
    return reading


def _similarity(a: str, b: str) -> float:
    """两个短语的相似度（0~1）。用于把 VLM 的纠正文字对回 OCR 的原始文字。"""
    from difflib import SequenceMatcher

    if not a or not b:
        return 0.0
    if a == b:
        return 1.0
    return SequenceMatcher(None, a, b).ratio()


def _monotonic_pairs(nodes: list[int], boxes: list[tuple[int, int, int, int]]) -> dict[int, tuple[int, int, int, int]]:
    """两个都按阅读顺序排好的序列做**保序**配对；证据多于节点时等距取样。

    为什么保序：VLM 输出的节点顺序与文字簇的顺序都来自同一张图的阅读顺序，
    这是唯一可靠的共有信息（VLM 没有坐标）。不保序地按最近距离贪心，
    会在节点密集处反复抢同一个框。
    """
    if not nodes or not boxes:
        return {}
    if len(boxes) <= len(nodes):
        step = len(nodes) / len(boxes)
        return {nodes[min(len(nodes) - 1, int(i * step))]: box for i, box in enumerate(boxes)}
    step = len(boxes) / len(nodes)
    return {node: boxes[min(len(boxes) - 1, int(i * step))] for i, node in enumerate(nodes)}


def align_positions(
    reading: SketchReading,
    regions: list[Any],
    shapes: list[Any],
    image_shape: tuple[int, int],
    *,
    min_score: float = 0.45,
    hints: list[tuple[int, int, int, int]] | None = None,
) -> tuple[list[tuple[int, int, int, int]], list[bool]]:
    """给 VLM 的节点找"像素证据"来确定位置。

    VLM 的坐标不可信（实测 y 偏 18~75px），但它给的文字是纠过错的；
    OCR 的文字有错但**位置很准**。于是用"文字相似度 + 距离"给每个节点找最佳证据：
    对得上就用 OCR/CV 的框，对不上就退回按图片比例估的位置，并标记未对齐。

    两阶段匹配（顺序很重要）：

    1. **文字证据**：按相似度降序一对一贪心分配（先保证"说得准"的配上）；
    2. **无文字证据**（CV 形状 + ``hints`` 文字簇）：剩下的节点按阅读顺序保序配对。
       ``hints`` 是"没有识别出文字、但确定有字"的区域（如未装 OCR 时的文字块聚类），
       它让位置在完全没有 OCR 时也能落地——否则只能退回网格，图会与原图完全不像。

    Args:
        reading: VLM 读数。
        regions: OCR 文字区域（TextRegion，可空）。
        shapes: CV 检测到的形状（有真实轮廓的优先，可空）。
        image_shape: (height, width)。
        min_score: 文字匹配阈值；低于此值视为没对上。
        hints: 无文字的位置候选（bbox 列表，按阅读顺序）。

    Returns:
        (每个节点的 bbox 列表, 每个节点是否对齐到真实证据)
    """
    height, width = image_shape[:2]
    text_evidence: list[tuple[str, tuple[int, int, int, int]]] = [
        (str(getattr(region, "text", "")), tuple(region.bbox)) for region in regions or []
    ]
    free_evidence: list[tuple[int, int, int, int]] = [
        tuple(shape.bbox) for shape in shapes or [] if getattr(shape, "contour", None) is not None
    ]
    free_evidence.extend(tuple(box) for box in hints or [])

    total = len(reading.nodes)
    positions: list[tuple[int, int, int, int] | None] = [None] * total
    aligned: list[bool] = [False] * total

    # 阶段 1：文字证据，按分数降序一对一分配
    scored: list[tuple[float, int, int]] = []
    for index, node in enumerate(reading.nodes):
        for ev_index, (text, _box) in enumerate(text_evidence):
            if not text:
                continue
            similarity = _similarity(node.label, text)
            if similarity >= min_score:
                scored.append((similarity, index, ev_index))
    scored.sort(reverse=True)
    used_evidence: set[int] = set()
    for _similarity_score, index, ev_index in scored:
        if positions[index] is not None or ev_index in used_evidence:
            continue
        positions[index] = text_evidence[ev_index][1]
        aligned[index] = True
        used_evidence.add(ev_index)

    # 阶段 2：无文字证据按阅读顺序保序配对
    pending = [index for index in range(total) if positions[index] is None]
    boxes = sorted(
        free_evidence,
        key=lambda box: (box[1] + box[3] / 2.0, box[0] + box[2] / 2.0),
    )
    for index, box in _monotonic_pairs(pending, boxes).items():
        positions[index] = box
        aligned[index] = True

    # 阶段 3：仍然没对上证据的，插到前后已定位节点的中间（保持阅读顺序，不叠不飘）
    known = [(index, box) for index, box in enumerate(positions) if box is not None]
    for index in range(total):
        if positions[index] is not None:
            continue
        before = [item for item in known if item[0] < index]
        after = [item for item in known if item[0] > index]
        if before and after:
            near, far = before[-1][1], after[0][1]
            x = (near[0] + far[0]) / 2.0
            y = (near[1] + far[1]) / 2.0
        elif before:
            near = before[-1][1]
            x, y = near[0], near[1] + 70.0
        elif after:
            near = after[0][1]
            x, y = near[0], near[1] - 70.0
        else:  # 一个证据都没有：居中，交给人工校正
            x, y = width / 2.0 - 45.0, height * (index + 0.5) / max(1, total)
        positions[index] = (int(x), int(y), 90, 40)

    return positions, aligned  # type: ignore[return-value]


__all__ = [
    "VALID_KINDS",
    "SketchEdge",
    "SketchNode",
    "SketchReading",
    "VLMError",
    "VLMNotConfiguredError",
    "align_positions",
    "encode_image",
    "parse_reading",
    "read_sketch",
]
