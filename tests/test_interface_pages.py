"""页面级冒烟测试（C）—— 用 Streamlit 官方的 ``AppTest`` 真跑一遍脚本。

为什么值得写：Streamlit 的错误全在运行期（widget 参数类型、session_state 键、
重复 key…），静态检查一个都抓不到。``AppTest`` 不开浏览器就能跑到同样的代码路径，
把"点一下就白屏"这类事故挡在提交之前。

每个用例都从一个干净的会话开始（``AppTest`` 实例之间互不共享状态），
所以不需要手工清理。
"""

from __future__ import annotations

import re
import time
from pathlib import Path

import pytest

pytest.importorskip("streamlit.testing.v1")

from streamlit.testing.v1 import AppTest  # noqa: E402

#: 页面脚本的公共前缀：配置 + 注入服务 + 预置会话
#: ``{service}`` 由 ``_run`` 填：默认 Mock，"A9 真实门面"那两条用例传 ``AppService()``。
_PREAMBLE = """
import streamlit as st
st.set_page_config(layout="wide")
from interface import state, theme
from interface.mock_service import MockAppService
from services import AppService
from ir.flow_ir import load_graph, parse_graph, Domain

st.session_state["service"] = {service}
# 只在初次进入时塞图：无条件赋值会把页面动作产生的图在 rerun 时冲掉
_seed = {graph}
if _seed is not None:
    st.session_state["graph"] = _seed
state.ensure()
theme.inject("dark")
"""

_ODD_EVEN = 'load_graph("tests/fixtures/ir/odd_even.flow.json")'
_CIRCLE_AREA = 'load_graph("tests/fixtures/ir/circle_area.flow.json")'
_SUM_TO_N = 'load_graph("tests/fixtures/ir/sum_to_n.flow.json")'
_STACK_BRACKET = 'load_graph("tests/fixtures/ir/stack_bracket.flow.json")'
_DIAMOND = 'load_graph("tests/fixtures/ir/diamond_parallel.flow.json")'

#: 用户截图里那张图的形状：声明了 n / i / is_prime 三个变量，但只有 n 有 INPUT 节点。
#: 不用现成模板拼，是因为不同模板声明的变量集合不一致，钉死这份 payload 才测得住。
_PRIME_PAYLOAD: dict = {
    "schema_version": "1.0",
    "domain": "flowchart",
    "name": "判断素数",
    "nodes": [
        {"id": "start", "kind": "START"},
        {"id": "in_n", "kind": "INPUT", "params": {"var": "n"}},
        {"id": "init", "kind": "PROCESS", "params": {"assign": "is_prime = n >= 2"}},
        {"id": "init_i", "kind": "PROCESS", "params": {"assign": "i = 2"}},
        {"id": "out", "kind": "OUTPUT", "params": {"expr": "is_prime"}},
        {"id": "end", "kind": "END"},
    ],
    "edges": [
        {"from": "start", "to": "in_n"},
        {"from": "in_n", "to": "init"},
        {"from": "init", "to": "init_i"},
        {"from": "init_i", "to": "out"},
        {"from": "out", "to": "end"},
    ],
    "variables": {
        "n": {"type": "int", "default": 0},
        "i": {"type": "int", "default": 0},
        "is_prime": {"type": "bool", "default": True},
    },
    "provenance": {"source": "text", "confidence": 0.8, "needs_review": False},
}
_PRIME = f"parse_graph({_PRIME_PAYLOAD!r})"


def _run(
    module: str,
    graph_expr: str = "None",
    *,
    service: str = "MockAppService()",
    extra: str = "",
) -> AppTest:
    """跑一个页面。

    ``extra`` 插在预置会话之后、``render()`` 之前 —— 用来预置"用户点了哪一个框"
    这类组件才产出的状态（``session_state["editor_selected"]``）。点击本身在
    AppTest 里点不动（自定义组件渲染成 ``UnknownElement``），但点击**之后**那条
    路径必须测得着，否则整页的编辑逻辑等于没有测试。
    """
    script = (
        _PREAMBLE.format(graph=graph_expr, service=service)
        + extra
        + f"from interface.{module} import render\nrender()\n"
    )
    return AppTest.from_string(script, default_timeout=90).run()


def _button(app: AppTest, label: str):
    return next((b for b in app.button if b.label == label), None)


def _wait(app: AppTest, done, timeout: float = 60.0) -> AppTest:
    """反复重跑页面，直到 ``done(session_state)`` 为真或超时。

    AppTest 没有"等一会儿再看"的语义，只能重跑 —— 这也正是真用户会做的事
    （切回来、刷新一下）。不写成 ``while not done: run()`` 死等，是因为超时必须
    能退出：断言应该在"结果没出来"上报错，而不是让整个测试挂死。
    """
    deadline = time.time() + timeout
    while time.time() < deadline:
        if done(app.session_state):
            return app
        time.sleep(0.02)
        app = app.run()
    return app


def _settle(app: AppTest, timeout: float = 60.0) -> AppTest:
    """等后台任务落地（执行 / 读图已挪到工作线程，见 ``interface/runner.py``）。

    点击那一次只**提交**任务，结果要等线程跑完、页面下一次渲染时才进
    ``session_state["result"]``。
    """
    return _wait(app, lambda st: st.get("result") is not None, timeout)


def _no_exception(app: AppTest) -> None:
    assert [e.value for e in app.exception] == []


def _markdown(app: AppTest) -> str:
    """把所有 markdown 块拼成一串：页面上的标题与 SVG 都在这条通路里。"""
    return "".join(getattr(block, "value", "") for block in app.markdown)


# ---------------------------------------------------------------- 入口


def test_app_entry_renders_without_exception() -> None:
    """``interface/app.py`` 是唯一的启动入口，它挂了整站就没了。"""
    entry = Path(__file__).resolve().parent.parent / "interface" / "app.py"
    app = AppTest.from_file(str(entry), default_timeout=90).run()
    _no_exception(app)
    assert app.markdown, "首页至少要有 hero 文案"
    assert app.session_state.get("service") is not None


def test_roadmap_is_the_first_and_default_page() -> None:
    """技术路线图是主交付物：打开应用就落在它上面，且侧栏排第一。

    这条用例钉住"重要位置"这个产品决定 —— 否则下次有人顺手把上传页改回
    default=True，用户又得穿过流程图链路才找得到论文插图。
    """
    from interface.app import PAGES

    assert PAGES[0][0] == "技术路线图"
    assert PAGES[0][4] is True, "默认页必须是技术路线图"
    assert sum(1 for page in PAGES if page[4]) == 1, "只能有一个默认页"
    assert next(page for page in PAGES if page[1] == "upload")[4] is False

    entry = Path(__file__).resolve().parent.parent / "interface" / "app.py"
    app = AppTest.from_file(str(entry), default_timeout=90).run()
    _no_exception(app)
    text = "".join(block.value for block in app.markdown)
    assert "技术路线图" in text, "默认页的 hero 文案要出现"


def test_sidebar_reports_real_engine_by_default() -> None:
    """D9：默认服务跑的是真实现，侧边栏不该再无脑标"演示数据"。

    旧行为是 ``is_mock`` 恒为 True → 连真模型生成的图也被标成演示数据。
    误报比不报更伤可信度：观众看到"演示数据"会怀疑整场，看到"真实引擎"
    但某次降级被如实标出"兜底 1 次"，反而更可信。
    """
    entry = Path(__file__).resolve().parent.parent / "interface" / "app.py"
    app = AppTest.from_file(str(entry), default_timeout=90).run()
    _no_exception(app)

    text = "".join(block.value for block in app.markdown)
    assert "真实引擎" in text
    assert "演示数据" not in text
    # 排版用的 CSS 注释里也有"兜底"二字（"图标字体兜底"），所以只认状态卡的计数格式
    assert re.search(r"兜底 \d+ 次", text) is None, "没有任何降级时不该出现兜底计数"


# ---------------------------------------------------------------- 各页空状态


@pytest.mark.parametrize(
    ("module", "hint"),
    [
        ("board_page", "还没有生成"),
        # 上传页右侧那个「等待输入」占位框已按用户要求撤掉，引导改看图片标签里的空状态
        ("upload_page", "还没有图片"),
        ("editor_page", "还没有可校正的图"),
        ("execution_page", "还没有可执行的图"),
        ("report_page", "还没有图"),
    ],
)
def test_pages_show_empty_state_without_graph(module: str, hint: str) -> None:
    """没有图时给引导，而不是白屏或抛栈（验收第 5 条的精神）。"""
    app = _run(module)
    _no_exception(app)
    assert any(hint in block.value for block in app.markdown)


# ---------------------------------------------------------------- 画板页


#: 画板交回来的 payload（和真实组件同构），用来验证"点生成 → 出图"这条链
_BOARD_SCRIPT = """
import streamlit as st
st.set_page_config(layout="wide")
from interface import board, state, theme
from interface.mock_service import MockAppService
import interface.board_page as bp

st.session_state["service"] = MockAppService()
state.ensure()
theme.inject("dark")

_PAYLOAD = {
    "stamp": 1700000000,
    "title": "圆的面积",
    "shapes": [
        {"id": "s1", "type": "start", "x": 60, "y": 240, "w": 132, "h": 52, "text": "开始"},
        {"id": "s2", "type": "input", "x": 250, "y": 236, "w": 158, "h": 58, "text": "输入 r"},
        {"id": "s3", "type": "process", "x": 460, "y": 236, "w": 176, "h": 58, "text": "面积 = 3.14*r*r"},
        {"id": "s4", "type": "output", "x": 690, "y": 236, "w": 158, "h": 58, "text": "输出 面积"},
        {"id": "s5", "type": "end", "x": 900, "y": 240, "w": 132, "h": 52, "text": "结束"},
    ],
    "links": [
        {"id": "l1", "from": "s1", "to": "s2"},
        {"id": "l2", "from": "s2", "to": "s3"},
        {"id": "l3", "from": "s3", "to": "s4"},
        {"id": "l4", "from": "s4", "to": "s5"},
    ],
}
board.draw_board = lambda **kwargs: _PAYLOAD
bp.render()
"""


