"""页面级冒烟测试（C）—— 用 Streamlit 官方的 ``AppTest`` 真跑一遍脚本。

为什么值得写：Streamlit 的错误全在运行期（widget 参数类型、session_state 键、
重复 key…），静态检查一个都抓不到。``AppTest`` 不开浏览器就能跑到同样的代码路径，
把"点一下就白屏"这类事故挡在提交之前。

每个用例都从一个干净的会话开始（``AppTest`` 实例之间互不共享状态），
所以不需要手工清理。
"""

from __future__ import annotations

import re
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
        ("upload_page", "等待输入"),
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
    assert set(labels) == {"下载图片", "下载 .py"}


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


def test_upload_page_links_to_board() -> None:
    """上传页要有一眼能看到的入口通向画板 —— 藏起来等于没做。"""
    app = _run("upload_page")
    _no_exception(app)
    assert _button(app, "✏️ 手绘画板 →") is not None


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
    assert set(labels) == {"下载图片", "下载 .py"}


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
    app = button.click().run()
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
    app = run_button.click().run()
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
    app = _button(app, "▶ 开始执行").click().run()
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
    app = _button(app, "▶ 开始执行").click().run()
    _no_exception(app)
    for _ in range(6):
        step = _button(app, "下一步 →")
        if step is None or step.disabled:
            break
        app = step.click().run()
    assert "数据结构" not in _markdown(app)


def test_execution_page_reset_clears_cursor() -> None:
    app = _run("execution_page", _ODD_EVEN)
    app = _button(app, "▶ 开始执行").click().run()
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


# ---------------------------------------------------------------- 搭建器


def test_builder_adds_node_and_edge_from_form() -> None:
    """搭建器最核心的交互：选类型 → 参数框跟着变 → 添加后节点和边都进来。"""
    app = _run("workflow_builder")

    app.selectbox(key="builder_kind").set_value("PROCESS · 处理")
    app.run()
    _no_exception(app)

    # 关键回归：换类型后参数框必须出现（用 st.form 包起来时这里会是空的）
    assert any("assign" in item.label for item in app.text_input)

    app.text_input(key="p_PROCESS_assign").set_value("total = 1")
    app.selectbox(key="builder_source").set_value("start · 开始")
    app.run()

    app = _button(app, "添加到图").click().run()
    _no_exception(app)

    nodes = app.session_state["builder_nodes"]
    edges = app.session_state["builder_edges"]
    assert [n["kind"] for n in nodes] == ["START", "PROCESS"]
    assert edges == [{"from": "start", "to": "process_1"}]


def test_builder_requires_join_key_for_join_edges() -> None:
    """汇合边不填 join_key 必须当场拦下，不能等执行时才报。"""
    app = _run("workflow_builder")
    app.selectbox(key="builder_edge_type").set_value("join")
    app.run()
    app = _button(app, "添加到图").click().run()
    assert any("join_key" in error.value for error in app.error)
    assert len(app.session_state["builder_nodes"]) == 1  # 没被加进去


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


# ---------------------------------------------------------------- A9：切真实门面


def test_execution_page_works_with_real_app_service() -> None:
    """``app.py`` 里把 Mock 换成 ``AppService()`` 之后，页面必须照样跑得通。

    Mock 与真实服务签名一致只是必要条件；这条真跑一遍，"D9 只改一行 import"
    才算有证据。用真实门面执行 + 步进，事件流本身也来自 A4 而不是 Mock 脚本。
    """
    app = _run("execution_page", _SUM_TO_N, service="AppService()")

    run_button = _button(app, "▶ 开始执行")
    assert run_button is not None
    app = run_button.click().run()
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
    app = _button(app, "▶ 开始执行").click().run()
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
