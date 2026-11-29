"""工作流节点库（C5）。

这一层**只管"画布上有哪些节点、每个节点要填什么"**，不碰执行。
它把界面上的 20 多个节点（LLM / 知识检索 / 代码执行 / HTTP 请求 …）翻译成
IR 里**已经存在**的 15 种 ``NodeKind``，所以：

* ``ir/flow_ir.py`` 的 v1.0 契约一个字都不用改（那条是冻结的）；
* 执行器 / 调度器 / 代码生成器不用认识"LLM 节点"这种新词；
* 界面上想列多少种节点，只是往 ``SPECS`` 里加一条。

映射规则（``kind`` + ``fixed`` + ``fields``）：

======  ============  ==========================================================
界面节点  IR kind       参数怎么落
======  ============  ==========================================================
LLM      TOOL_CALL     ``tool="llm"``，模型 / SYSTEM 提示词 / 上下文 / 输出变量
代码执行  PROCESS       ``assign``（一条赋值语句；IR 的 PROCESS 就是"算一次"）
变量聚合  JOIN          ``join_key`` —— IR 里"等全部前驱"本来就是这个语义
条件分支  CONDITION     出边自动打成 True / False，不需要用户自己填
开始/结束 START / END  无参数
======  ============  ==========================================================

``SPECS`` 是**唯一来源**：页面、组件、测试都从这里取。加一个节点只改这一个文件
（外加 ``engines/tool_adapters/studio.py`` 里给它一个适配器，如果它要调外部能力）。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from ir.flow_ir import NodeKind

__all__ = [
    "BY_KEY",
    "FIELDS_BY_KIND",
    "GROUP_ORDER",
    "SPECS",
    "NodeSpec",
    "SpecField",
    "build_params",
    "card_of",
    "groups",
    "missing_required",
    "search",
    "spec",
]


# ---------------------------------------------------------------- 结构


@dataclass(frozen=True)
class SpecField:
    """节点配置面板里的一个输入项。

    ``widget`` ∈ text / textarea / select / toggle。刻意只留这四种：
    每多一种，页面和组件就多一份"这个控件怎么渲染、怎么回填"的分支，
    而节点配置里真正需要的就这四类。
    """

    key: str
    label: str
    widget: str = "text"
    default: Any = ""
    options: tuple[str, ...] = ()
    hint: str = ""
    required: bool = False


@dataclass(frozen=True)
class NodeSpec:
    key: str
    name: str
    group: str
    glyph: str
    tone: str
    kind: NodeKind
    summary: str
    desc: str
    fields: tuple[SpecField, ...] = ()
    #: 注入到 ``params`` 的固定键值（``tool="llm"`` 这类），用户不填
    fixed: tuple[tuple[str, str], ...] = ()
    beta: bool = False

    def default_params(self) -> dict[str, Any]:
        params = dict(self.fixed)
        for item in self.fields:
            if item.widget == "toggle":
                params[item.key] = bool(item.default)
            elif item.default not in ("", None):
                params[item.key] = item.default
        return params


GROUP_ORDER: tuple[str, ...] = ("节点", "问题理解", "逻辑", "转换", "工具", "端")


# ---------------------------------------------------------------- 节点表


SPECS: tuple[NodeSpec, ...] = (
    # ---------------- 端 ----------------
    NodeSpec(
        "start", "开始", "端", "▶", "slate", NodeKind.START,
        "流程入口", "每张图有且只有一个开始节点，执行从这里开始。",
    ),
    NodeSpec(
        "end", "结束", "端", "■", "slate", NodeKind.END,
        "流程出口", "执行到结束节点即终止，后面的节点不会再跑。",
    ),
    # ---------------- 节点（AI 与输出） ----------------
    NodeSpec(
        "agent", "Agent", "节点", "AG", "violet", NodeKind.TOOL_CALL,
        "自主调用工具完成一段任务",
        "给一段指令和一个可用工具清单，由模型自己决定调几次工具。"
        "执行走 `studio.agent` 适配器；没配 LLM 时返回带标记的占位结果。",
        fields=(
            SpecField("instruction", "指令", "textarea",
                      hint="用一句话说清它要完成什么，例如：根据标题写一段 80 字摘要",
                      required=True),
            SpecField("tools", "可用工具", "text", default="http",
                      hint="逗号分隔，例如 http,echo；仅作提示，实际调用仍受白名单约束"),
            SpecField("output_var", "输出变量", "text", default="result"),
        ),
        fixed=(("tool", "agent"),),
        beta=True,
    ),
    NodeSpec(
        "llm", "LLM", "节点", "AI", "violet", NodeKind.TOOL_CALL,
        "调用大模型生成文本",
        "填 SYSTEM 提示词与用户输入，模型返回的文本写进输出变量。"
        "上下文里选中的变量会随提示词一起传进去。",
        fields=(
            SpecField("model", "模型", "select", default="跟随全局配置",
                      options=("跟随全局配置", "qwen3.7-max", "gpt-4o-mini",
                               "deepseek-chat", "gpt-4.1-mini")),
            SpecField("system", "SYSTEM", "textarea",
                      hint="在这里写角色与规则；用 {变量名} 插入上下文变量",
                      required=True),
            SpecField("user", "用户输入", "textarea",
                      hint="留空则用上一步的输出；也可以直接写 {query}"),
            SpecField("context", "上下文变量", "text",
                      hint="逗号分隔的变量名，会拼进提示词，例如 query,history"),
            SpecField("output_var", "输出变量", "text", default="answer"),
            SpecField("structured", "结构化输出", "toggle", default=False),
        ),
        fixed=(("tool", "llm"),),
    ),
    NodeSpec(
        "knowledge", "知识检索", "节点", "KB", "cyan", NodeKind.TOOL_CALL,
        "从知识库里取相关片段",
        "按查询词在知识库里召回 Top-K 片段，结果写进输出变量。"
        "本地没有向量库，执行时走关键词召回（`studio.knowledge`）。",
        fields=(
            SpecField("query", "查询内容", "textarea", hint="可以写 {query} 引用上游变量",
                      required=True),
            SpecField("top_k", "Top K", "text", default="3"),
            SpecField("output_var", "输出变量", "text", default="chunks"),
        ),
        fixed=(("tool", "knowledge"),),
    ),
    NodeSpec(
        "agent_knowledge", "Agent 知识检索", "节点", "AK", "violet", NodeKind.TOOL_CALL,
        "先召回再让 Agent 组织答案",
        "知识检索 + Agent 的组合节点：先取片段，再交给模型归纳成一个答案。",
        fields=(
            SpecField("query", "查询内容", "textarea", required=True),
            SpecField("top_k", "Top K", "text", default="3"),
            SpecField("output_var", "输出变量", "text", default="answer"),
        ),
        fixed=(("tool", "agent_knowledge"),),
        beta=True,
    ),
    NodeSpec(
        "output", "输出", "节点", "↗", "emerald", NodeKind.OUTPUT,
        "把变量作为流程结果",
        "求值后写进 `ExecutionResult.outputs`，是这张图对外交付的东西。",
        fields=(
            SpecField("expr", "输出内容", "text", default="answer",
                      hint="表达式或变量名，例如 answer / total * 2", required=True),
        ),
    ),
    # ---------------- 问题理解 ----------------
    NodeSpec(
        "classifier", "问题分类器", "问题理解", "?", "amber", NodeKind.TOOL_CALL,
        "把输入分到预设类别",
        "给若干类别，模型判断输入属于哪一类，结果写进输出变量，"
        "再用「条件分支」按类别走不同路径。",
        fields=(
            SpecField("input", "输入", "textarea", hint="可以写 {query}", required=True),
            SpecField("classes", "类别", "text", default="咨询,投诉,其他",
                      hint="逗号分隔，越短越准", required=True),
            SpecField("output_var", "输出变量", "text", default="label"),
        ),
        fixed=(("tool", "classifier"),),
    ),
    # ---------------- 逻辑 ----------------
    NodeSpec(
        "branch", "条件分支", "逻辑", "IF", "amber", NodeKind.CONDITION,
        "按条件走两条路之一",
        "出边自动标 True / False 各一条（IR 的 S009 要求恰好两条），不用自己填标签。",
        fields=(
            SpecField("expr", "条件表达式", "text", default="len(answer) > 0",
                      hint="一个布尔表达式，例如 score >= 60", required=True),
        ),
    ),
    NodeSpec(
        "human", "人工介入", "逻辑", "☺", "pink", NodeKind.HUMAN,
        "挂起等人工确认",
        "执行到这里会暂停，界面上出现「通过 / 驳回」，确认后继续。",
        fields=(
            SpecField("prompt", "提示语", "textarea", default="请确认是否继续",
                      hint="给审批人看的说明", required=True),
        ),
    ),
    NodeSpec(
        "iteration", "迭代", "逻辑", "↻", "cyan", NodeKind.TOOL_CALL,
        "对列表里每一项跑一遍",
        "把列表逐项取出、绑定到循环变量，再执行一条赋值语句。"
        "工作流是 DAG，所以迭代次数由列表长度决定，不写「不满足就再跑一次」。",
        fields=(
            SpecField("over", "列表表达式", "text", default="chunks",
                      hint="求值结果应是列表，例如 items / range(1, 5)", required=True),
            SpecField("as_var", "循环变量", "text", default="item"),
            SpecField("body", "每轮执行", "text", default="total = total + item",
                      hint="一条赋值语句，可用循环变量", required=True),
            SpecField("output_var", "输出变量", "text", default="total"),
        ),
        fixed=(("tool", "iteration"),),
    ),
    NodeSpec(
        "loop", "循环", "逻辑", "⟳", "cyan", NodeKind.TOOL_CALL,
        "条件成立就重复执行",
        "最多跑 N 轮，每轮执行一条赋值语句，条件不再成立或到上限即停。",
        fields=(
            SpecField("expr", "继续条件", "text", default="n > 0", required=True),
            SpecField("body", "每轮执行", "text", default="n = n - 1", required=True),
            SpecField("max_rounds", "最大轮数", "text", default="10"),
        ),
        fixed=(("tool", "loop"),),
    ),
    NodeSpec(
        "parallel", "并行分支", "逻辑", "⇉", "blue", NodeKind.PARALLEL,
        "同时分发多条分支",
        "可以连出任意多条边；要收回来时用「变量聚合器」（JOIN）等齐。",
    ),
    NodeSpec(
        "try", "异常捕获", "逻辑", "!", "pink", NodeKind.TRY,
        "失败时走 error 边",
        "后续节点抛错时转走 `error` 类型的边，用来做补偿或降级。",
    ),
    # ---------------- 转换 ----------------
    NodeSpec(
        "code", "代码执行", "转换", "</>", "blue", NodeKind.PROCESS,
        "跑一段赋值语句",
        "IR 的「处理」节点语义就是**算一次并写回变量**，所以这里写一条赋值语句；"
        "需要多步就拆成多个节点。",
        fields=(
            SpecField("assign", "赋值语句", "textarea", default="total = 1",
                      hint="例如 total = total + 1 / items = [x for x in chunks]",
                      required=True),
        ),
    ),
    NodeSpec(
        "template", "模板转换", "转换", "{}", "cyan", NodeKind.PROCESS,
        "用模板拼一段文本",
        "把上游变量填进模板生成字符串（f-string 写法）。",
        fields=(
            SpecField("assign", "模板", "textarea",
                      default='answer = f"共 {len(chunks)} 条结果"',
                      hint='按 f-string 写，例如 summary = f"标题：{title}"', required=True),
        ),
    ),
    NodeSpec(
        "aggregator", "变量聚合器", "转换", "⊕", "amber", NodeKind.JOIN,
        "等齐并行分支后合流",
        "所有前驱都完成后才继续；`join_key` 相同的聚合器共用一组等待条件。",
        fields=(
            SpecField("join_key", "汇合组", "text", default="g1",
                      hint="同一组用同一个值", required=True),
        ),
    ),
    NodeSpec(
        "doc_extract", "文档提取器", "转换", "DOC", "emerald", NodeKind.TOOL_CALL,
        "从文本里抽取字段",
        "按给定字段清单从一段文本里提取结构化信息，返回 JSON。",
        fields=(
            SpecField("source", "文本来源", "textarea", hint="变量名或原文，例如 text",
                      required=True),
            SpecField("fields", "要抽取的字段", "text", default="标题,日期,金额",
                      required=True),
            SpecField("output_var", "输出变量", "text", default="doc"),
        ),
        fixed=(("tool", "doc_extract"),),
    ),
    NodeSpec(
        "assign", "变量赋值", "转换", "=", "slate", NodeKind.PROCESS,
        "给一个变量赋值",
        "比「代码执行」更窄的写法：只做一次赋值，参数就一个。",
        fields=(
            SpecField("assign", "赋值", "text", default="status = '完成'",
                      hint="例如 status = '完成'", required=True),
        ),
    ),
    NodeSpec(
        "param_extract", "参数提取器", "转换", "PX", "violet", NodeKind.TOOL_CALL,
        "按 schema 抽取参数",
        "从自然语言里抽出结构化参数，常接在 Agent 前面做意图解析。",
        fields=(
            SpecField("text", "输入文本", "textarea", required=True),
            SpecField("schema", "参数 schema", "textarea",
                      default='{"city": "城市名", "date": "日期"}',
                      hint="JSON 对象，键是参数名、值是说明", required=True),
            SpecField("output_var", "输出变量", "text", default="params"),
        ),
        fixed=(("tool", "param_extract"),),
    ),
    # ---------------- 工具 ----------------
    NodeSpec(
        "http", "HTTP 请求", "工具", "HTTP", "blue", NodeKind.TOOL_CALL,
        "调一个外部接口",
        "受 `config.http_allowed_hosts` 白名单约束；不在白名单里的域名会直接报错。",
        fields=(
            SpecField("url", "地址", "text", default="https://example.com/api",
                      hint="必须命中白名单", required=True),
            SpecField("method", "方法", "select", default="GET",
                      options=("GET", "POST", "PUT", "DELETE")),
            SpecField("body", "请求体", "textarea",
                      hint="POST 时填 JSON，例如 {\"q\": \"{query}\"}"),
            SpecField("output_var", "输出变量", "text", default="response"),
        ),
        fixed=(("tool", "http"),),
    ),
    NodeSpec(
        "list_op", "列表操作", "工具", "[]", "cyan", NodeKind.PROCESS,
        "对列表做一次变换",
        "排序 / 去重 / 取前 N —— 一条赋值语句就能表达，所以仍然落在 PROCESS。",
        fields=(
            SpecField("assign", "操作", "textarea", default="items = sorted(chunks)[:3]",
                      required=True),
        ),
    ),
    NodeSpec(
        "delay", "延时等待", "工具", "⏱", "slate", NodeKind.WAIT,
        "等一会儿再继续",
        "上限 10 秒（再长界面会被当成卡死）。",
        fields=(
            SpecField("seconds", "秒数", "text", default="1", required=True),
        ),
    ),
    NodeSpec(
        "subflow", "子流程", "工具", "⊞", "slate", NodeKind.SUBFLOW,
        "调用另一张图",
        "把另一个项目 / 存档当作子流程跑一遍，返回值写进输出变量。",
        fields=(
            SpecField("ref", "子流程 id", "text", hint="存档里的 project id", required=True),
        ),
    ),
)


BY_KEY: dict[str, NodeSpec] = {item.key: item for item in SPECS}

#: kind → 该 kind 下所有节点（页面按 IR 类型分组时用）
FIELDS_BY_KIND: dict[NodeKind, tuple[NodeSpec, ...]] = {}
for _spec in SPECS:
    FIELDS_BY_KIND[_spec.kind] = (*FIELDS_BY_KIND.get(_spec.kind, ()), _spec)


# ---------------------------------------------------------------- 查询


def spec(key: str) -> NodeSpec | None:
    """按 key 取节点定义；未知 key 返回 ``None``（不抛，组件传脏值不该白屏）。"""
    return BY_KEY.get(key)


def groups() -> list[tuple[str, list[NodeSpec]]]:
    """按 ``GROUP_ORDER`` 分组；空组不返回。"""
    out: list[tuple[str, list[NodeSpec]]] = []
    for name in GROUP_ORDER:
        items = [item for item in SPECS if item.group == name]
        if items:
            out.append((name, items))
    return out


def search(query: str) -> list[NodeSpec]:
    """按名字 / 说明 / 分组 / IR kind 做一次朴素匹配。

    不做模糊评分：节点库只有二十几条，用户搜的是"http""llm"这种明确的词，
    带排序权重的搜索反而会把精确命中的排到第二。
    """
    text = (query or "").strip().lower()
    if not text:
        return list(SPECS)
    return [
        item
        for item in SPECS
        if text in item.name.lower()
        or text in item.desc.lower()
        or text in item.group.lower()
        or text in item.kind.value.lower()
        or text in item.key
    ]


# ---------------------------------------------------------------- 参数


def build_params(item: NodeSpec, values: dict[str, Any]) -> dict[str, Any]:
    """把配置面板的值拼成 IR 的 ``node.params``。

    规则：
    * ``fixed`` 先铺底（``tool="llm"`` 这类不能由用户改）；
    * 空字符串 / 全空白不写进去 —— IR 里"有这个键但值是空"会绕过必填校验，
      到执行时才炸；
    * 开关一律写成 ``True``/``False``，不写 ``"true"`` 字符串。
    """
    params: dict[str, Any] = dict(item.fixed)
    for field in item.fields:
        raw = values.get(field.key, field.default)
        if field.widget == "toggle":
            params[field.key] = bool(raw)
            continue
        text = "" if raw is None else str(raw).strip()
        if text:
            params[field.key] = text
    return params


def missing_required(item: NodeSpec, values: dict[str, Any]) -> list[str]:
    """哪些必填项还空着（返回 label，直接能拼进错误提示）。"""
    out: list[str] = []
    for field in item.fields:
        if not field.required:
            continue
        raw = values.get(field.key, field.default)
        if field.widget == "toggle":
            continue
        if not str(raw or "").strip():
            out.append(field.label)
    return out


def card_of(item: NodeSpec, params: dict[str, Any], label: str = "") -> dict[str, Any]:
    """节点在画布上的样子：标题、副标题、图标、颜色。

    副标题取"最能说明这个节点在干什么"的那个参数：LLM 显示模型、
    HTTP 显示地址、代码执行显示赋值语句的首行。都没填就退回节点的默认说明。
    """
    subtitle = item.summary
    for key in ("model", "url", "assign", "expr", "instruction", "query", "tool"):
        value = params.get(key)
        if isinstance(value, str) and value.strip():
            subtitle = " ".join(value.split())
            break
    if len(subtitle) > 46:
        subtitle = subtitle[:45] + "…"
    return {
        "key": item.key,
        "title": label or item.name,
        "subtitle": subtitle,
        "glyph": item.glyph,
        "tone": item.tone,
        "kind": item.kind.value,
        "beta": item.beta,
    }