def test_board_page_renders_empty_state() -> None:
    """没画东西时给引导，且画板组件没加载成功时也不能白屏。"""
    app = _run("board_page")
    _no_exception(app)
    assert any("还没有生成" in block.value for block in app.markdown)


def test_board_payload_becomes_graph() -> None:
    """画板点「生成流程图」→ payload 进 Python → 变成 FlowGraph，一条链跑到底。"""
    app = AppTest.from_string(_BOARD_SCRIPT, default_timeout=90).run()
    assert [e.value for e in app.exception] == []

    graph = app.session_state.get("graph")
    assert graph is not None
    assert graph.name == "圆的面积"
    assert graph.provenance.source == "canvas"
    assert [node.kind.value for node in graph.nodes] == [
        "START", "INPUT", "PROCESS", "OUTPUT", "END",
    ]
    # 生成结果区真的渲染了（不是只把图塞进 session_state 就算完）
    assert any("个" == block.value or "节点" in block.value for block in app.markdown)


def test_board_page_generates_code_in_place() -> None:
    """画完就能拿到代码，不用再绕到报告页。

    画板的定位是"我画的就是事实"，那代码也该当场给出——画完还要点两层导航
    才能知道"这图画出来是个什么程序"，等于这个卖点白搭。
    """
    app = _run("board_page", _CIRCLE_AREA)
    _no_exception(app)

    button = _button(app, "生成代码")
    assert button is not None

    app = button.click().run()
    _no_exception(app)

    code = app.session_state.get("code") or ""
    assert "def solve" in code
    assert "3.14" in code
    # 两个下载都在：图（插文档）+ .py（拿去跑）。用集合比，因为顺序跟着渲染顺序走
    labels = [d.label for d in app.get("download_button")]
    assert set(labels) == {"下载 SVG", "下载 .py"}


# ---------------------------------------------------------------- 上传页


def test_upload_page_manual_entry_creates_skeleton() -> None:
    app = _run("upload_page")
    _no_exception(app)

    button = _button(app, "新建空白流程图")
    assert button is not None
    app = button.click().run()
    _no_exception(app)

    graph = app.session_state.get("graph")
    assert graph is not None
    assert len(graph.nodes) == 2  # START + END
    assert graph.edges == []


def test_upload_page_has_no_board_shortcut() -> None:
    """上传页首屏不摆「手绘画板」按钮。

    侧栏「画板」一直是可点的独立页，上传页再来一个全宽按钮 = 同一件事两个入口，
    还要让人判断走哪个；那一行高度也该留给输入框。这条用例锁住这个决定，
    免得下次"觉得空"又加回去 —— 想加，先看一眼这条 docstring。
    """
    app = _run("upload_page")
    _no_exception(app)
    assert _button(app, "✏️ 手绘画板 →") is None


def test_upload_page_offers_implement_and_runs_it_in_place(monkeypatch) -> None:
    """出图之后能就地「补全实现」，并把补全后的图换进会话。

    补全是"图 → 真程序"的关键一步：框里写着「得到一个方案」，不补全的话生成的
    `step2 = '得到一个方案'` 一步真计算都没有。这里用假实现验证**接线**——
    真实补全要联网、要 1~3 分钟，不能进 CI。
    """
    from engines.implementer import ImplementReport, NodeEdit

    def fake_implement(self, graph):
        new = graph.model_copy(deep=True)
        new.variables["方案"] = {"type": "int", "default": 0}
        report = ImplementReport(edits=[
            NodeEdit("init", "判断奇偶", "model", "step1 = '判断奇偶'", "方案 = 1", "")
        ])
        return new, report

    monkeypatch.setattr("services.AppService.implement", fake_implement, raising=True)

    app = _run("upload_page", _ODD_EVEN, service="AppService()")
    _no_exception(app)
    button = _button(app, "补全实现")
    assert button is not None, "补全实现必须和「生成代码」并排出现"

    app = button.click().run()
    _no_exception(app)

    report = app.session_state.get("impl_report")
    assert report is not None and report.changed == 1
    assert "补全" in report.summary()
    # 换图时清掉的旧代码不该残留：新图配旧代码比不给代码更误导
    assert (app.session_state.get("code") or "") == ""
    assert "方案" in app.session_state.get("graph").variables


def test_upload_page_generates_code_in_place() -> None:
    """出图之后**就地**能生成代码，不用再绕到报告页。

    代码是这个项目真正的产出，用户拿到图之后第一个问题就是"那代码长什么样"。
    藏到两层导航后面等于把最想给人看的东西收起来。
    """
    app = _run("upload_page", _ODD_EVEN)
    _no_exception(app)

    button = _button(app, "生成代码")
    assert button is not None

    app = button.click().run()
    _no_exception(app)

    code = app.session_state.get("code") or ""
    assert "def solve" in code
    assert "奇数" in code
    # 两个下载都在：图（插文档）+ .py（拿去跑）。用集合比，因为顺序跟着渲染顺序走
    labels = [d.label for d in app.get("download_button")]
    assert set(labels) == {"下载 SVG", "下载 .py"}


def test_upload_page_progress_card_converges_after_job_done(monkeypatch) -> None:
    """任务跑完后主区不能再停在"正在读图"那张卡上。

    真实事故：侧栏（每秒轮询）显示 ✓ 40s，主区却定格在"已用 11s"的进度卡。
    现在统一走 ``runner.watch_cards``（画卡 + run_every 轮询 + 跑完整页重画），
    这里钉住渲染分支：job 不 running 时就走结果区，而不是 ``live_card`` 那张静态卡。
    """
    from ir.flow_ir import parse_graph

    app = _run("upload_page")
    _no_exception(app)

    # 没任务时四个标签栏应该都在（进度卡会把整页 replace 掉）
    assert len([t for t in app.tabs if t.label == "上传图片"]) == 1

    # 塞一个"已完成"的读图任务：runner.running 为 False，但 session_state 里还有 job id
    from interface import runner

    graph = parse_graph({
        "schema_version": "1.0", "domain": "flowchart", "name": "读到的图",
        "nodes": [{"id": "a", "kind": "START"}, {"id": "b", "kind": "END"}],
        "edges": [{"from": "a", "to": "b"}],
        "variables": {},
        "provenance": {"source": "sketch", "confidence": 0.9, "needs_review": False},
    })
    job = runner.Job(kind=runner.KIND_READ, title="手绘照片", label="读图")
    job.finish(result=graph)
    runner._JOBS[job.id] = job  # noqa: SLF001 - 页面级测试直接注入已完成任务
    app.session_state["job:read"] = job.id
    app = app.run()

    _no_exception(app)
    # 结果被收走后，进度卡消失、页面回到正常上传区
    captions = "".join(c.value for c in app.caption)
    assert "正在读图" not in captions
    assert app.session_state.get("job:read") is None, "完成的任务应被 _consume_jobs 收走"


def test_upload_page_shows_progress_card_while_a_job_runs() -> None:
    """读图在后台跑时要摆进度卡，但**仍然保留输入区**。

    为什么不能像早先那样把整页 replace 掉：Streamlit 会清掉这一帧没渲染的
    widget 状态，用户刚敲的那段话、刚选的那张图，等任务跑完就没了（用户报过：
    "跳过来之后，都不知道用户输的是什么了"）。所以卡片加在上面，输入区照常渲染，
    只是按钮禁用、结果区先不画。
    """
    from interface import runner

    app = _run("upload_page")
    _no_exception(app)

    # 注入一个"永远在跑"的读图任务：线程里只 sleep，测试结束进程退出时自然回收
    job = runner.Job(kind=runner.KIND_READ, title="手绘照片", label="读图")
    runner._JOBS[job.id] = job  # noqa: SLF001 - 页面级测试直接注入运行中任务
    app.session_state["job:read"] = job.id
    try:
        app = app.run()
        _no_exception(app)
        assert "正在读图" in _markdown(app), "运行中必须给出进度卡"
        assert [t for t in app.tabs if t.label == "上传图片"], "输入区不能被进度卡顶掉"
        # 按钮禁用：避免看起来"可以再来一次"
        assert next(b for b in app.button if b.label == "生成流程").disabled
    finally:
        runner._JOBS.pop(job.id, None)


def test_upload_page_keeps_the_typed_text_across_a_job() -> None:
    """生成期间那几帧也要渲染文字框，否则跑完回来是空白，认不出输过什么。"""
    from interface import runner

    app = _run("upload_page")
    box = next(b for b in app.text_area if b.label.startswith("用一句话描述流程"))
    app = box.set_value("输入整数 n，判断奇偶后输出").run()

    job = runner.Job(kind=runner.KIND_GENERATE, title="文字描述 → 流程图", label="生成")
    runner._JOBS[job.id] = job  # noqa: SLF001
    app.session_state["job:gen"] = job.id
    try:
        app = app.run()
        kept = next(b for b in app.text_area if b.label.startswith("用一句话描述流程"))
        assert kept.value == "输入整数 n，判断奇偶后输出", "运行期间输入不能丢"
        job.finish(result=None)
        app = app.run()
        kept = next(b for b in app.text_area if b.label.startswith("用一句话描述流程"))
        assert kept.value == "输入整数 n，判断奇偶后输出", "跑完回来输入还得在"
    finally:
        runner._JOBS.pop(job.id, None)


def test_upload_page_remembers_what_the_figure_was_built_from() -> None:
    """结果区要能回答"这张图是按什么生成的"，而不是只说「来源：text」。"""
    app = _run("upload_page")
    box = next(b for b in app.text_area if b.label.startswith("用一句话描述流程"))
    app = box.set_value("输入整数 n，判断奇偶后输出").run()
    app = next(b for b in app.button if b.label == "生成流程").click().run()
    app = _wait(app, lambda st: st.get("graph") is not None, timeout=30)
    _no_exception(app)

    assert app.session_state.get("upload_input") == {
        "kind": "text",
        "value": "输入整数 n，判断奇偶后输出",
    }
    labels = "".join(e.label for e in app.expander)
    assert "生成依据" in labels, labels
    assert "输入整数 n" in labels, labels


