"""界面节点库对应的工具适配器（C5 → A7 扩展点）。

``interface/node_catalog.py`` 里那些"看起来像 AI 产品"的节点（LLM / Agent /
知识检索 / 问题分类器 / 文档提取 / 参数提取 / 迭代 / 循环）在 IR 里都是
``TOOL_CALL``，靠 ``params["tool"]`` 找到本文件里的实现。这一层不做新契约：

* 每个适配器签名都是冻结的 ``(node, ctx) -> Any``；
* 失败抛 ``AdapterError``，由调度器决定重试 / 走 TRY / 中止；
* **写回变量**：适配器把产出同时写进 ``params["output_var"]`` 指定的变量，
  这样下游 ``{answer}`` 才拿得到 —— IR 不规定"结果放哪"，由适配器自己定。

## 没有 LLM 也能演示

``_answer()`` 是唯一的模型入口：``settings.llm_ready`` 为假时不发请求，
返回一段**带明确标记**的占位文本（``[未配置 LLM]`` 开头），而不是编一个像模像样的答案。
把 ``.env`` 里的 ``LLM_API_KEY`` 填上，同一张图立刻走真模型，页面/IR/代码都不用动。
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

from config import get_settings
from engines.tool_adapters import AdapterError, has_adapter, register_adapter
from ir.flow_ir import Node
from ir.registry import ExecutionContext

__all__ = [
    "agent_adapter",
    "agent_knowledge_adapter",
    "classifier_adapter",
    "doc_extract_adapter",
    "install",
    "iteration_adapter",
    "knowledge_adapter",
    "llm_adapter",
    "loop_adapter",
    "param_extract_adapter",
]

#: 占位回答的前缀。看到这行字就说明"这一步没真的调模型"，不会被误当成结果।
STUB_MARK = "[未配置 LLM]"

#: 知识检索默认目录：放几个 .md / .txt 进去就能被召回，不需要建索引。
KNOWLEDGE_DIR = Path(__file__).resolve().parents[2] / "data" / "knowledge"


# ==================== 小工具 ====================


def _text(node: Node, *keys: str, default: str = "") -> str:
    """按顺序取第一个非空参数（IR 里同一语义常有多个同义键）。"""
    for key in keys:
        value = node.params.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    return default


def _var_name(node: Node, default: str = "result") -> str:
    return _text(node, "output_var", default=default)


def _fill(template: str, ctx: ExecutionContext) -> str:
    """把 ``{变量名}`` 换成当前变量值；找不到的原样保留。

    保留而不是替换成空串：模板里写了 ``{answer}`` 却因为上一步没产出而变成空白，
    用户根本看不出哪一步断了。
    """
    if "{" not in template:
        return template

    def repl(match: re.Match[str]) -> str:
        name = match.group(1).strip()
        if name in ctx.variables:
            return str(ctx.variables[name])
        return match.group(0)

    return re.sub(r"\{([A-Za-z_][A-Za-z0-9_]*)\}", repl, template)


def _remember(ctx: ExecutionContext, node: Node, value: Any) -> Any:
    """把产出写进 output_var 并返回原值。"""
    ctx.variables[_var_name(node)] = value
    return value


def _context_block(node: Node, ctx: ExecutionContext) -> str:
    names = [n.strip() for n in _text(node, "context").split(",") if n.strip()]
    if not names:
        return ""
    lines = [f"{name}: {ctx.variables.get(name, '（未定义）')}" for name in names]
    return "已知上下文：\n" + "\n".join(lines)


def _answer(node: Node, ctx: ExecutionContext, *, system: str, user: str, purpose: str) -> str:
    """唯一的模型入口：配了就真调，没配就返回带标记的占位文本。"""
    settings = get_settings()
    if not settings.llm_ready:
        return (
            f"{STUB_MARK} 这一步（{purpose}）没有真的调用模型。"
            f"填好 .env 里的 LLM_API_KEY 后重跑即可。\n"
            f"——收到的提示词：\n{system}\n{user}"
        )
    from llm.client import LLMClient, LLMError  # noqa: PLC0415 - 只在真调时拉起

    try:
        return LLMClient(settings).chat(
            [{"role": "system", "content": system}, {"role": "user", "content": user}]
        )
    except LLMError as exc:
        raise AdapterError(f"节点 {node.id} 调用模型失败：{exc}") from exc


# ==================== AI 节点 ====================


def llm_adapter(node: Node, ctx: ExecutionContext) -> Any:
    """LLM：SYSTEM + 用户输入 → 文本，写进 ``output_var``。"""
    system = _fill(_text(node, "system", default="你是一个严谨的助手。"), ctx)
    context = _context_block(node, ctx)
    if context:
        system = f"{system}\n\n{context}"
    user = _fill(_text(node, "user") or "{query}", ctx)
    text = _answer(node, ctx, system=system, user=user, purpose="LLM 生成")
    return _remember(ctx, node, text)


def agent_adapter(node: Node, ctx: ExecutionContext) -> Any:
    """Agent：在 SYSTEM 里带上可用工具清单，让模型自己组织步骤。"""
    instruction = _fill(_text(node, "instruction", default="完成用户的请求。"), ctx)
    tools = _text(node, "tools", default="http")
    system = (
        "你是一个可以调用工具的 Agent。可用工具：" + tools + "。\n"
        "先说明你要做什么，再给出结果；不确定就直说不知道。"
    )
    text = _answer(node, ctx, system=system, user=instruction, purpose="Agent 执行")
    return _remember(ctx, node, text)


def knowledge_adapter(node: Node, ctx: ExecutionContext) -> Any:
    """知识检索：在 ``data/knowledge/`` 里做关键词召回（不建索引、不联网）。

    关键词取查询里的中英文词与数字，按命中次数排序取前 Top-K 段。
    没有知识库目录时返回空列表 + 一句说明，而不是编内容。
    """
    query = _fill(_text(node, "query", default=""), ctx)
    try:
        top_k = max(1, min(10, int(_text(node, "top_k", default="3"))))
    except ValueError:
        top_k = 3

    terms = [t for t in re.split(r"[\s,，。？?！!、:：;；]+", query) if len(t) >= 2]
    chunks: list[dict[str, Any]] = []
    if KNOWLEDGE_DIR.is_dir() and terms:
        for path in sorted(KNOWLEDGE_DIR.glob("*")):
            if path.suffix.lower() not in {".md", ".txt"}:
                continue
            try:
                body = path.read_text(encoding="utf-8")
            except OSError:
                continue
            for para in re.split(r"\n\s*\n", body):
                hit = sum(para.count(term) for term in terms)
                if hit:
                    chunks.append({"source": path.name, "text": para.strip()[:400], "score": hit})
    chunks.sort(key=lambda item: item["score"], reverse=True)
    result = chunks[:top_k]
    return _remember(ctx, node, result)


def agent_knowledge_adapter(node: Node, ctx: ExecutionContext) -> Any:
    """Agent 知识检索：先召回，再让模型基于片段作答。"""
    knowledge_adapter(node, ctx)
    chunks = ctx.variables.get(_var_name(node)) or []
    passages = "\n\n".join(f"[{item['source']}] {item['text']}" for item in chunks) or "（没有召回到内容）"
    question = _fill(_text(node, "query", default=""), ctx)
    text = _answer(
        node,
        ctx,
        system="只根据下面的资料回答问题；资料里没有就说没有。\n\n" + passages,
        user=question,
        purpose="知识问答",
    )
    return _remember(ctx, node, text)


def _pick_class(node: Node, ctx: ExecutionContext, raw: str, classes: list[str]) -> str:
    """分类：有模型用模型，没模型就按关键词命中数投票。"""
    if get_settings().llm_ready:
        text = _answer(
            node,
            ctx,
            system="只输出一个类别名，不要解释。可选：" + " / ".join(classes),
            user=raw,
            purpose="问题分类",
        )
        for name in classes:
            if name in text:
                return name
        return classes[0]
    scored = {name: raw.count(name) for name in classes}
    best = max(scored, key=lambda name: scored[name])
    return best if scored[best] else classes[0]


def classifier_adapter(node: Node, ctx: ExecutionContext) -> Any:
    """问题分类器：返回命中的类别名，写进 ``output_var``（默认 label）。"""
    raw = _fill(_text(node, "input", "query", default=""), ctx)
    classes = [c.strip() for c in _text(node, "classes", default="其他").split(",") if c.strip()]
    if not raw:
        raise AdapterError(f"节点 {node.id}(classifier) 的输入为空，无法分类")
    return _remember(ctx, node, _pick_class(node, ctx, raw, classes or ["其他"]))


def doc_extract_adapter(node: Node, ctx: ExecutionContext) -> Any:
    """文档提取：按字段清单从文本里取信息，返回 dict。

    没配模型时用"键：值"的行内匹配兜底（``标题：xxx`` 这种格式很常见），
    取不到的字段给空串 —— 保持"字段齐全"的形状，下游不用判空。
    """
    raw = _fill(_text(node, "source", "text", default=""), ctx)
    fields = [f.strip() for f in _text(node, "fields", default="").split(",") if f.strip()]
    if not raw or not fields:
        raise AdapterError(f"节点 {node.id}(doc_extract) 需要 source 与 fields")

    if get_settings().llm_ready:
        text = _answer(
            node,
            ctx,
            system='只输出 JSON 对象，键是给定字段，值是原文里的内容；找不到就填空串。'
                   "字段：" + "、".join(fields),
            user=raw,
            purpose="文档字段抽取",
        )
        match = re.search(r"\{.*\}", text, re.S)
        if match:
            try:
                return _remember(ctx, node, json.loads(match.group(0)))
            except json.JSONDecodeError:
                pass

    found: dict[str, str] = {}
    for field in fields:
        hit = re.search(rf"{re.escape(field)}\s*[:：]\s*([^\n]*)", raw)
        found[field] = hit.group(1).strip() if hit else ""
    return _remember(ctx, node, found)


def param_extract_adapter(node: Node, ctx: ExecutionContext) -> Any:
    """参数提取：照 schema 里的键从文本里抽值。"""
    raw = _fill(_text(node, "text", "source", default=""), ctx)
    schema_raw = _text(node, "schema", default="{}")
    try:
        schema = json.loads(schema_raw)
    except json.JSONDecodeError as exc:
        raise AdapterError(f"节点 {node.id}(param_extract) 的 schema 不是合法 JSON：{exc}") from exc
    if not isinstance(schema, dict) or not schema:
        raise AdapterError(f"节点 {node.id}(param_extract) 的 schema 必须是非空 JSON 对象")

    if get_settings().llm_ready:
        text = _answer(
            node,
            ctx,
            system="只输出 JSON 对象，键固定为：" + "、".join(schema) + "；缺的填空串。",
            user=raw,
            purpose="参数抽取",
        )
        match = re.search(r"\{.*\}", text, re.S)
        if match:
            try:
                return _remember(ctx, node, json.loads(match.group(0)))
            except json.JSONDecodeError:
                pass

    out: dict[str, str] = {}
    for key in schema:
        hit = re.search(rf"{re.escape(key)}\s*[=:：]\s*([^\s,，;；]+)", raw)
        out[key] = hit.group(1) if hit else ""
    return _remember(ctx, node, out)


# ==================== 流程控制类 ====================


def iteration_adapter(node: Node, ctx: ExecutionContext) -> Any:
    """迭代：把列表逐项绑到循环变量，每轮执行一条赋值语句。

    工作流是 DAG，**没有"循环体子图"**，所以这里只支持一条赋值语句作为每轮动作；
    要跑多步就把它们合成一条（或用多个节点）。
    """
    source = _fill(_text(node, "over", default=""), ctx)
    if not source:
        raise AdapterError(f"节点 {node.id}(iteration) 缺少 over")
    try:
        items = list(ctx.evaluate(source))
    except Exception as exc:  # noqa: BLE001 - 求值失败要给出是哪个表达式
        raise AdapterError(
            f"节点 {node.id}(iteration) 的 over 求值失败：{source} → {type(exc).__name__}: {exc}"
        ) from exc

    var = _text(node, "as_var", default="item")
    body = _text(node, "body", default="")
    if not body:
        raise AdapterError(f"节点 {node.id}(iteration) 缺少 body")
    for item in items:
        ctx.variables[var] = item
        ctx.assign(body)

    # 输出取 output_var 的**最终值**（通常是累加结果），而不是循环变量。
    # 直接写 ``ctx.variables[var]`` 会把 ``total = total + i`` 的结果盖成最后一个 i。
    out = _var_name(node)
    if out not in ctx.variables:
        ctx.variables[out] = ctx.variables.get(var)
    return ctx.variables[out]


def loop_adapter(node: Node, ctx: ExecutionContext) -> Any:
    """循环：条件成立就重复执行 ``body``，最多 ``max_rounds`` 轮。"""
    expr = _text(node, "expr", "cond", default="")
    body = _text(node, "body", default="")
    if not expr or not body:
        raise AdapterError(f"节点 {node.id}(loop) 需要 expr 与 body")
    try:
        rounds = max(1, min(100, int(_text(node, "max_rounds", default="10"))))
    except ValueError:
        rounds = 10

    ran = 0
    for _ in range(rounds):
        try:
            if not bool(ctx.evaluate(expr)):
                break
        except Exception as exc:  # noqa: BLE001 - 表达式坏了要说清是哪一条
            raise AdapterError(
                f"节点 {node.id}(loop) 的条件求值失败：{expr} → {type(exc).__name__}: {exc}"
            ) from exc
        ctx.assign(body)
        ran += 1
    return _remember(ctx, node, ran)


# ==================== 注册 ====================

_ADAPTERS = {
    "llm": llm_adapter,
    "agent": agent_adapter,
    "knowledge": knowledge_adapter,
    "agent_knowledge": agent_knowledge_adapter,
    "classifier": classifier_adapter,
    "doc_extract": doc_extract_adapter,
    "param_extract": param_extract_adapter,
    "iteration": iteration_adapter,
    "loop": loop_adapter,
}


def install() -> None:
    """登记到适配器注册表（幂等）。由 ``builtin.install()`` 一并调用。"""
    for name, adapter in _ADAPTERS.items():
        if not has_adapter(name):
            register_adapter(name, adapter)
