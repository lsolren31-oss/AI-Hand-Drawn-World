"""真实门面的降级包装 —— 界面层的默认服务（D9 已切换）。

名字里的 ``Mock`` 是历史遗留：早期它的职责就是"造假数据让 C 先跑起来"。
**D9 之后它默认包着一个真实的 ``services.AppService``**，所有方法都是"先真、失败才演"，
所以现在它的准确身份是「真实引擎 + 兜底」，不是"假数据"。

``MockAppService`` 与 ``AppService`` **方法签名完全一致**，页面层只认它。

## 策略：能真则真，失败才演

| 方法 | 做法 | 理由 |
|---|---|---|
| ``validate`` | 委托 ``AppService.validate`` | 纯本地、毫秒级。造假反而会掩盖真实的 Exxx |
| ``execute`` | 委托 ``AppService.execute`` | 同上。真实事件流回放起来才有说服力 |
| ``generate_tests`` | 委托；``GenerationError`` 原样抛出 | 真报告可用。"域不支持"不是后端没跟上，不能演 |
| ``generate_code`` | 委托，任何异常降级为骨架 | 骨架只在真生成炸了时兜底（页面可看出是骨架） |
| ``create_from_text`` | 先真后演：模型 → 本地剧本 | 真实通道要调 LLM：慢、要 key、断网会白屏（验收第 5 条） |
| ``create_from_image`` | 先真后演：CV/VLM → 本地剧本 | 真实通道更慢，且要 GPU/网络 |
| ``create_from_code`` | 委托；``CodeReadError`` 原样抛出 | 解析不联网、不慢，失败只意味着"这段代码不受支持"。编一张假图会害人 |
| ``save_project`` / ``load_project`` | 委托 ``storage.project_store`` | 存档本来就是 C 自己的活，没必要造假 |

委托失败（``NotImplementedError`` / 任何后端异常）一律降级成脚本数据，
**绝不把栈抛到页面上** —— 演示时后端一个人没跟上，不能带着全场一起看爆炸。

**唯一的例外是 ``GenerationError``**（A9 加入）：它表示"这件事本身做不到"
（workflow 域没有逐用例测试），不是"后端还没写"。对能力边界编一份演示报告，
演示现场被追问就会露馅，所以这一种要原样抛给页面。

## 降级是可观测的（D9 新增）

每次真的走了兜底，都会记进 ``degradations``，侧边栏与页面角标据此显示
"真实引擎"还是"已降级 · 演示数据"。

为什么必须可观测：降级的本质是**静默换了一个数据来源**。演示时如果文字通道
悄悄退回本地关键词表，观众看到的是"模型理解了这句话"，实际是"命中了内置剧本"——
这种误报比直接报错更伤可信度。早期版本更糟：``is_mock`` 恒为 ``True``，
连真模型生成的图也被标成"演示数据"。

## 依赖边界

只 import ``services.AppService``（唯一接缝）、``engines.types``（纯 dataclass 契约，
成员 C 说明书 §9 明确要求按这些字段渲染）与 ``engines.errors``（异常类型，无逻辑）。
**不 import 任何引擎实现**。
"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any, NamedTuple

from engines.types import ExecutionResult, Issue, StepEvent, TestReport
from interface.text_plan import plan_from_text
from ir.flow_ir import (
    Domain,
    FlowGraph,
    Provenance,
    load_graph,
    parse_graph,
)
from services import AppService, GenerationError
from storage import project_store as store

__all__ = ["MockAppService", "fixture_names"]

_log = logging.getLogger(__name__)

#: 仓库根目录（从本文件上溯两级），用来定位 tests/fixtures
_BASE = Path(__file__).resolve().parent.parent
_FIXTURE_DIR = _BASE / "tests" / "fixtures" / "ir"

class _Recipe(NamedTuple):
    """一个内置套路：``core`` 里的词一出现基本就定了意图，``hints`` 只做加权。"""

    name: str
    core: tuple[str, ...]    # 权重 2
    hints: tuple[str, ...]   # 权重 1


#: 关键词 → 样例图。**加权计分，总分 ≥ 2 才算数**（见 ``_match_recipe``）。
#:
#: 为什么分两档：早期是 ``any(k in raw ...)``，句子里凑巧出现一个"判断"就整句
#: 劫持成「判断奇偶数」；改成"命中 ≥2 个词"之后，"判断一个数是不是素数"又只剩
#: 一个"判断"，照样落空。真正的区别是词的**特异性**：`素数` 一出现就该锁定，
#: `判断` 只是语气词。所以核心词记 2 分，辅助词记 1 分。
_TEXT_RECIPES: tuple[_Recipe, ...] = (
    _Recipe("odd_even", ("偶数", "奇数", "奇偶"), ("判断", "整除")),
    # 「1 到」「1到」是范围修饰，不是意图本身：「求 1 到 n 的阶乘」里也有它。
    # 早期把它当核心词，导致这句话和 sum_to_n 打平、靠表格顺序误判成累加。
    _Recipe("sum_to_n", ("累加", "求和", "加到", "的和", "之和"), ("循环", "while", "for", "1 到", "1到")),
    _Recipe("prime", ("素数", "质数"), ("判断", "整除", "prime")),
    _Recipe("factorial", ("阶乘", "factorial"), ("连乘", "递归", "n!")),
    _Recipe("diamond_parallel", ("审批", "并行"), ("工作流", "工具", "调用接口")),
)

#: 加权总分达到多少才承认用户想说的是这个套路
_RECIPE_MIN_SCORE = 2

#: 流程图能用的套路（工作流样例不给流程图用）
_FLOWCHART_RECIPES = frozenset({"odd_even", "sum_to_n", "prime", "factorial"})


def fixture_names() -> list[str]:
    """可用的样例图名（供侧边栏"载入样例"下拉）。"""
    return [recipe.name for recipe in _TEXT_RECIPES]


def _score(raw: str, recipe: _Recipe) -> int:
    text = raw.lower()
    return sum(2 for word in recipe.core if word.lower() in text) + sum(
        1 for word in recipe.hints if word.lower() in text
    )


def _core_hits(raw: str, recipe: _Recipe) -> int:
    """命中了几个核心词（只数个数，不看权重）。同分时用它决胜。"""
    text = raw.lower()
    return sum(1 for word in recipe.core if word.lower() in text)


def _match_recipe(raw: str, allowed: set[str] | frozenset[str] | None = None) -> str | None:
    """按加权得分挑套路，够分才返回图名。

    同分时的顺序：**核心词命中多的赢** → 再平就按 ``_TEXT_RECIPES`` 的先后。
    只比总分是不够的：「求 1 到 n 的阶乘」的"1 到"和"阶乘"各值 2 分，
    谁在前面谁赢，结果得看表格排版——这种隐式规则以后加一条词就会翻车。
    """
    best: tuple[int, int] | None = None
    best_name: str | None = None
    for recipe in _TEXT_RECIPES:
        if allowed is not None and recipe.name not in allowed:
            continue
        score = _score(raw, recipe)
        if best is not None and (score, _core_hits(raw, recipe)) <= best:
            continue
        best, best_name = (score, _core_hits(raw, recipe)), recipe.name
    return best_name if best is not None and best[0] >= _RECIPE_MIN_SCORE else None


def _load_fixture(name: str) -> FlowGraph:
    """读样例图。找不到就抛，让调用方决定降级——静默返回空图会让人以为识别没结果。"""
    return load_graph(_FIXTURE_DIR / f"{name}.flow.json")


class MockAppService:
    """``AppService`` 的真实实现 + 降级兜底（D9 之后的默认服务）。"""

    #: 只保留最近这么多条降级记录：一次演示几十次调用，留全量没意义还占内存。
    _DEGRADATION_KEEP = 20

    def __init__(self, *, backend: AppService | None = None) -> None:
        # 允许注入真实后端（测试里方便），默认自己造一个
        self._backend = backend or AppService()
        self._degradations: list[str] = []
        self._degradation_total = 0

    # ------------------------------------------------------------ 降级记账

    @property
    def degradations(self) -> list[str]:
        """最近若干次降级的说明（新的在后）。空列表 = 本次会话全部走的是真实链路。"""
        return list(self._degradations)

    @property
    def degradation_count(self) -> int:
        """累计降级次数（不因截断而减少）。"""
        return self._degradation_total

    @property
    def is_mock(self) -> bool:
        """当前是否**曾经**用兜底数据顶替过真实结果。

        页面角标据此显示"真实引擎"或"已降级 · 演示数据"。
        注意语义：早期它是恒 ``True`` 的类属性，导致真模型生成的图也被标成
        "演示数据"——误报比不报更伤可信度，所以改成跟着 ``degradations`` 走。
        """
        return self._degradation_total > 0

    def _record(self, channel: str, exc: BaseException | None = None) -> None:
        """记一次降级。``channel`` 用中文短语（会直接显示给用户）。"""
        why = type(exc).__name__ if exc is not None else "后端未实现"
        entry = f"{channel}（{why}）"
        self._degradation_total += 1
        self._degradations.append(entry)
        del self._degradations[: -self._DEGRADATION_KEEP]
        _log.warning("降级到本地兜底：%s", entry)

    # ------------------------------------------------------------ 输入 → IR

    def create_from_text(self, text: str, domain: Domain) -> FlowGraph:
        """真实通道优先，读不懂再退回本地规则。

        顺序是刻意的：``AppService.create_from_text`` 已接上 LLM（``inputs/text_adapter``），
        配了 key 就是"用户说什么就画什么"；没 key 时它自己会回落缓存/模板，
        模板也没命中才抛 ``TextAdapterError``，这时才轮到下面这套关键词 + 公式脚本。

        所以同一份界面代码，**填不填 key 都能跑**，只是"任意描述"的覆盖率不同。
        """
        raw = (text or "").strip()
        try:
            return self._backend.create_from_text(raw, domain)
        except NotImplementedError as exc:
            self._record("文字通道", exc)
        except Exception as exc:  # noqa: BLE001 - 模型抽风不能把页面打挂
            self._record("文字通道", exc)

        lowered = raw.lower()

        if domain == Domain.WORKFLOW:
            if _match_recipe(raw, {"diamond_parallel"}):
                return self._with_provenance(_load_fixture("diamond_parallel"), "text", 0.82)
            return self._with_provenance(self._minimal_workflow(raw), "text", 0.74)

        recipe = _match_recipe(raw, _FLOWCHART_RECIPES)
        if recipe is not None:
            return self._with_provenance(_load_fixture(recipe), "text", 0.9)

        planned = plan_from_text(raw, domain=domain)
        if planned is not None:
            return planned

        if "workflow" in lowered:
            return self._with_provenance(self._minimal_workflow(raw), "text", 0.7)
        # 什么都没读出来：给模板，但**明确标成待校正**，别让人当成识别结果
        return self._with_provenance(
            self._minimal_flowchart(raw), "text", 0.55, needs_review=True
        )

    def create_from_image(self, image_bytes: bytes, domain: Domain) -> FlowGraph:
        """先让真实链路试一次（CV → 可选 VLM），失败才给演示脚本。

        手绘链路的真实形态是"能认出大概、细节要人补"，所以真实结果本身就带
        ``needs_review``；这里的脚本只是最后一道"绝不能白屏"的保险。
        """
        if not image_bytes:
            raise ValueError("没有收到图片数据，请重新上传")
        try:
            return self._backend.create_from_image(image_bytes, domain)
        except NotImplementedError as exc:
            self._record("手绘识别", exc)
        except Exception as exc:  # noqa: BLE001 - 识别失败要给用户看得懂的结果
            self._record("手绘识别", exc)

        if domain == Domain.WORKFLOW:
            base = _load_fixture("diamond_parallel")
            return self._with_provenance(base, "sketch", 0.45, needs_review=True)
        return parse_graph(_sketch_payload())

    def create_from_code(
        self, source: str, domain: Domain, language: str | None = None
    ) -> FlowGraph:
        """代码 → 流程图：**不降级**。

        解析是确定性的、不联网、不慢，所以这里没有"网络不稳"这种可谅解的失败：
        转不出来只有一个原因——这段代码里有流程图表达不了的东西（``break``、``try``、
        属性访问…）。此时编一张"看起来完整"的图给用户，他会拿着它去执行、去演示，
        比一句带行号的报错危险得多。所以原样抛给页面，只记账不兜底。
        """
        try:
            return self._backend.create_from_code(source, domain, language)
        except Exception as exc:  # noqa: BLE001 - 记账后原样抛，界面展示原话
            self._record("代码转图", exc)
            raise

    # ------------------------------------------------------------ 校验 / 执行
    def validate(self, graph: FlowGraph) -> list[Issue]:
        """优先用真实诊断；后端没就绪时用启发式规则兜底。**永不抛异常。**"""
        try:
            return self._backend.validate(graph)
        except NotImplementedError as exc:
            self._record("逻辑诊断", exc)
            return _heuristic_issues(graph)
        except Exception as exc:  # noqa: BLE001 - 界面不能因为诊断挂掉
            self._record("逻辑诊断", exc)
            return _heuristic_issues(graph)

    def execute(
        self,
        graph: FlowGraph,
        inputs: dict | None = None,
        *,
        subflows: dict[str, FlowGraph] | None = None,
    ) -> ExecutionResult:
        """优先真实执行；失败时返回一段"演示事件流"，让页面不至于空着。"""
        try:
            return self._backend.execute(graph, inputs or {}, subflows=subflows)
        except NotImplementedError as exc:
            self._record("执行回放", exc)
            return _scripted_execution(graph, inputs or {})
        except Exception as exc:  # noqa: BLE001 - 后端跑挂了要给用户看得懂的结果
            self._record("执行回放", exc)
            result = _scripted_execution(graph, inputs or {})
            result.success = False
            result.error = f"执行失败：{exc}"
            return result

    # ------------------------------------------------------------ 生成

    def generate_code(self, graph: FlowGraph, language: str = "python") -> str:
        """优先真实生成；真炸了才给带注释的骨架（顶部标明来源，不冒充成品）。

        ``language`` 原样透传给后端 —— 界面选了 C 就必须真给 C，不能悄悄退回 Python
        （用户会拿生成的 .c 去编译，一编就废）。
        """
        try:
            return self._backend.generate_code(graph, language)
        except Exception as exc:  # noqa: BLE001
            self._record("代码生成", exc)
            return _skeleton_code(graph)

    def implement(self, graph: FlowGraph):
        """补全实现：**不降级**。

        这一步要么真补（规则 + 模型），要么如实告诉用户"模型没配/超时了"——
        返回一张假的"已补全"图，会让界面显示"补全成功"而代码里全是占位，
        比失败更误导。所以只兜住意外异常并把它记进降级计数，交回原图。
        """
        try:
            return self._backend.implement(graph)
        except Exception as exc:  # noqa: BLE001
            self._record("补全实现", exc)
            raise

    def generate_tests(self, graph: FlowGraph) -> TestReport:
        """优先真实测试生成；未就绪时给脚本报告。

        ``GenerationError`` 例外，**原样抛给页面**：它表示"这个域就是做不到"
        （例如 workflow 没有逐用例测试），此时给一份编造的报告等于骗人 ——
        演示现场一旦被追问"这条为什么失败"，就没人答得出来。
        只有 ``NotImplementedError`` / 偶发异常才降级成脚本报告（"后端没跟上"）。
        """
        try:
            return self._backend.generate_tests(graph)
        except GenerationError:
            raise
        except Exception as exc:  # noqa: BLE001
            self._record("测试生成", exc)
            return _scripted_report(graph)

    # ------------------------------------------------------------ 存储

    def save_project(self, graph: FlowGraph, name: str) -> str:
        return store.save(graph, name)

    def load_project(self, project_id: str) -> FlowGraph:
        return store.load(project_id)

    # ------------------------------------------------------------ 内部工具

    @staticmethod
    def _with_provenance(
        graph: FlowGraph,
        source: str,
        confidence: float,
        *,
        needs_review: bool = False,
    ) -> FlowGraph:
        """复制一份并改写 provenance（不改原图，样例图对象是共享的）。"""
        return graph.model_copy(
            update={
                "provenance": Provenance(
                    source=source,  # type: ignore[arg-type]
                    confidence=confidence,
                    needs_review=needs_review,
                )
            }
        )

    @staticmethod
    def _minimal_flowchart(text: str) -> FlowGraph:
        """按一句自然语言拼一张能跑通的最小流程图（输入 → 处理 → 输出）。"""
        title = (text or "未命名流程").strip().splitlines()[0][:24]
        return parse_graph(
            {
                "schema_version": "1.0",
                "domain": "flowchart",
                "name": title or "未命名流程",
                "nodes": [
                    {"id": "start", "kind": "START", "label": "开始", "position": {"x": 0, "y": 120}},
                    {
                        "id": "in_x",
                        "kind": "INPUT",
                        "label": "输入 x",
                        "params": {"var": "x"},
                        "position": {"x": 180, "y": 120},
                    },
                    {
                        "id": "calc",
                        "kind": "PROCESS",
                        "label": "y = x * 2",
                        "params": {"assign": "y = x * 2"},
                        "position": {"x": 380, "y": 120},
                    },
                    {
                        "id": "out_y",
                        "kind": "OUTPUT",
                        "label": "输出 y",
                        "params": {"expr": "y"},
                        "position": {"x": 580, "y": 120},
                    },
                    {"id": "end", "kind": "END", "label": "结束", "position": {"x": 760, "y": 120}},
                ],
                "edges": [
                    {"from": "start", "to": "in_x"},
                    {"from": "in_x", "to": "calc"},
                    {"from": "calc", "to": "out_y"},
                    {"from": "out_y", "to": "end"},
                ],
                "variables": {"x": {"type": "int", "default": 3}},
                "provenance": {"source": "text", "confidence": 0.55, "needs_review": True},
            }
        )

    @staticmethod
    def _minimal_workflow(text: str) -> FlowGraph:
        """工作流版最小图：开始 → 调用工具 → 输出 → 结束。"""
        title = (text or "未命名工作流").strip().splitlines()[0][:24]
        return parse_graph(
            {
                "schema_version": "1.0",
                "domain": "workflow",
                "name": title or "未命名工作流",
                "nodes": [
                    {"id": "start", "kind": "START", "label": "开始", "position": {"x": 0, "y": 120}},
                    {
                        "id": "call",
                        "kind": "TOOL_CALL",
                        "label": "调用接口",
                        "params": {"tool": "echo", "value": {"ok": True}},
                        "position": {"x": 220, "y": 120},
                    },
                    {
                        "id": "report",
                        "kind": "OUTPUT",
                        "label": "输出结果",
                        "params": {"expr": "'完成'", "var": "conclusion"},
                        "position": {"x": 460, "y": 120},
                    },
                    {"id": "end", "kind": "END", "label": "结束", "position": {"x": 680, "y": 120}},
                ],
                "edges": [
                    {"from": "start", "to": "call"},
                    {"from": "call", "to": "report"},
                    {"from": "report", "to": "end"},
                ],
                "variables": {},
                "provenance": {"source": "text", "confidence": 0.74, "needs_review": False},
            }
        )


# ---------------------------------------------------------------- 剧本数据


def _sketch_payload() -> dict[str, Any]:
    """"手绘识别"结果：置信度低 + 两条推断边，专门用来演示校正流程。"""
    return {
        "schema_version": "1.0",
        "domain": "flowchart",
        "name": "手绘识图 · 待校正",
        "nodes": [
            {"id": "start", "kind": "START", "label": "开始", "position": {"x": 0, "y": 150}},
            {
                "id": "in_n",
                "kind": "INPUT",
                "label": "输入订单金额",
                "params": {"var": "amount"},
                "position": {"x": 170, "y": 150},
            },
            {
                "id": "cond",
                "kind": "CONDITION",
                "label": "金额 > 200 ?",
                "params": {"expr": "amount > 200"},
                "position": {"x": 370, "y": 150},
            },
            {
                "id": "discount",
                "kind": "PROCESS",
                "label": "打 8 折",
                "params": {"assign": "amount = amount * 0.8"},
                "position": {"x": 590, "y": 60},
            },
            {
                "id": "out",
                "kind": "OUTPUT",
                "label": "输出实付",
                "params": {"expr": "amount"},
                "position": {"x": 590, "y": 250},
            },
            {"id": "end", "kind": "END", "label": "结束", "position": {"x": 810, "y": 150}},
        ],
        "edges": [
            {"from": "start", "to": "in_n"},
            {"from": "in_n", "to": "cond", "inferred": True},
            {"from": "cond", "to": "discount", "label": "True", "type": "conditional"},
            {"from": "cond", "to": "out", "label": "False", "type": "conditional"},
            {"from": "discount", "to": "out", "inferred": True},
            {"from": "out", "to": "end"},
        ],
        "variables": {"amount": {"type": "float", "default": 0.0}},
        "provenance": {"source": "sketch", "confidence": 0.42, "needs_review": True},
    }


def _heuristic_issues(graph: FlowGraph) -> list[Issue]:
    """真实诊断未就绪时的兜底规则：只看得到"肉眼可见"的几类问题。

    刻意不假装比真实实现聪明 —— 这里只覆盖孤立节点、不可达、终点缺失三种。
    """
    issues: list[Issue] = []
    known = {n.id for n in graph.nodes}
    has_in = {e.to for e in graph.edges}
    has_out = {e.from_ for e in graph.edges}

    for node in graph.nodes:
        if node.kind.value in {"START", "END"}:
            continue
        if node.id not in has_in and node.id not in has_out:
            issues.append(
                Issue(
                    node_id=node.id,
                    severity="error",
                    code="E001",
                    message=f"节点 {node.id} 没有任何连线，执行时会成为孤岛",
                    suggestion="从上游节点连一条边进来，或者删掉这个节点",
                )
            )

    start = graph.start_node
    if start is not None:
        reachable = {start.id}
        queue = [start.id]
        while queue:
            current = queue.pop(0)
            for edge in graph.out_edges(current):
                if edge.to in known and edge.to not in reachable:
                    reachable.add(edge.to)
                    queue.append(edge.to)
        for node in graph.nodes:
            if node.id not in reachable and node.id not in {i.node_id for i in issues}:
                issues.append(
                    Issue(
                        node_id=node.id,
                        severity="warning",
                        code="E002",
                        message=f"节点 {node.id} 从 START 走不到",
                        suggestion="检查入口分支是否漏连了这条路径",
                    )
                )

    if not graph.end_nodes:
        issues.append(
            Issue(
                node_id=None,
                severity="error",
                code="E004",
                message="图里没有 END 节点",
                suggestion="补一个 END 节点作为流程出口",
            )
        )
    return issues


def _scripted_execution(graph: FlowGraph, inputs: dict[str, Any]) -> ExecutionResult:
    """降级用的事件流：按节点声明顺序线性走一遍，变量只做快照不做计算。

    顶部 ``message`` 会明确写"演示数据"，不让人误以为是真执行结果。
    """
    variables: dict[str, Any] = {name: spec.get("default") for name, spec in graph.variables.items()}
    variables.update(inputs)

    events: list[StepEvent] = []
    ordered = list(graph.nodes)
    for idx, node in enumerate(ordered):
        nxt = graph.out_edges(node.id)
        variables.setdefault(node.id, "-")
        events.append(
            StepEvent(
                step=idx + 1,
                node_id=node.id,
                kind=node.kind.value,
                action="执行",
                variables=dict(variables),
                result=None,
                next_node=nxt[0].to if nxt else None,
                status="success",
                message=f"（演示数据）经过节点「{node.label or node.id}」",
            )
        )

    return ExecutionResult(
        success=True,
        outputs={},
        final_variables=variables,
        events=events,
        error=None,
        steps=len(events),
    )


def _scripted_report(graph: FlowGraph) -> TestReport:
    """降级用的测试报告：3 条用例，其中 1 条故意失败，好让"失败标红"能被看到。"""
    details = [
        {
            "case": f"正常路径 · {graph.name}",
            "inputs": "默认输入",
            "expected": "success",
            "actual": "success",
            "ok": True,
            "purpose": "主干流程可以跑通",
        },
        {
            "case": "边界值 · 最小值",
            "inputs": "边界下限",
            "expected": "success",
            "actual": "success",
            "ok": True,
            "purpose": "边界不崩",
        },
        {
            "case": "异常输入 · 类型不符",
            "inputs": "'abc'",
            "expected": "抛出可读错误",
            "actual": "TypeError",
            "ok": False,
            "purpose": "错误信息对用户可读",
        },
    ]
    passed = sum(1 for row in details if row["ok"])
    return TestReport(
        total=len(details),
        passed=passed,
        failed=len(details) - passed,
        details=details,
    )


def _skeleton_code(graph: FlowGraph) -> str:
    """代码生成**失败**时的兜底骨架：按节点顺序输出带真实 params 的注释 + 占位语句。

    这不是"第二套代码生成器"，而是失败时的证据：保留每个节点的原始 params，
    让人能对照看出图里写了什么、哪一步没能转成代码。

    为什么文案要写得这么直白：正常路径永远走 ``engines/code_generator``
    （5 张样例图实测全成功），走到这里说明**真出事了**。此时如果导出的文件
    看起来"像是成品"，用户会拿着它去调试业务逻辑，而真正的原因在报告页的报错里。
    """
    lines = [
        f'"""Sketch2World 骨架（{graph.name}）——**生成失败时的兜底，不是可执行结果**。',
        "",
        "为什么会有这个文件：这张图在结构化代码生成阶段报错了，",
        "这里只按节点顺序保留了原始 params，方便对照排查，",
        "并没有做分支分派与循环展开，所以它跑不出正确结果。",
        "请先看报告页的报错信息，修复后重新生成。",
        '"""',
        "",
        "from __future__ import annotations",
        "",
        "",
        "def main(inputs: dict) -> dict:",
        "    env: dict = dict(inputs)",
    ]
    for node in graph.nodes:
        params = ", ".join(f"{k}={v!r}" for k, v in node.params.items())
        lines.append(f"    # [{node.kind.value}] {node.label or node.id}" + (f" | {params}" if params else ""))
        if node.kind.value == "INPUT" and node.params.get("var"):
            var = node.params["var"]
            lines.append(f"    {var} = env.get({var!r})")
        elif node.kind.value == "PROCESS" and node.params.get("assign"):
            lines.append(f"    {node.params['assign']}")
        elif node.kind.value == "CONDITION" and node.params.get("expr"):
            # 明确写成"未展开"，不要留 TODO：用户下载的文件里出现 TODO 像是没做完
            lines.append(
                f"    _ = bool({node.params['expr']})  # 骨架未展开分支：条件成立与否该走哪条边，"
                "见报告页的报错"
            )
        elif node.kind.value == "OUTPUT" and node.params.get("expr"):
            lines.append(f"    print({node.params['expr']})")
        else:
            lines.append("    pass")
        lines.append("")
    lines.append("    return env")
    lines.append("")
    lines.append('if __name__ == "__main__":')
    lines.append("    main({})")
    return "\n".join(lines) + "\n"