def test_upload_page_has_four_tabs_and_no_camera_input() -> None:
    """上传页保留 图片 / 文字 / 代码 / 手动 四个入口，且不得出现摄像头控件。

    实时拍照（``st.camera_input``）已按要求移除：内网 http 下浏览器一律禁摄像头
    （Chrome 安全策略），页面上只会剩一个点不动的按钮，比没有更糟。
    这条同时锁住两个方向：别哪天顺手把「文字描述」「手动建图」删了，
    也别把新增的「粘贴代码」弄丢——它是唯一的反向入口（代码 → 图）。
    """
    app = _run("upload_page")
    _no_exception(app)

    assert [tab.label for tab in app.get("tab")] == [
        "上传图片",
        "文字描述",
        "粘贴代码",
        "手动建图",
    ]
    assert len(app.get("camera_input")) == 0
    assert len(app.get("file_uploader")) == 1
    # 文字描述与粘贴代码各有一个多行输入框
    assert len(app.get("text_area")) == 2
    # 还没有图时不摆「等待输入」占位框（用户明确说不要），输入区独享整行
    assert "等待输入" not in _markdown(app)


def test_upload_page_previews_the_flowchart_not_the_roadmap() -> None:
    """上传页的预览必须是流程图（IR 自己的节点画布），不是技术路线图投影。

    为什么钉这条：预览下面紧接着就是"按它生成 Python"，两者必须是同一个对象。
    曾有一版把预览换成 ``roadmap_canvas``（阶段色带 + 装置链），看着像论文插图，
    但和"转代码"对不上；论文插图统一归「技术路线图」页，那边有自己的草稿入口。
    同时钉住：图片标签只剩一个「开始识别」，不再有「按技术路线图重排」。
    """
    app = _run("upload_page", _ODD_EVEN)
    _no_exception(app)

    body = _markdown(app)
    assert "流程图" in body, "预览区标题应该是流程图"
    assert "同一份 IR 的交付视图" not in body, "别再画技术路线图那套说明"
    # 图片标签下不该再分叉出"按技术路线图重排"
    assert _button(app, "按技术路线图重排 →") is None


def test_upload_page_code_tab_builds_graph_from_source() -> None:
    """反向通道端到端：粘贴代码 → 出图进会话，来源标成 code。

    这条与 ``test_code_reader.py`` 分工不同：那边验转换质量，这边只验
    "点了按钮真的把图放进了会话"——接线断了的话，转换器再对也没用。
    """
    app = _run("upload_page")
    _no_exception(app)

    code_box = next(box for box in app.text_area if box.label == "粘贴一段代码")
    code_box.set_value("total = 0\nfor i in range(1, 5):\n    total += i\nprint(total)\n")

    app = _button(app, "生成流程图").click().run()
    _no_exception(app)

    graph = app.session_state.get("graph")
    assert graph is not None
    assert [node.kind.value for node in graph.nodes][0] == "START"
    assert {"PROCESS", "FOR", "OUTPUT"} <= {node.kind.value for node in graph.nodes}
    assert app.session_state.get("graph_origin") == "code"


def test_upload_page_code_tab_explains_unsupported_syntax() -> None:
    """转不动时：不放图进会话，而是给出带行号的解释。

    反例比正例更重要——如果这里悄悄放了一张残缺图进会话，
    用户会以为"我的代码被读懂了"。
    """
    app = _run("upload_page")
    _no_exception(app)

    code_box = next(box for box in app.text_area if box.label == "粘贴一段代码")
    code_box.set_value("for i in range(3):\n    break\n")

    app = _button(app, "生成流程图").click().run()
    _no_exception(app)

    assert app.session_state.get("graph") is None
    said = " ".join(w.value for w in app.warning)
    assert "break" in said
    assert "第 2 行" in said


def test_upload_page_code_tab_converts_c_source() -> None:
    """代码通道认多门语言：下拉选 C，同一段逻辑照样出图。

    这条锁的是"语言参数真的从界面传到了后端"——转换器支持十门语言，
    下拉却还写死 ``auto`` 的话，用户选什么都没用。
    """
    app = _run("upload_page")
    _no_exception(app)

    box = next(b for b in app.text_area if b.label == "粘贴一段代码")
    box.set_value('int main() { int n; scanf("%d", &n); printf("%d", n * 2); return 0; }')
    lang = next(s for s in app.selectbox if s.label == "语言")
    app = lang.select("C").run()
    _no_exception(app)

    app = _button(app, "生成流程图").click().run()
    _no_exception(app)

    graph = app.session_state.get("graph")
    assert graph is not None
    assert [node.kind.value for node in graph.nodes] == ["START", "INPUT", "OUTPUT", "END"]


def test_upload_page_says_the_code_is_fine_when_the_graph_is_the_limit() -> None:
    """能编能跑的程序转不了时，第一句要先划清责任 —— 否则用户以为是自己写错了。

    同时锁住"不再追加通用建议"：这条报错已经把每一处都讲清了，后面再贴一遍
    「常见的三条绕法」就是自己跟自己重复。
    """
    app = _run("upload_page")
    _no_exception(app)

    box = next(b for b in app.text_area if b.label == "粘贴一段代码")
    box.set_value(
        "#include <stdio.h>\n"
        "void sort(int a[], int n) { a[0] = 1; }\n"
        "int main() {\n"
        "    int arr[3] = {3, 1, 2};\n"
        "    sort(arr, 3);\n"
        "    return 0;\n"
        "}\n"
    )
    lang = next(s for s in app.selectbox if s.label == "语言")
    app = lang.select("C").run()
    app = _button(app, "生成流程图").click().run()
    _no_exception(app)

    assert app.session_state.get("graph") is None
    said = " ".join(w.value for w in app.warning)
    assert "没有语法问题" in said
    assert "自定义函数 sort" in said
    assert "下标赋值" in said
    assert "常见的三条绕法" not in said


def test_upload_page_language_dropdown_lists_the_supported_ones() -> None:
    """下拉里要有"自动识别 + Python + 十门语言"，否则用户没法纠正识别错误。"""
    app = _run("upload_page")
    _no_exception(app)

    lang = next(s for s in app.selectbox if s.label == "语言")
    assert lang.value == "自动识别"
    assert {"自动识别", "Python", "C", "C++", "Java", "Go", "仓颉"} <= set(lang.options)


def test_upload_page_text_channel_builds_circle_area_graph() -> None:
    """端到端回归：事故原话必须得到"圆的面积"，不是"判断奇偶数"。

    这是用户当场踩到的那颗钉子 —— 旧的关键词匹配把"判断"两个字当成了意图，
    整句话被劫持成一张无关的样例图。
    """
    app = _run("upload_page")
    _no_exception(app)

    area = "可以画出来圆，圆的面积，面积公式是：面积 = 3.14*r*r"
    app.text_area[0].set_value(area).run()

    button = _button(app, "生成流程")
    assert button is not None
    app = _wait(button.click().run(), lambda st: st.get("graph") is not None)
    _no_exception(app)

    graph = app.session_state.get("graph")
    assert graph is not None
    labels = [node.label for node in graph.nodes]
    assert any("3.14*r*r" in label for label in labels), labels
    assert not any(node.kind.value == "CONDITION" for node in graph.nodes)
    # 结果面板真的渲染了（不是只把图塞进 session_state）
    assert any("流程图" in block.value for block in app.markdown)


def test_upload_page_text_channel_rejects_blank_input() -> None:
    """空描述点了按钮要给提示，不能静默什么都不发生。"""
    app = _run("upload_page")
    button = _button(app, "生成流程")
    assert button is not None
    app = button.click().run()
    assert any("先写一句" in warning.value for warning in app.warning)


# ---------------------------------------------------------------- 执行页


def test_execution_page_runs_graph_and_steps_through_events() -> None:
    """端到端：真实引擎跑图 → 拿到事件流 → 单步前进 / 后退。"""
    app = _run("execution_page", _SUM_TO_N)

    run_button = _button(app, "▶ 开始执行")
    assert run_button is not None
    app = _settle(run_button.click().run())
    _no_exception(app)

    result = app.session_state.get("result")
    assert result is not None and result.events
    assert app.session_state.get("cursor") == 0

    next_button = _button(app, "下一步 →")
    assert next_button is not None
    app = next_button.click().run()
    assert app.session_state.get("cursor") == 1

    prev_button = _button(app, "← 上一步")
    assert prev_button is not None
    app = prev_button.click().run()
    assert app.session_state.get("cursor") == 0


def test_execution_page_draws_stack_from_real_run() -> None:
    """真实跑一遍「括号匹配（栈）」，回放页要出现「数据结构」块。

    这条锁的是"结构真的被画出来了"，不是"变量里有值"——后者 ``st.json`` 一直在做。
    第一步故意不断言：那时栈还是空的，空结构按设计不画。
    """
    app = _run("execution_page", _STACK_BRACKET)
    app = _settle(_button(app, "▶ 开始执行").click().run())
    _no_exception(app)
    assert "数据结构" not in _markdown(app)

    for _ in range(16):  # 括号匹配 25 步，入栈发生在第 6 步左右
        step = _button(app, "下一步 →")
        if step is None or step.disabled:
            break
        app = step.click().run()
        _no_exception(app)
        if "数据结构" in _markdown(app):
            break

    assert "数据结构" in _markdown(app)
    assert any("栈" in cap.value for cap in app.caption)


def test_execution_page_omits_ds_block_when_nothing_to_draw() -> None:
    """没有栈 / 堆 / 链表时不能凭空长出这个块——认不出就不画。"""
    app = _run("execution_page", _SUM_TO_N)
    app = _settle(_button(app, "▶ 开始执行").click().run())
    _no_exception(app)
    for _ in range(6):
        step = _button(app, "下一步 →")
        if step is None or step.disabled:
            break
        app = step.click().run()
    assert "数据结构" not in _markdown(app)


def test_execution_page_reset_clears_cursor() -> None:
    app = _run("execution_page", _ODD_EVEN)
    app = _settle(_button(app, "▶ 开始执行").click().run())
    app = _button(app, "下一步 →").click().run()
    app = _button(app, "⟲ 重置").click().run()
    assert app.session_state.get("cursor") == 0
    assert app.session_state.get("playing") is False


# ---------------------------------------------------------------- 校正页


