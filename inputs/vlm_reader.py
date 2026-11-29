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
6. 先**逐字照抄**，再判断——顺序不能反。手写字容易混淆（例："登录"像"登院"、
   "注册"像"注题"、"是否安装校验"像"星否安装控验"），但正确做法是"看清每一笔，
   再按语境否掉明显不成立的字"，**不是**"按语境猜一个通顺的词"。后者会把
   "提示客户端未安装"改写成"提示客户端已安装"，意思正好相反而看着更顺。
7. 拿不准的字不要糊过去：在 label 里写你有把握的部分，把两种可能写进 notes
   （例：`n7 第三字疑为「码」或「蚂」`），并把该节点 confidence 压到 0.5 以下。
   宁可标成不确定，也不要编一个读起来通顺的标签。
8. 箭头方向要看清：箭头指向的那个节点才是 to。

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


def encode_image(image: Any, max_side: int = 1800) -> str:
    """BGR ndarray → data URL；长边压在 ``max_side`` 以内（<=0 表示原样送出）。

    为什么默认从 1400 提到 1800：手写流程图的字普遍 15~25px 高，压到 1400 时
    手机拍的整页图会把笔画糊在一起，"登录"被读成"登院"这类错误大多出在这一步。
    再往上加（>2400）收益迅速衰减而 token 与耗时线性涨，实测 1800 是拐点。
    """
    from inputs.image_processor import _cv2

    cv2 = _cv2()
    height, width = image.shape[:2]
    longest = max(height, width)
    if max_side and max_side > 0 and longest > max_side:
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

def encode_image_file(raw: bytes, max_side: int = 1800) -> str:
    """整张图片的字节 → data URL（不要求 OpenCV）。

    ``encode_image`` 收的是 cv2 的 BGR ndarray，没装 CV 依赖就用不了；论文插图这条路
    连 cv2 都不想引（渲染器本身零依赖），所以单独给一个吃 bytes 的版本。
    缩图用 Pillow（装了就用），没装就原样送出——一张 4000px 的手机照会明显变慢，
    但结果不会错，比"没装 Pillow 就报错"友好。
    """
    import io

    mime = "image/png" if raw[:8] == b"\x89PNG\r\n\x1a\n" else "image/jpeg"
    if max_side and max_side > 0:
        try:
            from PIL import Image
        except ImportError:
            Image = None  # type: ignore[assignment]
        if Image is not None:
            try:
                image = Image.open(io.BytesIO(raw))
                if max(image.size) > max_side:
                    ratio = max_side / max(image.size)
                    image = image.resize(
                        (max(1, int(image.width * ratio)), max(1, int(image.height * ratio))),
                        Image.LANCZOS,
                    )
                buffer = io.BytesIO()
                image.convert("RGB").save(buffer, format="PNG")
                raw = buffer.getvalue()
                mime = "image/png"
            except (OSError, ValueError):
                pass  # 读不明白就让模型自己去看原图
    return f"data:{mime};base64," + base64.b64encode(raw).decode()


def ask_json(
    system_prompt: str,
    user_text: str,
    image_url: str,
    settings: Any | None = None,
) -> dict[str, Any]:
    """问一次多模态模型，返回解析后的 JSON 对象。

    抽出来的原因：读手绘流程图和读技术路线图草稿共用整条链路（配置检查、服务商地址
    推断、模型拒收可选参数时的重试、JSON 提取），只有 system prompt 不同。放在一处
    维护，免得那套 400 兜底逻辑在两条路上各自漂移。
    """
    conf = settings or get_settings()
    if not conf.vlm_ready:
        raise VLMNotConfiguredError("未配置 VLM_API_KEY / VLM_MODEL，跳过 VLM 通道")

    model = conf.vlm_model
    base = _resolve_base_url(model, conf.vlm_base_url)

    payload: dict[str, Any] = {
        "model": model,
        "messages": [
            {"role": "system", "content": system_prompt},
            {
                "role": "user",
                "content": [
                    {"type": "image_url", "image_url": {"url": image_url}},
                    {"type": "text", "text": user_text},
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
                # 连接与读取分开计时：服务商地址连不上（DNS 黑洞 / 防火墙丢包）时
                # 10 秒就报错重试，而不是让页面转满 180 秒等一个 TCP 握手。
                timeout=(10, conf.vlm_timeout),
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
        return extract_json(content)
    except LLMError as exc:
        raise VLMError(f"VLM 输出不是合法 JSON：{exc}") from exc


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
    # 先查配置再编码：没配 key 时调用方要能立刻回退到 CV 通道，不该先去
    # 折腾一张它根本不会发出去的图（``image`` 甚至可能是 None）。
    if not conf.vlm_ready:
        raise VLMNotConfiguredError("未配置 VLM_API_KEY / VLM_MODEL，跳过 VLM 通道")
    image_url = encode_image(image, getattr(conf, "vlm_max_side", 1400))
    data = ask_json(SYSTEM_PROMPT, "请把这张手绘流程图读成 JSON。", image_url, conf)

    reading = parse_reading(data)
    logger.info(
        "VLM 读图完成 model=%s 节点=%d 边=%d",
        conf.vlm_model, len(reading.nodes), len(reading.edges),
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


def best_similarity(label: str, texts: list[str]) -> float:
    """``label`` 与一组 OCR 文字里的**最佳**相似度；一个都对不上就是 0。

    单独抽出来是因为它的用途是"给人工复核挑可疑格子"：VLM 与 OCR 读法差得远，
    说明这一格至少有一条路读错了 —— 这正是值得人看一眼的地方。
    """
    best = 0.0
    for text in texts:
        best = max(best, _similarity(label, text))
        if best >= 1.0:
            return 1.0
    return best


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
    "best_similarity",
    "encode_image",
    "parse_reading",
    "read_sketch",
]
