"""服务门面 —— 前后端唯一接缝（A 负责，A9 已整合完毕）。

界面层（成员 C）只认本文件的 ``AppService``，不直接 import 任何后端内部模块。
签名与《Sketch2World 三人分工与接口契约》第 4.5 节完全一致，**签名不得变更**。

契约要点：

- 所有方法都必须能在不联网、无 key 的情况下被 import（不在模块级 import 重依赖）。
- 方法内部再 import 具体实现，避免某个模块损坏时门面整体不可用。
- ``NotImplementedError`` 的历史语义已随 A9 结束：现在**没有任何方法**属于"未实现"。
  剩下的失败都带具体语义（见下），界面按类型区分处理，不要一律降级成演示数据。

## 异常语义（A9 明确了这一层，界面据此决定"报错"还是"降级"）

| 异常 | 含义 | 界面该做什么 |
|---|---|---|
| ``TextAdapterError`` | 这句话既没被模型读懂、也没命中模板 | 提示"说得更具体"或转人工建图 |
| ``GenerationError`` | 生成阶段做不了（如 workflow 暂不支持测试生成） | **展示原话**，不要伪造演示数据 |
| ``ValueError`` / ``FileNotFoundError`` | ``load_project`` 的 id 非法 / 存档不存在 | 提示存档丢失或已删除 |
| 运行期错误 | ``execute`` 返回 ``success=False`` + 完整事件流 | 定位到具体节点，不抛栈 |

``create_from_*`` 之外的执行/校验方法**永不抛运行期异常**：用户数据问题走返回值，
只有"调用方用错了"（domain 不支持、节点未注册）才炸。
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from engines.errors import GenerationError
from engines.types import ExecutionResult, Issue, TestReport
from ir.flow_ir import Domain, FlowGraph

if TYPE_CHECKING:  # 只为类型注解；运行时保持门面轻量（不在模块级拉起 engines 全家）
    from collections.abc import Callable, Sequence
    from pathlib import Path
    from typing import Any

    from engines.blueprint import Case, Proof, Realized
    from engines.implementer import ImplementReport
    from engines.minimize import Repro
    from engines.quiz import Question, Quiz, Verdict
    from engines.roundtrip import RoundTripResult
    from engines.witness import Found

__all__ = ["AppService", "GenerationError"]


class _ServiceExecutor:
    """把 ``AppService.execute`` 适配成 ``test_generator`` 期望的 ``.run(graph, inputs)``。

    只做签名适配，不含任何业务逻辑 —— 测试用例执行必须走和真实执行完全相同的路径，
    否则"测试过了但跑不起来"这类事故就会从这里长出来。
    """

    def __init__(self, service: AppService) -> None:
        self._service = service

    def run(self, graph: FlowGraph, inputs: dict | None = None):
        return self._service.execute(graph, inputs or {})


class AppService:
    """界面层唯一入口。

    C 的并行开发姿势：D2 先写 ``interface/mock_service.py`` 提供同名类，
    页面全部基于本类接口开发；D9 只改一行 import 即可切到真实实现。
    """

    #: 最近一次手绘识别的诊断摘要（``to_graph`` 的 report 出参），没读过就是 None。
    #: 为什么挂在实例上而不是塞进 ``FlowGraph``：IR 是冻结契约（A9），
    #: 而"哪几格没看清"是**这一次识别**的过程信息，不该跟着图存进项目存档 ——
    #: 存档里留着上次的存疑清单，下次打开会指着已经改好的格子说"这格有问题"。
    last_read_report: dict | None = None

    # ---------- 输入 → IR ----------
    def create_from_text(self, text: str, domain: Domain) -> FlowGraph:
        """文字描述 → FlowGraph。

        实现于 B3/B4：走 LLM 结构化输出（``inputs/text_adapter.py``），
        无 key 时自动回落缓存 / 兜底模板，断网也能演示。

        异常语义：``TextAdapterError`` 表示"这句话既没被模型读懂、也没命中模板"，
        调用方（界面）应把它当成"需要人补"的提示，而不是崩溃。
        """
        from inputs.text_adapter import to_graph  # 延迟 import：门面保持轻量

        return to_graph(text, domain)

    def create_from_image(self, image_bytes: bytes, domain: Domain) -> FlowGraph:
        """手绘图片 → FlowGraph（``provenance.needs_review`` 通常为 True）。

        实现于 B12：``SKETCH_READ_MODE=accurate``（默认）时先走视觉模型，
        未配置 / 失败才回落本地 CV + OCR。

        识别完把**这次读得有多可靠**留一份在 ``last_read_report`` 上：
        用了哪条通道、哪些格子的文字模型没把握、哪些格子 OCR 与模型读法差得远。
        界面据此把人指到具体几格，而不是丢一张 needs_review 的图让人从头核对。
        """
        from inputs.sketch_adapter import to_graph  # 延迟 import：门面保持轻量

        report: dict[str, Any] = {}
        try:
            graph = to_graph(image_bytes, domain, report=report)
        except Exception:
            # 识别失败也要把最后一份 report 清掉：留着上一次的"存疑清单"，
            # 用户会以为这张图读出来了、只是有几格可疑。
            self.last_read_report = None
            raise
        self.last_read_report = report or None
        return graph

    def create_from_code(
        self, source: str, domain: Domain, language: str | None = None
    ) -> FlowGraph:
        """源码 → FlowGraph（B14，**不联网、不调模型**）。

        支持 Python（标准库 ``ast``）与十门花括号语言（C / C++ / Java / Go /
        仓颉 / JS / C# / Rust / Kotlin / Swift，自写子集解析）。``language``
        传 ``None`` / ``"auto"`` 时自动判断。

        只做 flowchart 域的教学子集：顺序、赋值、``if/else``、``while``、
        计数 ``for``、输入、输出。表达式还受 ``engines.expression`` 白名单约束。

        异常语义：``CodeReadError`` 表示"这段代码里有流程图表达不了的东西"，
        **不是缺陷而是能力边界**——message 已带行号与原因，界面原话展示，
        不要降级成"生成一张差不多的图"，那比报错危险。
        """
        from inputs.code_reader import to_graph  # 延迟 import：门面保持轻量

        return to_graph(source, domain, language)

    # ---------- 校验 / 执行 ----------
    def validate(self, graph: FlowGraph) -> list[Issue]:
        """逻辑诊断，返回问题列表（空列表 = 通过）。

        实现于 A8：结构问题（Sxxx）在构造 ``FlowGraph`` 时就抛异常了，
        所以这里只管"能不能跑通"（Exxx）。**永不抛异常**，
        界面可以无脑调用后直接渲染 `Issue` 列表。
        """
        from engines.logic_validator import validate_graph  # 延迟 import：门面保持轻量

        return validate_graph(graph)

    def execute(
        self,
        graph: FlowGraph,
        inputs: dict | None = None,
        *,
        subflows: dict[str, FlowGraph] | None = None,
        on_event: Callable[[Any], None] | None = None,
    ) -> ExecutionResult:
        """执行图，返回带完整事件流的执行结果。

        实现于 A4/A6：按 ``graph.domain`` 分派到 flowchart 解释器或 workflow 调度器。
        结构性错误（domain 不支持、节点未注册）会抛异常；运行期错误
        （表达式写错、缺输入、工具调用失败）返回 ``success=False`` 并保留事件流。

        ``subflows`` 是 A6 新增的**可选**参数：``SUBFLOW`` 节点按 ``params["ref"]``
        从里面取子图。不传时子流程节点会明确报"找不到子流程"，
        不会静默跳过——C 的 mock 只需镜像这个关键字参数。

        ``on_event`` 是**逐步进度回调**（keyword-only，默认不传 = 老行为）：
        界面把它交给后台线程，用来在"执行还在跑、人已经切到别的页面"时显示
        「第 12 步：登录 → 校验」。回调在工作线程里被调用，**不要在里面碰
        ``st.session_state``**；推事件按 50ms 节流，失败步不节流。
        """
        from engines.dispatch import run_graph  # 延迟 import：门面保持轻量

        return run_graph(graph, inputs or {}, subflows=subflows, on_event=on_event)

    # ---------- 生成 ----------
    def generate_code(self, graph: FlowGraph, language: str = "python") -> str:
        """生成可运行的代码文本（默认 Python）。

        实现于 B5/B6：flowchart 走结构化代码生成（顺序 / if-else / while / for），
        workflow 生成编排脚本（并行、汇合、重试交给受控执行器）。

        ``language`` 支持 ``python`` / ``c`` / ``cpp`` / ``java`` / ``javascript``；
        workflow 只支持 Python（编排脚本要 import 本项目的执行器）。

        返回值保证是**可编译**的代码（Python 出门前过 ``compile()``），但不保证业务
        正确 —— 正确性由 ``generate_tests`` 与 A4 解释器交叉验证。
        """
        from engines.code_generator import generate  # 延迟 import：门面保持轻量

        return generate(graph, language)

    def generate_tests(self, graph: FlowGraph) -> TestReport:
        """自动生成测试用例并跑完，返回测试报告（实现于 B7）。

        期望值由**代码生成路径**独立算出，实际值由**A4 解释器**跑出，两者不一致即失败 ——
        所以这个报告本身就是"B 的生成器与 A 的引擎语义一致"的证据（A9 联调口径）。

        异常语义：workflow 域暂不支持逐用例测试，抛 ``GenerationError``
        （具体是 ``engines.test_generator.TestGenError``）。
        **这是能力边界，不是缺陷**，界面必须原话展示，
        不能像 ``NotImplementedError`` 那样降级成演示报告 —— 那等于给用户看假数据。
        """
        from engines.test_generator import run_and_verify  # 延迟 import：门面保持轻量

        return run_and_verify(graph, _ServiceExecutor(self))

    def check_roundtrip(self, graph: FlowGraph, language: str = "python") -> RoundTripResult:
        """往返一致性：图 → 代码 → 图′，比对控制流骨架与入参契约（B15 门禁）。

        回答的是"**两侧都对，是否互为逆运算**"：``generate_code`` 少抄一条边、
        ``create_from_code`` 多补一个分支，单侧测试都看不见，只有往返能看见。

        异常语义：**永不抛**。读不回来（目标语言没有动态容器、或反解析子集不认某种写法）
        属于两条链路各自的已知边界，返回 ``status="skipped"`` 并带原因，
        界面应当**原话展示**而不是当成"通过"——静默跳过等于没有门禁。

        ``language`` 取 ``generate_code`` 同款五门；workflow 域返回 skipped
        （生成物是调度脚本，没有可反解析的算法段）。
        """
        from engines.roundtrip import check_roundtrip as run  # 延迟 import：门面保持轻量

        return run(graph, language)

    def minimize(self, graph: FlowGraph, inputs: dict | None = None) -> Repro | None:
        """最小复现：把图缩到"刚好还能复现同一个失败"的最小形状（B16）。

        解决的问题是"用户画了 30 个框，诊断说 E004，然后呢"：原图看不出是哪个环没出口，
        缩到 4 个节点就一目了然。缩法只有两种，都在**边上**动手，不改任何表达式：
        ``bypass``（把节点绕过去）与 ``drop``（删掉因此变成孤立的残枝）。

        异常语义：**永不抛**。没有可复现的失败（诊断干净且没给能复现失败的输入）时返回
        ``None``；输入本身不合法时也返回 ``None`` —— 那不是图的问题，缩出来的
        "最小复现"会让人以为改图能解决，实际上该改的是输入。

        ``inputs`` 只在静态诊断干净时才用得上（诊断优先，不用执行、毫秒级）。
        """
        from engines.minimize import minimize as run  # 延迟 import：门面保持轻量

        return run(graph, inputs)

    def build_quiz(self, graph: FlowGraph, *, count: int = 3) -> Quiz:
        """从这张图自动出题（B17）：读结果 / 数次数 / 补条件。

        题库不是编好的：题从**用户自己刚画的图**里长出来，答案由执行引擎算出，
        所以图一改题就跟着变，不存在"题库过期"。同一张图每次出的题完全一样
        （确定性优先，演示要可复现）。

        异常语义：抛 ``QuizError``（``GenerationError`` 子类）—— 域不支持（workflow
        没有"输出值"可问）或图本身跑不出成功结果时都属于**能力边界**，
        界面必须原话展示，不能降级成一份空卷子。
        """
        from engines.quiz import build_quiz as run  # 延迟 import：门面保持轻量

        return run(graph, count=count)

    def grade_quiz(self, graph: FlowGraph, question: Question, answer: str) -> Verdict:
        """判一道题，返回带依据的结论（B17）。**永不抛**：答错、写崩、空着都返回 ``ok=False``。

        ``fill`` 题是语义判分：把学生写的条件**塞回图里真跑一遍**，比输出。
        所以 ``i < n`` / ``i <= n - 1`` / ``n > i`` 只要在这个输入下结果一致都算对 ——
        字符串比对做不到这件事，而"能执行"正是这个项目免费提供的能力。
        """
        from engines.quiz import grade as run  # 延迟 import：门面保持轻量

        return run(graph, question, answer)

    def realize(self, graph: FlowGraph) -> Realized | None:
        """把「人话功能块」展开成能跑的流程图（B18）。没有功能块时返回 ``None``。

        用户在框里写「注册」「登录」时，图上是 ``step1 = '注册'`` 这种占位（手写 IR 里
        可能直接就是「注册」）。旧链路会判 ``E005 PROCESS 只认赋值`` —— 本方法换个态度：
        把它当成**待补全的功能**，按规则展开成子流程（问输入 → 判断 → 分支给结论），
        内联拼成一张大图。

        为什么内联而不是引用子图：IR v1.0 冻结，且 ``SUBFLOW`` 被 S007 挡在 flowchart 之外。
        内联的代价是图变大，好处是展开后是一张**普通合法流程图** —— 能诊断、能执行、能回放、
        能出码、能往返验，既有链路一个都不用改，用户也能接着改。

        异常语义：**永不抛**。展开不出来（非 flowchart、或没有功能块）返回 ``None``。
        """
        from engines.blueprint import realize as run  # 延迟 import：门面保持轻量

        return run(graph)

    def prove(
        self,
        graph: FlowGraph,
        inputs: dict | None = None,
        expect: str = "",
        *,
        cases: Sequence[object] | None = None,
    ) -> Proof:
        """验证「这个想法能不能变成跑得起来的程序」（B18）。**永不抛。**

        结论有五种：**可实现**（全部功能有真逻辑且跑到底）/ **部分可实现**（跑到底了，
        但还有占位或描述没被采纳）/ **不可实现**（诊断有 error 或执行抛错，指到那个框）/
        **已验证**（期望输出全部命中）/ **部分验证通过**（多条用例里有通过也有没通过）。

        ``inputs`` 不给就自己挑试跑值（按类型给 5 / 'demo123'，不用声明里的 default ——
        默认值常常是 0，而 0 让循环一次都不进，跑通了也证明不了什么）。

        ``expect`` 是**一条**期望输出：给了就多一关——跑出来的**任意一条**输出与它相等才算
        "已验证"，否则是"与预期不符"。

        ``cases`` 是**多条**验收用例（``Case`` / ``{"inputs":…, "expect":…}`` / ``(输入, 期望)``），
        逐条跑、逐条判，结果在 ``Proof.cases`` 里。它比 ``expect`` 强的地方很具体：同一个功能
        换一组输入结论就该反过来（密码够长 → 注册成功；太短 → 密码太短），**只验一条等于
        只验了分支的一半**。``cases`` 与 ``expect`` 同时给时以 ``cases`` 为准。

        用例还可以带一个可选的 ``origin``（``user`` / ``witness`` / ``trial``）：它标记
        **这组输入是谁挑的**，不参与任何判定，只决定覆盖看板怎么分账 —— 补出来的用例走到的
        分支会在 ``Proof.coverage.borrowed`` 里单独一栏，不混进"用户自己写的"
        （见 ``docs/已知边界.md`` #81）。缺省当 ``user``；写了不认识的值会得到"没验成"。

        两条边界仍然成立：不给期望值时系统只能证明"骨架跑得通"；用例全过也只是
        "这几组输入下结果对"，不等于想法一定对（见 ``docs/已知边界.md`` #62/#65/#67）。
        """
        from engines.blueprint import prove as run  # 延迟 import：门面保持轻量

        return run(graph, inputs, expect, cases=cases)

    def implement(self, graph: FlowGraph) -> tuple[FlowGraph, ImplementReport]:
        """把图上的文字补成可执行语句，返回（新图, 补全报告）。

        实现于 B13（``engines/implementer.py``）：**规则优先**（`S = S - 1`、`i++`、
        `面积 <- 3.14*r*r` 这类直接认，不联网），规则认不出的才批量问模型。

        异常语义：**永不抛**。模型没配 key、调用超时、输出不合规，都只会让对应节点
        保留占位，原因写在报告的 ``error`` 里 —— 补全是增强步骤，不该让"出图"这条
        主链路陪着一起失败。调用方据此决定是"提示可人工改"还是"直接展示"。
        """
        from engines.implementer import implement as run  # 延迟 import：门面保持轻量

        return run(graph)

    # ---------- 存储 ----------
    def load_cases(self, path: str | Path) -> list[Case]:
        """读一个验收用例文件（``.cases.json``），返回用例列表（B18 续）。

        为什么要文件：页面上手写的用例最多 8 行，而真实业务动辄几十组边界与反例，
        用例的价值恰恰在数量上（写得越全，"已验证"才越有意义）。文件能手写、能进
        版本库、能在命令行直接跑。

        异常语义：**不降级**。文件不存在抛 ``OSError``；内容读不懂抛 ``CaseFileError``
        （``ValueError`` 子类），消息指到"第几条、哪个字段"。绝不返回空列表 ——
        空列表在调用方看来就是"这个文件没有用例"，与"文件坏了"完全不是一回事。

        格式见 ``storage/case_store.py`` 的模块文档（顶层 ``cases`` 或裸数组都认）。
        """
        from storage.case_store import load_cases as run  # 延迟 import：门面保持轻量

        return run(path)

    def save_cases(
        self, path: str | Path, cases: list[Case], *, graph_name: str = ""
    ) -> str:
        """把用例写成文件，返回实际写入的路径（B18 续）。

        ``graph_name`` 只写进注释性字段，解析时不依赖它 —— 同一组输入在两张图上跑是
        合理需求，把用例硬绑到图上反而让人"换张图就不能用了"。

        异常语义：目录不可写抛 ``OSError``；没有用例可写抛 ``CaseFileError``
        （写一个空文件出去，下次导入会被自己拒掉，那个坑留给用户不如现在就说）。
        """
        from storage.case_store import save_cases as run  # 延迟 import：门面保持轻量

        return run(path, cases, graph_name=graph_name)

    def suggest_cases(
        self,
        graph: FlowGraph,
        cases: Sequence[object] | None = None,
        *,
        limit: int = 60,
    ) -> Found:
        """给「一条用例都没走到的分支」各试一组能走到它的输入（B18 续 5）。**永不抛。**

        覆盖提示说到"这条分支没人走过"就停了，用户下一步仍得自己想"那该写什么输入"，
        而且多半猜错：决定走哪条边的是 ``pwd_len``，由 ``len(pwd)`` 算出来，中间隔着两个框。
        这个方法把"❌ 没人走过"变成"这几个值能走到它"——**试出来的，不是猜出来的**，
        每条建议都对应一次真实执行。

        搜索在**展开后**的图上做（与 ``prove`` 报覆盖用的是同一张图），所以建议里的分支名
        和界面上那行 ❌ 是同一个说法。

        ``cases`` 是已有的验收用例：先跑一遍算出哪几条边已经走过，只给剩下的找输入。
        不给就按图里每条分支各挑一组，等于"一张每分支一行的骨架表"。

        三条自我约束：
        1. 建议用例的 ``expect`` **永远是空串**（状态是「跑通」不是「通过」）——
           按现在的程序把输出抄成期望，那条用例就永远会绿，等于自己给自己盖章；
        2. 不改变任何已有结论；
        3. 试不出来就如实说试不出来：``Found.unreached`` + ``Found.exhausted`` 分开说清
           "是撞到次数上限"还是"按类型试遍了都走不到"。
        """
        from engines.blueprint import realize as expand  # 延迟 import：门面保持轻量
        from engines.witness import search

        realized = expand(graph)
        target = realized.graph if realized else graph
        return search(target, cases=cases, limit=limit)

    def save_project(self, graph: FlowGraph, name: str) -> str:
        """保存项目，返回 ``project_id``（形如 ``p_20261120_215755_9f3a``）。

        实现于 C8（``storage.project_store``）：文件系统即唯一真相，不维护索引文件。
        落盘内容是 ``graph.to_dict()``，``name`` 为空时沿用 ``graph.name``。

        异常语义：只可能在存档目录不可写时抛 ``OSError`` —— 此时必须让用户知道
        "没存上"，**不能静默返回一个 id**，否则用户会以为工作保住了。
        """
        from storage import project_store  # 延迟 import：门面保持轻量

        return project_store.save(graph, name)

    def load_project(self, project_id: str) -> FlowGraph:
        """按 ``project_id`` 加载项目（严格校验）。

        异常语义：
        - ``ValueError``：id 形状不合法（防路径穿越，不允许随手拼字符串）；
        - ``FileNotFoundError``：存档不存在（被删 / 换机器 / 目录换了）；
        - ``pydantic.ValidationError``：存档内容被手改坏。

        草稿（画到一半、结构不完整的图）不走这里，用
        ``storage.project_store.load_soft`` 拿原始 payload —— 严格解析会把草稿直接打死。
        """
        from storage import project_store  # 延迟 import：门面保持轻量

        return project_store.load(project_id)