def test_editor_page_has_no_advanced_mode() -> None:
    """「高级（改表）」已按用户要求删除：不再有三张 IR 表、也没有模式切换。

    用户原话是"把高级删除"。这条挡的是有人哪天顺手把表格又加回来 ——
    三张表就是当初"太麻烦"的起点。
    """
    app = _run("editor_page", _ODD_EVEN)
    _no_exception(app)

    assert len(app.radio) == 0, "不该有「简单 / 高级」切换"
    assert len(app.data_editor) == 1  # 只剩折叠起来的变量表
    assert app.data_editor[0].key.startswith("simple_vars_"), app.data_editor[0].key
    # 合法图不该报结构错误
    assert not any("结构错误（Sxxx）" in block.value for block in app.markdown)


def test_editor_page_simple_mode_shows_nothing_until_a_step_is_picked() -> None:
    """没选中任何一步时，面板里不该有一堆控件，只该有一句"点左边图上的框"。

    用户连着说了两次"太多了"。第一版是三张表，第二版是一行一个步骤的列表；
    这一版把整张列表删掉了 —— 一次只画**一个**节点的控件，没选就是空的。
    """
    app = _run("editor_page", _ODD_EVEN)
    _no_exception(app)

    assert any("点图上的框" in b.value for b in app.markdown)
    assert [s.key for s in app.selectbox if s.key.startswith("insp_")] == []
    assert [w.key for w in app.text_input if (w.key or "").startswith("insp_")] == []

    # 只剩折叠起来的变量表
    assert len(app.data_editor) == 1
    assert app.data_editor[0].key.startswith("simple_vars_"), app.data_editor[0].key


def test_editor_page_simple_mode_paints_only_the_picked_step() -> None:
    """选中的那一步才有控件：两个输入框（图上的字 / 具体做什么）+ 一个类型下拉。"""
    app = _run("editor_page", _ODD_EVEN, extra='st.session_state["editor_selected"] = "cond"\n')
    _no_exception(app)

    picked = [w.label for w in app.text_input if (w.key or "").startswith("insp_")]
    assert picked == ["图上写的字", "判断什么（能回答是/否的式子）"], picked

    kind = next(s for s in app.selectbox if s.key.startswith("insp_kind_"))
    # value 是 IR 里的枚举，options 才是给人看的字（format_func 只改后者）
    assert kind.value == "CONDITION"
    assert kind.options[kind.index] == "判断"
    assert "PROCESS" not in kind.options, "枚举名不该直接摆给人看"
    # 类型名要短：面板只有三百来像素，长了会被截成"开始（流程从…"
    assert max(len(text) for text in kind.options) <= 6

    # 判断的两条出边：目标用人话，分支用是/否
    branches = [s for s in app.selectbox if s.key.startswith("insp_label_")]
    assert branches and branches[0].options == ["（不分支）", "是", "否"]

    targets = [s for s in app.selectbox if s.key.startswith("insp_to_")]
    assert [t.options[t.index] for t in targets] == ["输出 偶数", "输出 奇数"]
    assert all("out_" not in t.options[t.index] for t in targets), "下拉里不该出现 id"


def test_editor_page_simple_mode_flags_a_placeholder_and_lets_a_novice_fix_it() -> None:
    """识别出来的"原文占位"要一眼看见，并且改完就能变成能跑的代码。

    这张图是补全失败的典型产物：框里写着「得到一个方案」，参数存的是
    ``step2 = '得到一个方案'`` —— 能编译、能跑，但一步真计算都没有。
    不懂编程的人看不出这跟 ``方案 = 1`` 有什么区别，所以面板上得直说。
    """
    payload = {
        "schema_version": "1.0",
        "domain": "flowchart",
        "name": "还没补全",
        "nodes": [
            {"id": "n0", "kind": "START", "label": "开始"},
            {"id": "n1", "kind": "CONDITION", "label": "S==0?", "params": {"expr": "S == 0"}},
            {
                "id": "n2",
                "kind": "PROCESS",
                "label": "得到一个方案",
                "params": {"assign": "step2 = '得到一个方案'"},
            },
            {"id": "n3", "kind": "END", "label": "结束"},
            {"id": "n4", "kind": "END", "label": "结束（不做）"},
        ],
        "edges": [
            {"from": "n0", "to": "n1"},
            {"from": "n1", "to": "n2", "label": "True", "type": "conditional"},
            {"from": "n1", "to": "n4", "label": "False", "type": "conditional"},
            {"from": "n2", "to": "n3"},
        ],
        "variables": {"S": {"type": "int", "default": 0}},
        "provenance": {"source": "sketch", "confidence": 0.6, "needs_review": True},
    }
    app = _run(
        "editor_page",
        f"parse_graph({payload!r})",
        extra='st.session_state["editor_selected"] = "n2"\n',
    )
    _no_exception(app)

    captions = "".join(b.value for b in app.caption)
    assert "还是原文" in captions, "占位必须在面板上标出来"

    box = next(w for w in app.text_input if "这一步做什么" in w.label)
    assert box.value == "step2 = '得到一个方案'", "要显示现在的实现，不能空白"

    box.set_value("方案 = 1").run()
    _no_exception(app)

    row = next(r for r in app.session_state["editor_nodes"] if r["id"] == "n2")
    assert row["params"] == '{"assign": "方案 = 1"}'
    assert "还是原文" not in "".join(b.value for b in app.caption), "改完提示要消失"


def test_editor_page_simple_mode_writes_back_to_the_shared_rows() -> None:
    """在面板里改一句实现 → 落到 ``editor_nodes`` 的 params → 体检不说结构错。

    简单模式不是另一套模型：它写的是高级模式同一批行。如果哪次重构让它自己
    存一份草稿，"切到高级就看不见刚改的东西"这种事故没人测得出来。
    """
    app = _run("editor_page", _ODD_EVEN, extra='st.session_state["editor_selected"] = "out_even"\n')
    _no_exception(app)

    rows = {row["id"]: row for row in app.session_state["editor_nodes"]}
    assert rows["out_even"]["params"] == '{"expr": "\'偶数\'"}'

    box = next(w for w in app.text_input if "给出什么" in w.label)
    box.set_value("'偶'").run()
    _no_exception(app)

    rows = {row["id"]: row for row in app.session_state["editor_nodes"]}
    assert rows["out_even"]["params"] == '{"expr": "\'偶\'"}'
    # 边一条没动，结构不该冒出错误
    assert not any("结构错误（Sxxx）" in block.value for block in app.markdown)


def test_editor_page_simple_mode_explains_a_wrong_line_on_the_spot() -> None:
    """写错了当场说怎么改，而不是等人点了应用才报栈。

    用心里想"等于"、手上写了个 `=` 的典型错误：不懂编程的人几乎必犯一次，
    而报错原文是 ``语法错误（invalid syntax）``，看了也不知道该数等号。
    """
    app = _run("editor_page", _ODD_EVEN, extra='st.session_state["editor_selected"] = "cond"\n')
    _no_exception(app)

    box = next(w for w in app.text_input if "判断什么" in w.label)
    box.set_value("n = 0").run()
    _no_exception(app)

    captions = "".join(item.value for item in app.caption)
    assert "两个等号" in captions
    assert "`n == 0`" in captions, "要直接给出改好的写法"


def test_editor_page_payload_reports_s009_for_single_branch_outlet() -> None:
    """验收第 4 条：判断只连一条出口时，界面必须显示 S009 类错误。

    直接测 ``_payload`` 走的是页面内部同一条代码路径（表格 → payload →
    ``parse_graph_soft``），比在 AppTest 里改表格稳定得多。
    """
    import pandas as pd

    from interface.editor_page import _payload
    from ir import load_graph, parse_graph_soft

    graph = load_graph("tests/fixtures/ir/odd_even.flow.json")
    nodes = [
        {
            "id": node.id,
            "kind": node.kind.value,
            "label": node.label,
            "params": __import__("json").dumps(node.params, ensure_ascii=False),
        }
        for node in graph.nodes
    ]
    edges = [
        {"from": "start", "to": "in_n"},
        {"from": "in_n", "to": "cond"},
        {"from": "cond", "to": "out_even", "label": "True", "type": "data"},
        {"from": "out_even", "to": "end"},
        {"from": "out_odd", "to": "end"},
    ]
    payload, field_errors = _payload(
        pd.DataFrame(nodes), pd.DataFrame(edges), pd.DataFrame([]), graph, "只连一条出口"
    )
    _, structure_errors = parse_graph_soft(payload)

    assert field_errors == []
    assert any("[S009]" in error for error in structure_errors)
    # 顺带验证：label=True 但 type=data 会被机械纠正为 conditional，不让人为这种小事罚站
    branch = next(e for e in payload["edges"] if e["from"] == "cond")
    assert branch["type"] == "conditional"


# ---------------------------------------------------------------- 报告页


def test_report_page_generates_tests_and_code() -> None:
    app = _run("report_page", _ODD_EVEN)

    app = _button(app, "生成测试报告").click().run()
    _no_exception(app)
    report = app.session_state.get("test_report")
    assert report is not None
    assert report.total == report.passed + report.failed

    app = _button(app, "生成代码").click().run()
    code = app.session_state.get("code")
    assert code and "def solve" in code


def test_report_page_proves_round_trip_right_under_the_code() -> None:
    """生成代码之后，紧跟着的必须是一张"一致性证明"卡。

    证明的对象是**上面那段代码**，所以它不能挪到别的标签页去 —— 离开代码谈一致性，
    说服力会掉一半（这条用例也顺手锁住位置：同一屏里既有 code 又有 success）。
    """
    app = _run("report_page", _ODD_EVEN)
    app = _button(app, "生成代码").click().run()
    _no_exception(app)

    assert app.code, "代码块要在"
    said = " ".join(item.value for item in app.success)
    assert "通过" in said and "骨架" in said, said
    assert "入参" in said, "入参契约是三层比对里最容易漏的一层，页面上要能看到"


def test_report_page_says_not_verified_instead_of_passing() -> None:
    """切到 C 生成没问题的图，卡也要能显示"没验成"——那是边界，不是通过。"""
    app = _run("report_page", _PRIME)
    app.selectbox[0].set_value("C").run()
    app = _button(app, "生成代码").click().run()
    _no_exception(app)

    said = " ".join(item.value for item in app.info)
    assert "没验成" in said and "三目" in said, said
    # 诊断标签页本来就会挂一个"没有发现逻辑问题"的绿条，所以只查"通过"这句
    assert not any("通过：" in item.value for item in app.success), "没验成不能挂通过"


def test_report_page_shows_inconsistency_when_the_code_drifts(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """红色分支：真门禁判出不一致时，页面要列到行号，而不是白屏或吞掉。

    触发方式用**真实故障**而不是伪造返回值：把门禁内部的发码函数篡改成"边界少一位"，
    于是 ``check_roundtrip`` 自己算出 diff —— 走的是页面 → 门面 → mock → 门禁 →
    反解析 → 骨架比对 的完整链路。用假的 RoundTripResult 顶替，只能证明渲染，
    证明不了这条链路接得上。
    """
    import engines.roundtrip as roundtrip

    real = roundtrip.algorithm_source

    def _drifted(graph, language="python"):  # noqa: ANN001, ANN202
        return real(graph, language).replace("while i <= n:", "while i < n:")

    monkeypatch.setattr(roundtrip, "algorithm_source", _drifted)

    app = _run("report_page", _SUM_TO_N)
    app = _button(app, "生成代码").click().run()
    _no_exception(app)

    assert any("不一致" in item.value for item in app.error), "红色分支要说出不一致"
    said = " ".join(getattr(block, "value", "") for block in app.markdown)
    assert "WHILE i <= n" in said and "WHILE i < n" in said, "要指到第几行、差在哪儿"


def test_report_page_shows_real_limitation_for_workflow_tests() -> None:
    """workflow 没有逐用例测试：页面要显示"做不到"，而不是一份编造的报告。

    A9 之前 Mock 会把 ``TestGenError`` 一起吃进降级分支，于是页面弹出一份
    "3 条用例、1 条失败"的演示报告。演示现场被追问"这条为什么失败"就露馅了。
    """
    app = _run("report_page", _DIAMOND)
    app = _button(app, "生成测试报告").click().run()
    _no_exception(app)

    assert app.session_state.get("test_report") is None, "不该留下假报告"
    assert any("仅支持 flowchart" in block.value for block in app.error)


# ---------------------------------------------------------------- B16 / B17：新能力


#: 一张"环出不去"的坏图：循环的 False 出口指回循环体，OUTPUT 与 END 变成不可达残枝。
#: 9 个框里真正的病灶只有那个环 —— 正是"最小复现"要替用户找出来的东西。
_DEAD_LOOP_PAYLOAD: dict = {
    "schema_version": "1.0",
    "domain": "flowchart",
    "name": "环出不去",
    "nodes": [
        {"id": "start", "kind": "START"},
        {"id": "in_n", "kind": "INPUT", "params": {"var": "n"}},
        {"id": "init_i", "kind": "PROCESS", "params": {"assign": "i = 0"}},
        {"id": "init_total", "kind": "PROCESS", "params": {"assign": "total = 0"}},
        {"id": "loop", "kind": "WHILE", "params": {"expr": "i <= n"}},
        {"id": "body", "kind": "PROCESS", "params": {"assign": "total = total + i"}},
        {"id": "step", "kind": "PROCESS", "params": {"assign": "i = i + 1"}},
        {"id": "out", "kind": "OUTPUT", "params": {"expr": "total"}},
        {"id": "end", "kind": "END"},
    ],
    "edges": [
        {"from": "start", "to": "in_n"},
        {"from": "in_n", "to": "init_i"},
        {"from": "init_i", "to": "init_total"},
        {"from": "init_total", "to": "loop"},
        {"from": "loop", "to": "body", "label": "True", "type": "conditional"},
        {"from": "body", "to": "step"},
        {"from": "step", "to": "loop"},
        {"from": "loop", "to": "body", "label": "False", "type": "conditional"},
        {"from": "out", "to": "end"},
    ],
    "variables": {"n": {"type": "int", "default": 0}, "i": {"type": "int", "default": 0}},
    "provenance": {"source": "text", "confidence": 0.8, "needs_review": False},
}
_DEAD_LOOP = f"parse_graph({_DEAD_LOOP_PAYLOAD!r})"


def test_report_page_shrinks_the_failing_subgraph() -> None:
    """诊断出错误后，页面要能把图缩到"刚好还能复现同一个失败"的最小形状。

    缩的是**真图**（页面 → 门面 → mock → delta debugging → 重新诊断），
    所以断言落在两处硬指标上：最小复现的节点数确实少于原图，且页面真的把那几个框画出来了。
    """
    app = _run("report_page", _DEAD_LOOP)
    assert any("最小复现" in block.value for block in app.markdown), "有错误时才出现这块"

    app = app.toggle[0].set_value(True).run()
    _no_exception(app)

    said = " ".join(block.value for block in app.caption)
    assert "最小复现只剩" in said, said
    assert "E004" in said, "缩完还得说着同一个错误码，否则问题被换掉了"
    svg = _markdown(app)
    assert "<svg" in svg, "最小复现要画出来，只报数字等于没说"


def test_report_page_offers_no_repro_when_the_graph_is_clean() -> None:
    """图没错误时不出现这块 —— 没有失败可缩，摆一个开关只会让人瞎点。"""
    app = _run("report_page", _ODD_EVEN)
    _no_exception(app)
    assert not any("最小复现" in block.value for block in app.markdown)


def test_report_page_builds_and_grades_a_quiz() -> None:
    """出题 → 作答 → 判分，整条链路要走页面。

    关键一步是填空题交一个**等价写法**（``n >= i`` 而不是原条件 ``i <= n``）：
    页面必须判对，因为判分是把条件塞回图里真跑，不是比字符串。
    如果哪天有人把判分改成字符串比对，这条会立刻红。
    """
    app = _run("report_page", _SUM_TO_N)
    app = _button(app, "出 3 道题").click().run()
    _no_exception(app)

    quiz = app.session_state.get("quiz")
    assert quiz is not None and len(quiz.questions) == 3
    assert any("补条件" in block.value for block in app.markdown)

    answers = {}
    for question in quiz.questions:
        answers[question.qid] = "n >= i" if question.kind == "fill" else question.answer
    for widget in app.text_input:
        if widget.key and widget.key.startswith("quiz_ans_"):
            widget.set_value(answers[widget.key.removeprefix("quiz_ans_")])
    app = _button(app, "判分").click().run()
    _no_exception(app)

    said = " ".join(item.value for item in app.success)
    assert "跑通了" in said, "填空题的语义判分要说明「我把它塞回去跑了」"
    assert not [item.value for item in app.error], "全对时不该有红条"
    assert any("3 / 3 对" in block.value for block in app.caption)


def test_report_page_marks_a_wrong_condition_with_the_engine_result() -> None:
    """答错时要说"你的条件输出 X、图给的是 Y"，而不是干巴巴一句"错了"。"""
    app = _run("report_page", _SUM_TO_N)
    app = _button(app, "出 3 道题").click().run()
    _no_exception(app)

    quiz = app.session_state.get("quiz")
    for widget in app.text_input:
        if not (widget.key and widget.key.startswith("quiz_ans_")):
            continue
        qid = widget.key.removeprefix("quiz_ans_")
        question = next(q for q in quiz.questions if q.qid == qid)
        widget.set_value("i < n" if question.kind == "fill" else question.answer)
    app = _button(app, "判分").click().run()
    _no_exception(app)

    said = " ".join(item.value for item in app.error)
    assert "结果不对" in said and "图给的是" in said, said


# ---------------------------------------------------------------- A9：切真实门面


def test_execution_page_works_with_real_app_service() -> None:
    """``app.py`` 里把 Mock 换成 ``AppService()`` 之后，页面必须照样跑得通。

    Mock 与真实服务签名一致只是必要条件；这条真跑一遍，"D9 只改一行 import"
    才算有证据。用真实门面执行 + 步进，事件流本身也来自 A4 而不是 Mock 脚本。
    """
    app = _run("execution_page", _SUM_TO_N, service="AppService()")

    run_button = _button(app, "▶ 开始执行")
    assert run_button is not None
    app = _settle(run_button.click().run())
    _no_exception(app)

    result = app.session_state.get("result")
    assert result is not None and result.success is True
    assert result.events and result.steps == len(result.events)
    # 事件不能来自 Mock 的"演示数据"分支
    assert not any("演示数据" in event.message for event in result.events)

    app = _button(app, "下一步 →").click().run()
    assert app.session_state.get("cursor") == 1


#: n 默认 10000 的累加图：跑一次是 30007 步，必然触发事件流截断（上限 2 万）。
_SUM_LOOP_PAYLOAD: dict = {
    "schema_version": "1.0",
    "domain": "flowchart",
    "name": "累加 1 到 n（长循环）",
    "nodes": [
        {"id": "s", "kind": "START"},
        {"id": "in", "kind": "INPUT", "params": {"var": "n"}},
        {"id": "i0", "kind": "PROCESS", "params": {"assign": "i = 0"}},
        {"id": "t0", "kind": "PROCESS", "params": {"assign": "t = 0"}},
        {"id": "w", "kind": "WHILE", "params": {"expr": "i < n"}},
        {"id": "b", "kind": "PROCESS", "params": {"assign": "t = t + i"}},
        {"id": "i1", "kind": "PROCESS", "params": {"assign": "i = i + 1"}},
        {"id": "o", "kind": "OUTPUT", "params": {"expr": "t"}},
        {"id": "e", "kind": "END"},
    ],
    "edges": [
        {"from": "s", "to": "in"},
        {"from": "in", "to": "i0"},
        {"from": "i0", "to": "t0"},
        {"from": "t0", "to": "w"},
        {"from": "w", "to": "b", "type": "conditional", "label": "True"},
        {"from": "b", "to": "i1"},
        {"from": "i1", "to": "w"},
        {"from": "w", "to": "o", "type": "conditional", "label": "False"},
        {"from": "o", "to": "e"},
    ],
    "variables": {
        "n": {"type": "int", "default": 10000},
        "i": {"type": "int", "default": 0},
        "t": {"type": "int", "default": 0},
    },
    "provenance": {"source": "manual"},
}
_SUM_LOOP = f"parse_graph({_SUM_LOOP_PAYLOAD!r})"


def test_execution_page_survives_long_loop_and_says_so() -> None:
    """3 万步的图：跑得完、回放不卡、页面说清"只留了前 2 万步"。

    D10 之前这里有两个坑：① 3 万步会撞 1000 步配额，报"疑似死循环"；
    ② 就算跑完了，时间轴会把 3 万条事件全渲染成 DOM，浏览器直接卡死。
    """
    app = _run("execution_page", _SUM_LOOP)
    app = _settle(_button(app, "▶ 开始执行").click().run())
    _no_exception(app)

    result = app.session_state.get("result")
    assert result is not None and result.success is True
    assert result.steps == 30_007, "步数必须是真实值"
    assert result.events_truncated is True
    assert len(result.events) == 20_000

    text = "".join(block.value for block in app.markdown)
    assert "回放只留前 20000 步" in text
    # 回放区的说明是 st.caption，AppTest 里单独一类元素，不在 markdown 里
    captions = "".join(item.value for item in app.caption)
    assert "为控制内存只保留前 20000 步" in captions


# ---------------------------------------------------------------- 执行页：输入分流


def test_only_input_nodes_are_asked_as_parameters() -> None:
    """回放页只该问 INPUT 节点要的东西。

    事故：判断素数那张图摆出三个输入框 —— ``n``（该填）、``i``（试除计数器）、
    ``is_prime``（中间结论）。用户看不出后两个是干嘛的，因为它们本来就不该问人。

    注意 ``tests/fixtures/ir/prime.flow.json`` **只声明了 n**（i / is_prime 靠赋值
    隐式产生），所以这里照真实生成产物的样子内联造一张：三个都声明，但只有 n 有 INPUT。
    """
    from interface.execution_page import split_variables
    from ir.flow_ir import parse_graph

    graph = parse_graph(_PRIME_PAYLOAD)
    asked, internal = split_variables(graph)
    assert asked == ["n"]
    assert set(internal) == {"is_prime", "i"}


def test_falls_back_to_entry_variables_when_graph_has_no_input_node() -> None:
    """纯计算图（没有 INPUT）退回"入口处就被读取的变量"，而不是全部变量。

    ``y`` 在第一个处理节点就被赋值，问它没有意义 —— 而且和生成的脚本收的参数
    对不上（脚本只把 ``x`` 当入参）。问多了用户照样能跑，但两处口径不一致
    迟早会变成"页面上填了 y=9，下载的脚本根本不认这个参数"。
    """
    from interface.execution_page import split_variables
    from ir.flow_ir import parse_graph

    graph = parse_graph(
        {
            "schema_version": "1.0",
            "domain": "flowchart",
            "name": "全靠默认值",
            "nodes": [
                {"id": "s", "kind": "START"},
                {"id": "c", "kind": "PROCESS", "params": {"assign": "y = x * 2"}},
                {"id": "o", "kind": "OUTPUT", "params": {"expr": "y"}},
                {"id": "e", "kind": "END"},
            ],
            "edges": [
                {"from": "s", "to": "c"},
                {"from": "c", "to": "o"},
                {"from": "o", "to": "e"},
            ],
            "variables": {"x": {"type": "int", "default": 3}, "y": {"type": "int", "default": 0}},
            "provenance": {"source": "manual", "confidence": 1.0, "needs_review": False},
        }
    )
    asked, internal = split_variables(graph)
    assert asked == ["x"]
    assert internal == ["y"]



def test_execution_page_shows_one_input_for_prime_graph() -> None:
    """端到端：素数图的回放页只应该有一个输入框，标签是「n（整数）」。

    这条是替用户问的 —— 他截图问"i 是啥"，说明界面上真的摆了个 i。
    """
    app = _run("execution_page", _PRIME)
    _no_exception(app)

    labels = [w.label for w in app.number_input]
    assert labels == ["n（整数）"], f"输入框不该出现内部变量，实际：{labels}"
    assert not [w for w in app.checkbox], "is_prime 不该做成勾选框"

    # 内部变量不能凭空消失：收进折叠区的表格里，让人查得到"这个 i 从几开始"
    frames = [df.value for df in app.dataframe]
    assert frames, "内部变量要有个去处"
    assert set(frames[0]["变量"]) == {"i", "is_prime"}


def test_timeline_renders_only_a_window_for_huge_streams() -> None:
    """600 条事件、游标在第 500 条：只渲染窗口内的 101 条 + 两端省略提示。

    这条挡的是"DOM 爆炸"：事件流上限 2 万条，全量渲染会把浏览器拖死。
    """
    script = """
import streamlit as st
from types import SimpleNamespace
from interface import components as c

events = [
    SimpleNamespace(
        step=i + 1, node_id=f"n{i}", kind="PROCESS", action="执行",
        variables={"x": i}, result=None, next_node=None,
        status="success", message="ok",
    )
    for i in range(600)
]
c.timeline(events, 500)
"""
    app = AppTest.from_string(script, default_timeout=60).run()
    assert [e.value for e in app.exception] == []

    text = "".join(block.value for block in app.markdown)
    assert "前面还有 420 步" in text
    assert "后面还有 79 步" in text
    # 窗口内 101 条（80 前 + 当前 + 20 后），加两条省略块
    assert text.count('class="s2w-ev ') == 101


# ---------------------------------------------------------------- 后台任务（切页不打断）


def _slow_job(seconds: float = 3.0, key: str = "exec", kind: str = "execute",
              work: str = "time.sleep({seconds})") -> str:
    """在页面脚本里预置一个"正在跑"的后台任务（真线程，真阻塞）。

    必须带"只提交一次"的守卫：这段代码插在页面脚本里，**每次 rerun 都会再执行一遍** ——
    不加守卫就会无限续一个又一个任务，看起来像"结果永远不出现"。

    ``work`` 是线程体的表达式，默认只睡一会儿、返回 None（只为验"进度看得见"）；
    要验"结果被收进会话"就得让它真的返回一个 ``ExecutionResult``。
    """
    body = work.replace("{seconds}", str(seconds))
    return (
        "import time\n"
        "from interface import runner\n"
        # 先抓成本地变量再交给线程：工作线程里碰 st.session_state 是禁止的
        # （没有 ScriptRunContext），这也是 runner 的线程边界约定。
        "_svc = st.session_state.get('service')\n"
        "_graph = st.session_state.get('graph')\n"
        f"if {('job:' + key)!r} not in st.session_state and st.session_state.get('result') is None:\n"
        f"    runner.submit({key!r}, {kind!r}, '演示图', lambda job: {body})\n"
    )


def test_execution_page_shows_progress_while_running() -> None:
    """执行跑在后台时，页面上应该是一张进度卡，而不是"点了没反应"。

    这正是用户报的那个问题：以前执行是脚本线程里阻塞的，切个页面回来
    spinner 和结果一起没了。现在页面读的是 job 的状态，所以"还在跑"这件事
    看得见。
    """
    app = _run("execution_page", _SUM_TO_N, extra=_slow_job())
    _no_exception(app)

    assert "正在执行" in _markdown(app), "运行中必须给出进度卡"
    assert _button(app, "▶ 开始执行") is None, "正在跑时不该再摆一个开始按钮"


def test_execution_page_takes_result_when_job_finishes() -> None:
    """后台跑完之后，结果会被页面收进会话（不是丢掉）。"""
    work = (
        "time.sleep(0.2) or "
        "_svc.execute(_graph, {'n': 5})"
    )
    app = _run("execution_page", _SUM_TO_N, extra=_slow_job(seconds=0.2, work=work))
    app = _settle(app)
    _no_exception(app)

    result = app.session_state.get("result")
    assert result is not None and result.success is True
    assert _button(app, "下一步 →") is not None


def test_sidebar_strip_shows_running_job_on_any_page() -> None:
    """侧栏那张卡只要任务在跑就画，和当前在哪一页无关 —— 这是"切页看得见"的落点。"""
    script = (
        _PREAMBLE.format(graph="None", service="MockAppService()")
        + _slow_job(seconds=3.0)
        + "import streamlit as st\n"
        + "from interface import runner\n"
        + "with st.sidebar:" + chr(10)
        + "    runner.sidebar_status()" + chr(10)
    )
    app = AppTest.from_string(script, default_timeout=90).run()
    _no_exception(app)

    assert "演示图" in _markdown(app)


# ---------------------------------------------------------------- 技术路线图页


def test_roadmap_page_renders_the_protocol_example() -> None:
    """默认进来就是那张九步实验流程图 —— 这是"界面上看不见新图"的直接回归。"""
    app = _run("roadmap_page")
    _no_exception(app)

    labels = [s.label for s in app.selectbox]
    assert "内容" in labels and "外观" in labels
    # 两个下载口是这一页的出口：SVG 进论文，JSON 改内容
    assert {b.label for b in app.get("download_button")} == {"下载 SVG", "下载 spec（改文字用）"}
    picker = next(s for s in app.selectbox if s.label == "内容")
    assert picker.value.startswith("实验方法流程图")
    # 指标条里是"1 列 × 9 行"，也就是九步流程那张图，而不是矩阵那张
    assert "1 列 × 9 行" in _markdown(app)


def test_roadmap_page_offers_spec_auto_theme_and_every_look() -> None:
    """外观下拉必须给到"跟 spec + auto + 每个主题 + 每套全名"，否则钉不住某一张图的样子。"""
    from diagram import LOOKS
    from diagram.theme import THEMES

    app = _run("roadmap_page")
    _no_exception(app)

    style = next(s for s in app.selectbox if s.label == "外观")
    assert len(style.options) == 2 + len(THEMES) + len(LOOKS)
    # 第一档必须是"跟 spec 走"：默认就盖掉 spec 里的 style，页面预览会和命令行出图不一致
    assert style.value.startswith("按 spec")
    for look in LOOKS:
        assert any(o.endswith(look.name) for o in style.options), look.name


def test_roadmap_page_previews_the_style_the_spec_pins() -> None:
    """协议图 spec 里钉的是 paper-matrix-pill-chip，页面默认预览就必须是它。

    早先默认档是 auto，会把 spec 的 style 盖掉 —— 于是"下载的 SVG"和"屏幕上看到的"
    不是同一张图。这类不一致比画错更难查，所以钉一条用例。
    """
    app = _run("roadmap_page")
    _no_exception(app)

    text = _markdown(app)
    assert "paper-matrix-pill-chip" in text, "指标条的悬停说明里应写着实际用的外观名"
    assert "<b class=\"\">matrix</b><span>版式</span>" in text, "版式必须是 spec 钉的矩阵式"


def test_roadmap_page_switches_example() -> None:
    """换示例要真的换图：列 × 行的指标跟着变。"""
    app = _run("roadmap_page")
    _no_exception(app)
    assert "1 列 × 9 行" in _markdown(app)

    picker = next(s for s in app.selectbox if s.label == "内容")
    app = picker.select(next(o for o in picker.options if o.startswith("阶段"))).run()
    _no_exception(app)
    assert "3 列 × 4 行" in _markdown(app), "换成矩阵示例后行列数必须跟着变"
    assert "1 列 × 9 行" not in _markdown(app)


def test_roadmap_page_warns_when_the_figure_is_too_tall_for_a4() -> None:
    """29.5cm 高就必须当面说"一页放不下"，而不是让用户导出后才发现。"""
    app = _run("roadmap_page")
    _no_exception(app)
    assert any("一页放不下" in w.value for w in app.warning)


def test_roadmap_page_warns_when_the_type_gets_too_small() -> None:
    """把印刷宽度压到 8.4cm（单栏），正文会掉到 3pt 左右，必须警告。"""
    app = _run("roadmap_page")
    _no_exception(app)
    width = next(n for n in app.number_input if n.label.startswith("印刷宽度"))
    app = width.set_value(8.4).run()
    _no_exception(app)
    assert any("印出来看不清" in w.value for w in app.warning)


def test_roadmap_page_fluid_width_drops_the_physical_size() -> None:
    """预览要走 100% 宽：``width="17cm"`` 直接塞进窄栏会横向溢出。"""
    from interface.roadmap_page import _fluid

    svg = '<svg xmlns="http://www.w3.org/2000/svg" width="1680" height="900" viewBox="0 0 1680 900"/>'
    out = _fluid(svg)
    assert 'width="100%"' in out
    assert 'width="1680"' not in out and 'height="900"' not in out
    assert 'viewBox="0 0 1680 900"' in out, "viewBox 必须留着，否则整图会缩成 0"


def test_roadmap_page_rejects_a_broken_upload_with_a_reason() -> None:
    """上传口读不动时要给出原因，而不是抛栈。"""
    from diagram.spec import SpecError
    from interface.roadmap_page import _spec_for_upload

    with pytest.raises(SpecError, match="不是合法 JSON"):
        _spec_for_upload(b"{not json", "bad.json")
    with pytest.raises(SpecError):
        _spec_for_upload(b'{"title": ""}', "empty.json")

    roadmap = _spec_for_upload(
        b'{"title": "T", "columns": [{"title": "C1"}], '
        b'"rows": [{"title": "R1", "cells": ["a"]}]}',
        "tiny.json",
    )
    assert roadmap.title == "T" and roadmap.base_dir == "", "上传稿的贴图按工作目录解析"


def test_report_export_tab_points_at_the_roadmap_page() -> None:
    """"要往论文里放一张图"的念头起在导出页，所以出口就摆在那儿。

    这两张图最容易混：流程图是"程序怎么跑"，路线图是"这件事分几步"。用户找不到
    那一页时，第一反应是"根本没有"—— 侧栏之外的第二个入口就是为了这个。
    """
    app = _run("report_page", _ODD_EVEN)
    _no_exception(app)
    assert _button(app, "去「技术路线图」→") is not None


def test_roadmap_page_survives_a_catalog_entry_with_a_missing_file(monkeypatch) -> None:
    """catalog 登记了但模板文件被删：页面要报错降级，不能白屏。"""
    from inputs import roadmap_templates

    def _boom(template_id):  # noqa: ANN001
        raise ValueError(f"没有这个模板：{template_id}")

    # load_template 在 _compose_panel 里延迟导入，patch 源模块即可
    monkeypatch.setattr(roadmap_templates, "load_template", _boom)
    # 下拉里必须有这一项，才能复现"选了它才崩"的场景。
    # 页面是 `from ... import list_templates`，所以 patch 页面模块里的引用才生效。
    monkeypatch.setattr(
        "interface.roadmap_page.list_templates",
        lambda: [roadmap_templates.TemplateInfo(
            id="linear_pipeline", name="横向流程链", category="流程",
            description="文件被删了", file="不存在.roadmap.json",
        )],
    )

    app = _run("roadmap_page")
    _no_exception(app)
    box = next(s for s in app.selectbox if s.label == "版式模板")
    app = box.set_value("横向流程链 · 流程").run()
    _no_exception(app)
    assert any("模板的文件读不了" in e.value for e in app.error)


def test_roadmap_page_template_selector_feeds_compose(monkeypatch) -> None:
    """模板下拉不是摆设：选中的骨架必须传到生成器，且改掉它的外观。"""
    from diagram.spec import Roadmap
    from inputs.roadmap_writer import Composed

    captured: dict = {}
    made = Composed(roadmap=Roadmap.of({"title": "按模板出的图", "columns": [{"title": "列"}]}))

    def _fake(text: str, template=None) -> Composed:
        captured["template"] = template
        return made

    monkeypatch.setattr("interface.roadmap_page.compose", _fake)

    app = _run("roadmap_page")
    _no_exception(app)
    box = next(s for s in app.selectbox if s.label == "版式模板")
    app = box.set_value("横向流程链 · 流程").run()
    _no_exception(app)
    app = app.text_area[0].set_value("第一步 先做起来").run()
    app = next(b for b in app.button if b.label == "生成路线图 →").click().run()
    app = _wait(app, lambda st: st.get("roadmap_generated") is not None, timeout=30)

    template = captured.get("template")
    assert template is not None
    assert template.style == "ocean-swimlane-bar-chip"
    assert len(template.columns) == 4


def test_roadmap_page_defaults_to_ai_designing_a_template(monkeypatch) -> None:
    """默认项不是"挑一套"，而是现场做一套；做骨架那一步必须真被调用。"""
    from diagram.spec import Roadmap
    from inputs.roadmap_director import Choice
    from inputs.roadmap_writer import Composed

    template = Roadmap.of({
        "title": "双列骨架",
        "columns": [{"title": "准备"}, {"title": "验证"}],
        "rows": [{"title": "阶段", "cells": [{"paragraphs": ["占位"]}, {"paragraphs": ["占位"]}]}],
    })
    decision = Choice(
        template=template,
        template_id="ai_test",
        name="双列骨架",
        reason="两列贴合这段内容",
        created_new=True,
    )
    calls: list[str] = []
    captured: dict = {}

    def _fake_generate(*, text="", image_url=None, settings=None):  # noqa: ANN001
        calls.append(text)
        return decision

    def _fake_compose(text, template=None):  # noqa: ANN001
        captured["template"] = template
        return Composed(roadmap=template)

    monkeypatch.setattr("interface.roadmap_page.generate", _fake_generate)
    monkeypatch.setattr("interface.roadmap_page.compose", _fake_compose)

    app = _run("roadmap_page")
    _no_exception(app)
    box = next(s for s in app.selectbox if s.label == "版式模板")
    assert box.value == "AI 自动做新模板（推荐）"

    app = app.text_area[0].set_value("制备样品然后验证").run()
    app = next(b for b in app.button if b.label == "生成路线图 →").click().run()
    app = _wait(app, lambda st: st.get("roadmap_generated") is not None, timeout=30)

    assert calls == ["制备样品然后验证"]
    assert captured["template"] is template, "自动模式下必须把新骨架交给填内容的模块"
    captions = "".join(c.value for c in app.caption)
    assert "AI 做了「双列骨架」" in captions
    assert "已存进模板库" in captions


def test_roadmap_page_draft_image_uses_ai_template(monkeypatch) -> None:
    """「技术路线图」页收草稿照片时也要走 AI 做模板，不是拿旧模板硬套。

    这条原来挂在「上传 / 识别」页的「按技术路线图重排」按钮上；那个按钮已按
    需求撤掉（上传页回到纯流程图链路），草稿入口统一收进技术路线图页的
    「或者传一张草稿照片」——所以断言整体搬过来，覆盖不能丢。
    """
    from diagram.spec import Roadmap
    from inputs.roadmap_director import Choice
    from inputs.roadmap_writer import Composed

    template = Roadmap.of({
        "title": "草稿新骨架",
        "columns": [{"title": "阶段"}],
        "rows": [{"title": "一步", "cells": [{"paragraphs": ["占位"]}]}],
    })
    seen: dict = {}

    def _fake_generate(*, text="", image_url=None, settings=None):  # noqa: ANN001
        seen["image_url"] = image_url
        return Choice(
            template=template, template_id="ai_draft", name="草稿新骨架",
            reason="按草稿现场做的", created_new=True,
        )

    def _fake_from_image(raw, name, *args, **kwargs):  # noqa: ANN001
        seen["template"] = kwargs.get("template")
        return Composed(roadmap=template)

    monkeypatch.setattr("interface.roadmap_page.generate", _fake_generate)
    monkeypatch.setattr("interface.roadmap_page.compose_from_image", _fake_from_image)

    png = (Path(__file__).resolve().parent.parent / "data" / "examples" / "assets" / "gel.png").read_bytes()
    app = _run("roadmap_page")
    draft = next(u for u in app.file_uploader if u.label == "或者传一张草稿照片")
    app = draft.set_value(("draft.png", png, "image/png")).run()
    app = next(b for b in app.button if b.label == "生成路线图 →").click().run()
    _no_exception(app)

    from interface import runner  # noqa: PLC0415

    job_id = app.session_state.get("job:roadmap")
    assert job_id
    job = runner._JOBS[job_id]  # noqa: SLF001 - 页面级测试就验这条接线
    app = _wait(app, lambda st: job.snapshot().status != "running", timeout=30)

    assert job.snapshot().status == "done"
    assert str(seen.get("image_url", "")).startswith("data:image/"), "总监要读到原草稿"
    assert seen.get("template") is template, "填内容必须用刚做的新骨架"


def test_roadmap_page_keeps_the_typed_text_while_generating() -> None:
    """生成期间也要渲染输入框，否则跑完回来是空白，认不出刚才写的是什么。

    和上传页同一个毛病：整帧不渲染 → Streamlit 清掉 widget 状态。
    """
    from interface import runner

    app = _run("roadmap_page")
    box = next(b for b in app.text_area if b.label.startswith("贴一段想法"))
    app = box.set_value("蛋白表达纯化 第一步过夜培养 第二步诱导").run()

    job = runner.Job(kind=runner.KIND_GENERATE, title="草稿", label="生成")
    runner._JOBS[job.id] = job  # noqa: SLF001 - 直接注入运行中任务
    app.session_state["job:roadmap"] = job.id
    try:
        app = app.run()
        _no_exception(app)
        kept = next(b for b in app.text_area if b.label.startswith("贴一段想法"))
        assert kept.value == "蛋白表达纯化 第一步过夜培养 第二步诱导"
        assert next(b for b in app.button if b.label == "生成路线图 →").disabled
    finally:
        runner._JOBS.pop(job.id, None)


def test_roadmap_page_composes_a_figure_from_text(monkeypatch) -> None:
    """页面顶上那个输入框，就是「想法 → 图」的入口。

    这条用例钉住整条链：点「生成路线图」→ 后台线程跑 ``compose`` →
    结果落进 ``session_state["roadmap_generated"]`` → 预览换图。
    """
    from diagram.spec import Roadmap
    from inputs.roadmap_writer import Composed

    made = Composed(
        roadmap=Roadmap.of(
            {
                "title": "草稿排出来的图",
                "columns": [{"title": "流程"}],
                "rows": [
                    {"number": 1, "title": "起步", "cells": [{"paragraphs": ["先做起来"]}]},
                    {"number": 2, "title": "跑通", "cells": [{"paragraphs": ["再跑通"]}]},
                ],
            }
        )
    )
    monkeypatch.setattr("interface.roadmap_page.compose", lambda text, template=None: made)

    app = _run("roadmap_page")
    _no_exception(app)
    # 切到「不套模板」：默认 AI 档会调真 generate() 往模板库写文件，测试不能污染它
    box = next(s for s in app.selectbox if s.label == "版式模板")
    app = box.set_value("不套模板（模型自由排版）").run()

    app = app.text_area[0].set_value("第一步 先做起来\n第二步 再跑通").run()
    button = next(b for b in app.button if b.label == "生成路线图 →")
    app = button.click().run()
    _no_exception(app)

    app = _wait(app, lambda st: st.get("roadmap_generated") is not None, timeout=30)
    got = app.session_state.get("roadmap_generated")
    assert got is not None and got.roadmap.title == "草稿排出来的图"
    # 生成的稿子要接管预览：指标条里出现它的行列数
    assert "1 列 × 2 行" in _markdown(app)
    captions = "".join(cap.value for cap in app.caption)
    assert "刚生成的草稿" in captions


def test_roadmap_page_says_when_it_fell_back_to_skeleton(monkeypatch) -> None:
    """走骨架时页面必须带警告，不能让用户以为模型理解了。"""
    from config import Settings
    from inputs.roadmap_writer import compose as real_compose

    text = "示例流程\n第一步、准备\n第二步、执行\n"

    made = real_compose(text, settings=Settings(llm_api_key=""))
    assert made.source == "skeleton" and made.warning

    monkeypatch.setattr("interface.roadmap_page.compose", lambda t, template=None: made)
    app = _run("roadmap_page")
    box = next(s for s in app.selectbox if s.label == "版式模板")
    app = box.set_value("不套模板（模型自由排版）").run()
    app = app.text_area[0].set_value(text).run()
    app = next(b for b in app.button if b.label == "生成路线图 →").click().run()
    app = _wait(app, lambda st: st.get("roadmap_generated") is not None, timeout=30)

    assert any("骨架" in w.value for w in app.warning), "骨架稿要当面说明，静默降级最伤"


def test_roadmap_page_generation_failure_shows_reason(monkeypatch) -> None:
    """生成失败给原因 + 「知道了」，不许白屏也不许吞异常。"""
    from inputs.roadmap_writer import RoadmapWriterError

    def boom(text):
        raise RoadmapWriterError("内容是空的：写一句话再来")

    monkeypatch.setattr("interface.roadmap_page.compose", boom)
    app = _run("roadmap_page")
    box = next(s for s in app.selectbox if s.label == "版式模板")
    app = box.set_value("不套模板（模型自由排版）").run()
    app = app.text_area[0].set_value("   ").run()
    # 空输入时按钮是 disabled，AppTest 点不了 —— 直接喂一个非空但让 compose 抛错的场景
    monkeypatch.setattr("interface.roadmap_page.compose", lambda t: (_ for _ in ()).throw(
        RoadmapWriterError("模型两次给出的结构都不合法：x"))
    )
    app = app.text_area[0].set_value("有内容但模型给不出").run()
    app = next(b for b in app.button if b.label == "生成路线图 →").click().run()
    app = _wait(app, lambda st: st.get("roadmap_error") is not None, timeout=30)
    assert any("没生成出来" in e.value for e in app.error)


# ---------------------------------------------------------------- 路线图：就地改字


#: 预览走 iframe 的 srcdoc，导出走 st.code 里的 JSON —— 两条出口都要验到。
def _roadmap_preview(app: AppTest) -> str:
    frames = app.get("iframe")
    assert frames, "预览应该渲染出一张 SVG"
    return str(frames[0].proto.srcdoc)


def _roadmap_export(app: AppTest) -> str:
    assert len(app.code) == 1, "导出区应该有一份 spec JSON"
    return str(app.code[0].value)


def test_roadmap_page_text_edit_reaches_preview_and_export() -> None:
    """改图题后，预览 SVG 和导出的 spec 必须同时出现新字。

    这条还顺带钉住一个真实 bug：``dumps()`` 不带 ``base_dir``，重建稿如果忘了
    把原稿的目录带回来，带贴图的稿子会在 ``validate()`` 里报"找不到图"，
    于是**任何**编辑都会被当成非法退回原稿（页面还显示一条红字）。
    """
    app = _run("roadmap_page")
    _no_exception(app)

    title = next(w for w in app.text_input if w.label == "图题")
    app = title.set_value("改过的图题").run()
    _no_exception(app)
    assert not [e.value for e in app.error], [e.value for e in app.error]

    assert "改过的图题" in _roadmap_preview(app), "预览要立刻用新字"
    assert '"title": "改过的图题"' in _roadmap_export(app), "导出的 JSON 也要用新字"
    # widget 值要留住：再 rerun 一次不能弹回原稿
    assert next(w for w in app.text_input if w.label == "图题").value == "改过的图题"


def test_roadmap_page_text_edit_preserves_structure() -> None:
    """逐格改字只能动文字：列数、行数、每行列数、外观、贴图都不许变。

    这是"就地改字"和"重新生成"的分界 —— 用户要的是把一句话换掉，
    不是让模型趁机把整张图重排；结构一变，论文里交代的方法步骤就对不上了。
    """
    import json

    app = _run("roadmap_page")
    _no_exception(app)
    before = json.loads(_roadmap_export(app))

    box = next(w for w in app.text_area if "第 1 行·第 1列 正文" in w.label)
    app = box.set_value("新正文第一行\n新正文第二行").run()
    _no_exception(app)

    after = json.loads(_roadmap_export(app))
    assert after["rows"][0]["cells"][0]["paragraphs"] == ["新正文第一行", "新正文第二行"]
    assert "新正文第一行" in _roadmap_preview(app)
    # 结构一项没动
    assert after["columns"] == before["columns"]
    assert after["style"] == before["style"]
    assert len(after["rows"]) == len(before["rows"])
    assert [len(r["cells"]) for r in after["rows"]] == [len(r["cells"]) for r in before["rows"]]
    # 贴图仍在（不是被重建过程丢掉）
    assert after["rows"][7]["cells"][0] == before["rows"][7]["cells"][0]


def test_roadmap_page_invalid_text_edit_keeps_the_original() -> None:
    """改出非法稿（清空图题）要说清原因，预览继续用原稿，不能白屏。"""
    app = _run("roadmap_page")
    _no_exception(app)
    before = _roadmap_export(app)

    title = next(w for w in app.text_input if w.label == "图题")
    app = title.set_value("").run()
    _no_exception(app)

    assert any("改字后的内容不合法" in e.value for e in app.error)
    assert _roadmap_export(app) == before, "非法编辑不能污染导出的稿子"
    assert "重组蛋白的表达" in _roadmap_preview(app), "预览要继续显示原稿"


def test_roadmap_page_text_edit_works_on_a_generated_figure(monkeypatch) -> None:
    """刚生成的稿子也要能就地改字，且换图后 widget key 不漂。

    ``source_key`` 里带了 ``id(made)``：如果生成稿每次 rerun 都是新对象，
    key 一变，用户刚敲进去的字就被 Streamlit 丢掉 —— 这条把 id 稳定性钉住。
    """
    import json

    from diagram.spec import Roadmap
    from inputs.roadmap_writer import Composed

    made = Composed(roadmap=Roadmap.of({
        "title": "生成稿原题",
        "columns": [{"title": "阶段"}],
        "rows": [{"title": "第一步", "cells": [{"paragraphs": ["原正文"]}]}],
    }))
    monkeypatch.setattr("interface.roadmap_page.compose", lambda text, template=None: made)

    app = _run("roadmap_page")
    # 必须切到「不套模板」：默认那档会调 generate() 真跑模型、把模板写进
    # data/templates/generated/ —— 测试不该动真模板库（这条真踩过）。
    box = next(s for s in app.selectbox if s.label == "版式模板")
    app = box.set_value("不套模板（模型自由排版）").run()
    app = app.text_area[0].set_value("写一个步骤").run()
    app = next(b for b in app.button if b.label == "生成路线图 →").click().run()
    app = _wait(app, lambda st: st.get("roadmap_generated") is not None, timeout=30)
    _no_exception(app)

    title = next(w for w in app.text_input if w.label == "图题")
    assert title.value == "生成稿原题"
    key = title.key
    app = title.set_value("改过的生成稿").run()
    _no_exception(app)

    assert next(w for w in app.text_input if w.label == "图题").key == key, "换图前 key 要稳"
    assert json.loads(_roadmap_export(app))["title"] == "改过的生成稿"
    assert "改过的生成稿" in _roadmap_preview(app)
