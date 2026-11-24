"""渲染件的纯函数测试（C）。

原则：**能纯测就不点浏览器**。这条线上真正容易坏的是三件事 ——
① SVG 布局在坐标退化/间距过密时会不会糊；② 表格 NaN 清洗；
③ 下载文件名与节点 id 的 ASCII 化。三者都是纯函数，全在下面覆盖。

真正的"页面能不能点"交给 ``tests/test_interface_pages.py`` 用 AppTest 跑。
"""

from __future__ import annotations

import math
import re
from xml.etree import ElementTree as ET

import pandas as pd
import pytest

from interface import components as c
from interface.components import (
    _layout_scale,
    _positions,
    _wrap_label,
    ascii_slug,
    clean_records,
    graph_svg,
    natural_width,
    parse_json_cell,
    safe_node_id,
)
from ir.flow_ir import load_graph, parse_graph
from ir.validation import check_structure

FIXTURES = ("odd_even", "sum_to_n", "diamond_parallel")


def _fixture(name: str):
    return load_graph(f"tests/fixtures/ir/{name}.flow.json")


def _zero_position_graph():
    """坐标全是 0 的图（手绘识别失败的典型产物）。"""
    return parse_graph(
        {
            "schema_version": "1.0",
            "domain": "flowchart",
            "name": "无坐标",
            "nodes": [
                {"id": "a", "kind": "START", "label": "开始"},
                {"id": "b", "kind": "PROCESS", "label": "处理", "params": {"assign": "x = 1"}},
                {"id": "c", "kind": "END", "label": "结束"},
            ],
            "edges": [
                {"from": "a", "to": "b"},
                {"from": "b", "to": "c"},
            ],
            "variables": {},
            "provenance": {"source": "sketch", "confidence": 0.3, "needs_review": True},
        }
    )


# ---------------------------------------------------------------- SVG


@pytest.mark.parametrize("name", FIXTURES)
def test_graph_svg_contains_every_label(name: str) -> None:
    """每份样例的节点文字都要出现在 SVG 里 —— 少一个就是渲染吞节点了。"""
    graph = _fixture(name)
    svg = graph_svg(graph, mode="dark")
    assert svg.startswith("<svg")
    assert svg.rstrip().endswith("</svg>")
    for node in graph.nodes:
        first_line = _wrap_label(node.label or node.id, 18)[0]
        assert c.esc(first_line) in svg


def test_graph_svg_survives_zero_positions() -> None:
    """坐标全 0 时必须自动分层，而不是把所有节点叠在原点上。"""
    graph = _zero_position_graph()
    positions = _positions(graph)
    assert len({round(x) for x, _ in positions.values()}) >= 3

    svg = graph_svg(graph, mode="dark")
    assert svg.count(">开始<") >= 1


def test_graph_svg_survives_sentinel_position() -> None:
    """单个哨兵坐标不能撑爆画布。

    回归自真实手绘识别：``_repair_structure`` 补 END 节点时曾写死 ``y=1e6``
    当"排到最后"的标记，这个假坐标流进 IR 后 viewBox 高度变成 112 万像素，
    整张图在界面上缩成一条缝 —— 用户看到的就是"识别彻底失败"。
    """
    graph = _fixture(FIXTURES[0])
    graph.nodes[-1].position["y"] = 1_000_000.0

    positions = _positions(graph)
    assert max(y for _, y in positions.values()) < 10_000, "哨兵坐标必须被识别并重排"

    svg = graph_svg(graph, mode="dark")
    height = float(re.search(r'viewBox="[-0-9.]+ [-0-9.]+ [-0-9.]+ ([-0-9.]+)"', svg).group(1))
    assert height < 2000, f"画布高度被撑到 {height}，说明哨兵坐标没被拦下"


def test_graph_svg_highlight_adds_glow_but_only_for_target() -> None:
    graph = _fixture("odd_even")
    plain = graph_svg(graph, mode="dark")
    hot = graph_svg(graph, highlight="cond", mode="dark")
    assert 'opacity="0.08"' not in plain
    assert hot.count('opacity="0.08"') == 1


def test_graph_svg_draws_inferred_edges_dashed() -> None:
    """推断边必须是虚线 + 琥珀色 + 「推断」标签，且与实线可区分。"""
    graph = parse_graph(
        {
            "schema_version": "1.0",
            "domain": "flowchart",
            "name": "含推断边",
            "nodes": [
                {"id": "a", "kind": "START", "label": "开始", "position": {"x": 0, "y": 0}},
                {"id": "b", "kind": "END", "label": "结束", "position": {"x": 220, "y": 0}},
            ],
            "edges": [{"from": "a", "to": "b", "inferred": True}],
            "variables": {},
            "provenance": {"source": "sketch", "confidence": 0.4, "needs_review": True},
        }
    )
    svg = graph_svg(graph, mode="dark")
    assert 'stroke-dasharray="7 5"' in svg
    assert "推断" in svg


def test_graph_svg_edges_are_straight_lines() -> None:
    """边必须是直线段（``M … L …``），不是弯曲的贝塞尔曲线。

    锁的是一个产品决定：曲线在两条边贴得近时会互相穿插，"谁接谁"看不出来；
    换成直线后上下走向一眼成立。这里同时拦住"哪天顺手把曲线加回来"。
    """
    graph = _fixture("odd_even")
    svg = graph_svg(graph, mode="dark")
    paths = re.findall(r'<path d="([^"]+)" fill="none"', svg)
    assert len(paths) == len(graph.edges)
    for d in paths:
        assert d.startswith("M ") and " L " in d and " C " not in d, d


def test_edge_label_sits_on_the_middle_of_its_line() -> None:
    """带标签的边，标签框中心必须落在线段中点上。

    直线化以后标签还按旧曲线的"曲率中点"摆，就会飘到线外面去，
    看着像标签和连线不是一回事。
    """
    graph = parse_graph(
        {
            "schema_version": "1.0",
            "domain": "flowchart",
            "name": "带标签",
            "nodes": [
                {"id": "a", "kind": "START", "label": "开始", "position": {"x": 0, "y": 0}},
                {"id": "b", "kind": "END", "label": "结束", "position": {"x": 40, "y": 260}},
            ],
            "edges": [{"from": "a", "to": "b", "label": "是"}],
            "variables": {},
            "provenance": {"source": "manual", "confidence": 1.0, "needs_review": False},
        }
    )
    svg = graph_svg(graph, mode="dark")
    line = re.search(r'<path d="M ([\-0-9.]+),([\-0-9.]+) L ([\-0-9.]+),([\-0-9.]+)" fill="none"', svg)
    assert line is not None
    x1, y1, x2, y2 = (float(v) for v in line.groups())
    # 标签框是页面上唯一 rx="6" 的矩形（节点框 rx=13，选中光圈 rx≈9）
    box = re.search(
        r'<rect x="([\-0-9.]+)" y="([\-0-9.]+)" width="([\-0-9.]+)" height="([\-0-9.]+)" rx="6"', svg
    )
    assert box is not None
    bx, by, bw, bh = (float(v) for v in box.groups())
    assert bx + bw / 2 == pytest.approx((x1 + x2) / 2, abs=0.8)
    assert by + bh / 2 == pytest.approx((y1 + y2) / 2, abs=0.8)


def test_svg_document_is_a_standalone_file() -> None:
    """下载出去的文件要能独立打开：XML 声明 + 绝对宽高 + 自带底色。

    页面里的 svg 靠 ``width="100%"`` 和外层 CSS 撑开，存成文件后那套全没了；
    宽高不写死，某些看图工具会按 1px 画成一团。底色同理：不铺一层，深色主题的
    图落到白底文档里就是一片看不清的浅字。
    """
    graph = _fixture("odd_even")
    doc = c.svg_document(graph, mode="dark")
    assert doc.startswith('<?xml version="1.0" encoding="UTF-8"?>')
    assert 'width="100%"' not in doc
    assert "max-width" not in doc

    root = ET.fromstring(doc)
    assert root.tag.endswith("svg")
    assert root.get("viewBox")
    assert float(root.get("width")) > 200
    assert float(root.get("height")) > 150
    background = root[0]
    assert background.tag.endswith("rect")
    assert background.get("fill") == c.theme.palette("dark")["bg"]
    # 节点文字跟着一起出去，否则"下载了一张空图"
    assert "奇数" in doc


def test_svg_document_of_empty_graph_is_empty() -> None:
    assert c.svg_document(None, mode="dark") == ""


def test_download_keys_differ_for_chinese_graph_names() -> None:
    """两张中文名的图不能算出同一个下载 key。

    中文名过 ``ascii_slug`` 后全塌成回落值 ``graph``；如果 key 只用 slug，
    一页出现两张图就会 DuplicateWidgetID 白屏 —— 而这一幕恰恰是本项目最
    常见的样子（图名几乎都是中文）。
    """
    a, b = _fixture("odd_even"), _fixture("sum_to_n")
    assert a.name != b.name
    assert c._download_key(a) != c._download_key(b)
    # 同一张图两次算出来的 key 必须一样，否则每次 rerun 都换控件
    assert c._download_key(a) == c._download_key(a)


def test_graph_svg_empty_graph_returns_empty_string() -> None:
    assert graph_svg(None, mode="dark") == ""


def test_graph_svg_clickable_wraps_each_node_in_a_group() -> None:
    """``clickable=True`` 时每个节点包一层 ``<g data-node="id">``。

    校正页靠这个属性把"点了哪个框"回传给 Python；包错一层点不动，
    包多一层就会一个框命中两次。
    """
    graph = _fixture("odd_even")
    svg = graph_svg(graph, mode="dark", clickable=True)
    assert svg.count('data-node="') == len(graph.nodes)
    assert svg.count("<g ") == len(graph.nodes)


def test_graph_svg_can_hide_internal_ids() -> None:
    """``n3`` 那行技术标识要能关掉：校正页上它只是噪音。"""
    graph = _fixture("odd_even")
    assert 'font-family="monospace"' in graph_svg(graph, mode="dark")
    assert 'font-family="monospace"' not in graph_svg(graph, mode="dark", show_ids=False)


def test_layout_scale_expands_tight_spacing() -> None:
    """间距只有 160、框宽 156 —— 必须拉开或缩框，否则框会连成一片。

    这里直接喂坐标给 ``_layout_scale``，不经过 ``_positions``：渲染已经一律走
    分层布局（间距 250），再拿夹具坐标去测就是在测一条不再存在的路径。
    这条函数仍要单独守着 —— 它服务的对象是"别处传进来的任意坐标"。
    """
    graph = _fixture("sum_to_n")
    # 按夹具原来的 160px 间距铺一遍（键必须是真实的节点 id，否则连边关系对不上）
    tight = {n.id: (i * 160.0, 0.0) for i, n in enumerate(graph.nodes)}
    spread, shrink = _layout_scale(tight, graph.edges)
    assert 1.0 <= spread <= 1.2
    assert 0.78 <= shrink <= 1.0
    assert spread > 1.0 or shrink < 1.0, "贴太近的图必须被调整，否则框会连成一片"


def test_layered_positions_are_already_roomy() -> None:
    """分层布局给出的间距不该再需要缩放 —— 需要缩放说明布局本身排得太挤。

    这是上面那条的"另一半"：以前夹具的 160px 坐标必须靠 ``_layout_scale`` 救，
    现在布局直接按 250px 排，救火的那一步就不该再被触发。
    """
    graph = _fixture("sum_to_n")
    spread, shrink = _layout_scale(_positions(graph), graph.edges)
    assert (spread, shrink) == (1.0, 1.0)


def test_layout_scale_keeps_roomy_graph_untouched() -> None:
    """间距本来就够（260 > 156 框宽 + 58 余量）时不该被无端缩放。"""
    graph = load_graph("tests/fixtures/ir/odd_even.flow.json")  # 间距 160，先改大
    for node in graph.nodes:
        node.position = {"x": node.position["x"] * 1.7, "y": node.position["y"]}
    spread, shrink = _layout_scale(_positions(graph), graph.edges)
    assert (spread, shrink) == (1.0, 1.0)


def test_natural_width_matches_viewbox_width() -> None:
    """``natural_width`` 存在的唯一理由就是"图比容器宽时提示可以拖动"，
    所以它必须和 SVG 自己的 viewBox 宽完全一致，否则提示会在边界上撒谎。"""
    graph = _fixture("sum_to_n")
    svg = graph_svg(graph, mode="dark")
    vb_w = float(svg.split('viewBox="')[1].split('"')[0].split()[2])
    assert natural_width(graph) == pytest.approx(vb_w, abs=0.2)


def test_natural_width_is_empty_for_no_graph() -> None:
    assert natural_width(None) == 0.0


# ---------------------------------------------------------------- 文本折行


def test_wrap_label_breaks_cjk_and_truncates() -> None:
    lines = _wrap_label("输入订单金额并判断是否满足满减条件", 10)
    assert len(lines) == 2
    assert lines[-1].endswith("…")
    # 每行不超过给定显示宽度（中文按 2 计）
    assert all(sum(2 if ord(ch) > 127 else 1 for ch in line) <= 11 for line in lines)


def test_wrap_label_keeps_short_text_on_one_line() -> None:
    assert _wrap_label("开始", 18) == ["开始"]


# ---------------------------------------------------------------- 表格清洗


def test_clean_records_drops_nan_and_blank() -> None:
    """这是 Streamlit + 表格的头号坑：空单元格回来是 NaN，直接进 pydantic 就炸。"""
    frame = pd.DataFrame(
        [
            {"id": "cond", "label": "判断", "params": "", "extra": None},
            {"id": "end", "label": float("nan"), "params": '{"a": 1}', "extra": "x"},
        ]
    )
    rows = clean_records(frame)
    assert rows[0] == {"id": "cond", "label": "判断"}
    assert rows[1] == {"id": "end", "params": '{"a": 1}', "extra": "x"}


def test_clean_records_converts_numpy_scalars() -> None:
    frame = pd.DataFrame([{"step": 3, "score": 0.75}])
    row = clean_records(frame)[0]
    assert type(row["step"]) is int
    assert type(row["score"]) is float


def test_clean_records_handles_empty_input() -> None:
    assert clean_records(None) == []
    assert clean_records(pd.DataFrame()) == []


# ---------------------------------------------------------------- JSON 单元格


def test_parse_json_cell_valid() -> None:
    assert parse_json_cell('{"expr": "n % 2 == 0"}') == ({"expr": "n % 2 == 0"}, None)


def test_parse_json_cell_blank_is_empty_dict() -> None:
    assert parse_json_cell("") == ({}, None)
    assert parse_json_cell(None) == ({}, None)


def test_parse_json_cell_reports_error_without_raising() -> None:
    """用户手打错 JSON 只该看到一句提示，不该整页崩掉连草稿一起丢。"""
    params, error = parse_json_cell("{expr: bad}")
    assert params == {}
    assert error and "JSON" in error

    params, error = parse_json_cell("[1, 2, 3]")
    assert params == {}
    assert error and "对象" in error


# ---------------------------------------------------------------- 命名


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("node 1", "node_1"),
        ("  cond  ", "cond"),
        ("a.b/c", "a_b_c"),
    ],
)
def test_safe_node_id_cleans_whitespace_and_symbols(raw: str, expected: str) -> None:
    assert safe_node_id(raw) == expected


def test_safe_node_id_falls_back_when_empty() -> None:
    assert safe_node_id("", fallback="n1") == "n1"


def test_ascii_slug_for_download_filenames() -> None:
    """中文项目名不能直接进文件名（Windows + 浏览器下载会乱码）。"""
    assert ascii_slug("判断奇偶") == "graph"
    assert ascii_slug("sum-to-n_v2") == "sum-to-n_v2"
    assert ascii_slug("累加 case1") == "case1"


# ---------------------------------------------------------------- 与 IR 的一致性


def test_zero_position_graph_is_structurally_valid() -> None:
    """测试用的"无坐标图"本身得是合法图，否则上面的断言没有意义。"""
    assert check_structure(_zero_position_graph()) == []


def test_component_kind_catalog_covers_all_ir_kinds() -> None:
    """``KIND_ZH`` 少一种，图例/无障碍标签就会缺一块。"""
    from ir.flow_ir import NodeKind

    assert set(c.KIND_ZH) == {k.value for k in NodeKind}


def test_nan_check_uses_math() -> None:
    """守住 clean_records 里 NaN 判定用的是真 NaN，不是字符串 "nan"。"""
    assert math.isnan(float("nan"))
    assert clean_records(pd.DataFrame([{"x": float("nan")}])) == [{}]


# ---------------------------------------------------------------- 时间轴窗口


@pytest.mark.parametrize(
    ("total", "cursor", "expected"),
    [
        (600, 0, (0, 21)),        # 第一条：只往后看
        (600, 300, (220, 321)),   # 中间：前后都有
        (600, 599, (519, 600)),   # 最后一条：窗口被末尾截断，不能越界
        (30, 10, (0, 30)),        # 不足一屏：全渲染，不做无意义的省略
        (0, 0, (0, 0)),           # 空流：交给 empty_state
    ],
)
def test_timeline_window_is_bounded(total: int, cursor: int, expected: tuple[int, int]) -> None:
    """时间轴只渲染游标附近的窗口。

    理由是硬的：事件流上限 2 万条，全量渲染 = 两万个 DOM 节点 + 几 MB HTML，
    浏览器会卡死。而回放页要看的是"当前这步和上下文"，不是从头翻到尾。
    """
    assert c.timeline_window(total, cursor) == expected


def test_timeline_window_never_exceeds_the_cap() -> None:
    """任何游标位置下，渲染条数都不能超过 前后窗口之和。"""
    cap = c._WINDOW_BEFORE + c._WINDOW_AFTER + 1
    for cursor in (0, 1, 500, 19_999):
        start, end = c.timeline_window(20_000, cursor)
        assert 0 <= start <= cursor < end <= 20_000
        assert end - start <= cap


# ---------------------------------------------------------------- 等待卡


def test_working_markup_has_title_hint_and_steps() -> None:
    """识别 / 补全时的等待卡：标题、耗时预期、阶段说明一个都不能少。

    这三个是替代 ``st.spinner`` 的全部理由——细圈只说明"在转"，说不出
    "在等什么、大概多久、卡在哪一步"，用户等 20 秒就开始怀疑死机。
    """
    html = c.working_markup("正在读这张手绘图", "通常 10–25 秒", ["读框线", "认文字", "连拓扑"])
    assert "正在读这张手绘图" in html
    assert "通常 10–25 秒" in html
    assert html.count("<b>") == 3
    assert html.count("<em>→</em>") == 2       # 箭头数 = 阶段数 - 1
    assert "s2w-work-bar" in html              # 流动条必须在，否则又变回一行字


def test_working_markup_escapes_and_omits_empty_parts() -> None:
    """标题来自用户输入（项目名 / 节点文字），必须转义；空的可选部分不留空壳。"""
    html = c.working_markup("<img src=x onerror=alert(1)>")
    assert "<img" not in html
    assert "&lt;img" in html
    assert "s2w-work-hint" not in html
    assert "s2w-work-steps" not in html


# ---------------------------------------------------------------- 走线：别压住内容

#: 用户截图里那张图：没有坐标，有个 while 循环，还有一个同层的"置假 → 加一"。
#: 这类图以前每条边都是"两个框中心的直连"，于是斜线从别的框上穿过去、
#: 两条线交叉，`False` 标签直接压在节点 id 上 —— 看着像渲染坏了。
_ROUTING_PAYLOAD: dict = {
    "schema_version": "1.0",
    "domain": "flowchart",
    "name": "判断素数",
    "provenance": {"source": "text", "confidence": 0.8, "needs_review": False},
    "nodes": [
        {"id": "start", "kind": "START", "label": "开始"},
        {"id": "in_n", "kind": "INPUT", "label": "输入 n", "params": {"var": "n"}},
        {"id": "init_i", "kind": "PROCESS", "label": "i = 2", "params": {"assign": "i = 2"}},
        {
            "id": "loop",
            "kind": "WHILE",
            "label": "i * i <= n ?",
            "params": {"expr": "i * i <= n"},
        },
        {
            "id": "cond_early",
            "kind": "CONDITION",
            "label": "n % i == 0 ?",
            "params": {"expr": "n % i == 0"},
        },
        {
            "id": "set_false2",
            "kind": "PROCESS",
            "label": "is_prime = False",
            "params": {"assign": "is_prime = False"},
        },
        {
            "id": "inc_i",
            "kind": "PROCESS",
            "label": "i = i + 1",
            "params": {"assign": "i = i + 1"},
        },
        {"id": "out", "kind": "OUTPUT", "label": "输出 is_prime", "params": {"expr": "is_prime"}},
        {"id": "end", "kind": "END", "label": "结束"},
    ],
    "edges": [
        {"from": "start", "to": "in_n"},
        {"from": "in_n", "to": "init_i"},
        {"from": "init_i", "to": "loop"},
        {"from": "loop", "to": "cond_early", "label": "True", "type": "conditional"},
        {"from": "loop", "to": "out", "label": "False", "type": "conditional"},
        {"from": "cond_early", "to": "set_false2", "label": "True", "type": "conditional"},
        {"from": "cond_early", "to": "inc_i", "label": "False", "type": "conditional"},
        {"from": "set_false2", "to": "inc_i"},
        {"from": "inc_i", "to": "loop"},
        {"from": "out", "to": "end"},
    ],
    "variables": {"n": {"type": "int"}, "i": {"type": "int"}},
}


def _routing_graph():
    return parse_graph(_ROUTING_PAYLOAD)


def _segment_hits_box(
    x1: float, y1: float, x2: float, y2: float, cx: float, cy: float, hw: float, hh: float
) -> bool:
    """线段是否穿过这个框：沿线段采 24 个点，逐个判是否落在框内。

    采样而不是精确求交，是因为要回答的问题很粗暴——"眼睛会不会觉得它压过去了"，
    而眼睛看的是线段经过的那一片区域。采样少了两条线贴边时容易漏判，
    多了全是无用计算，24 段是拿 `prime` 那张密集图试出来的。
    """
    for step in range(1, 24):
        t = step / 24.0
        if abs(x1 + (x2 - x1) * t - cx) <= hw and abs(y1 + (y2 - y1) * t - cy) <= hh:
            return True
    return False


def _edge_hits(graph) -> list[tuple[int, str]]:
    """哪几条边从"和自己无关的框"上压过去了。"""
    frame = c._frame(graph)
    hits: list[tuple[int, str]] = []
    for index, edge in enumerate(graph.edges):
        points = c._edge_points(frame, edge, index)
        for node in graph.nodes:
            if node.id in {edge.from_, edge.to}:
                continue
            cx, cy = frame.pos[node.id]
            hw, hh = frame.sizes[node.id][0] / 2, frame.sizes[node.id][1] / 2
            if any(
                _segment_hits_box(x1, y1, x2, y2, cx, cy, hw, hh)
                for (x1, y1), (x2, y2) in zip(points, points[1:], strict=False)
            ):
                hits.append((index, node.id))
                break
    return hits


def test_no_edge_passes_through_an_unrelated_box() -> None:
    """**这条是用户报的那个问题**：线条不许从别的框上穿过去。

    以前是"两个框中心的直连"，斜线必然压框；现在长边绕、回边走图下方，
    这条断言就是把"不许压框"钉死在几何上（不是靠肉眼看截图）。
    """
    assert _edge_hits(_routing_graph()) == []


def test_loop_back_edge_is_routed_under_every_node() -> None:
    """循环回到循环头那条线：从右边出、绕到全图右侧、再从底下回到循环头下方。

    直接往正下方出会被"同一列、排在自己下面的兄弟节点"挡住 —— 这正是截图里
    那条斜线穿框的成因之一。这里同时锁方向和"确实低过所有框"。
    """
    graph = _routing_graph()
    frame = c._frame(graph)
    index = next(
        i for i, e in enumerate(graph.edges) if e.from_ == "inc_i" and e.to == "loop"
    )
    route = frame.routes[index]
    assert route.exit_side == "right" and route.entry_side == "bottom"

    dip = max(y for _x, y in route.points)
    bottoms = [frame.pos[n.id][1] + frame.sizes[n.id][1] / 2 for n in graph.nodes]
    assert dip > max(bottoms), f"回边走得太高（{dip}），会压到框"

    channel = route.points[0][0]
    assert channel > max(x for x, _y in frame.pos.values()), "回边没绕出最右侧的框"


def test_same_level_edge_is_a_straight_vertical_drop() -> None:
    """同层两节点（置假 → 加一）之间是一条竖直直连。

    分层布局里一层占一列，所以同层的两个框必然上下对齐——直连就是一根竖线。
    早先给它们绕了一条"缝里的走线"，画出来是个多余的小方框，看着像凭空多了
    一个框；这条测试就是防止那个绕路被重新加回来。
    """
    graph = _routing_graph()
    frame = c._frame(graph)
    index = next(
        i for i, e in enumerate(graph.edges) if e.from_ == "set_false2" and e.to == "inc_i"
    )
    route = frame.routes[index]
    assert route.points == (), f"同层直连不该有拐点：{route.points}"
    assert (route.exit_side, route.entry_side) == ("bottom", "top")

    points = c._edge_points(frame, graph.edges[index], index)
    assert len(points) == 2
    (x1, _y1), (x2, _y2) = points
    assert abs(x1 - x2) < 0.01, "同层边应该是一根竖线"


def test_crossing_reduction_keeps_true_branch_above_false() -> None:
    """重心迭代会重排同层，但**不许**把 True / False 的上下关系弄反。"""
    odd_even = _fixture("odd_even")
    positions = _positions(odd_even)
    conditional = next(n for n in odd_even.nodes if n.kind.value == "CONDITION")
    outgoing = {e.label: e.to for e in odd_even.edges if e.from_ == conditional.id}
    assert positions[outgoing["True"]][1] < positions[outgoing["False"]][1]


@pytest.mark.parametrize(
    "name", ["circle_area", "factorial", "odd_even", "prime", "sum_to_n", "stack_bracket", "linked_max"]
)
def test_no_edge_is_drawn_as_a_diagonal(name: str) -> None:
    """**所有边都必须是水平或竖直的**，一条斜线都不许有。

    斜线才是"线条交叉、挡住"的真正来源：一条斜线要横穿好几个通道，
    和谁相交全靠运气，读的人也没法顺着走。分支错层（True 往上、False 往下）
    尤其容易退化成斜线 —— 那正是 ``prime`` 图上一次出现 5 条斜线的原因。

    这个断言扫的是**画出来的几何**而不是 route 数据，所以连"没给 route 的边"
    也一起管住：只要折线上出现一段既非水平也非竖直，就红。
    """
    graph = _fixture(name)
    frame = c._frame(graph)
    for index, edge in enumerate(graph.edges):
        points = c._edge_points(frame, edge, index)
        for (x1, y1), (x2, y2) in zip(points, points[1:], strict=False):
            assert abs(x1 - x2) < 0.01 or abs(y1 - y2) < 0.01, (
                f"{name} 的边 {edge.from_} → {edge.to} 有一段斜线："
                f"({x1:.1f},{y1:.1f}) → ({x2:.1f},{y2:.1f})"
            )


def test_branch_labels_do_not_pile_up_on_the_shared_stub() -> None:
    """两条分支边的标签不许叠在同一个位置 —— 这是 `True`/`False` 撞车的真实现场。

    `cond → 偶数` 和 `cond → 奇数` 从同一个菱形出发，头一段水平线几乎是共用的：
    一条 51px、一条 67px。按"最长水平段"挑，两个都挑中那段共用的小尾巴，
    标签只差 8px，也就叠成一坨（图上看只剩一个 `False`）。
    规则因此改成"靠目标框的那段水平线"，这里按当时的真实坐标钉住。
    """
    true_edge = [(574.0, 0.0), (625.0, 0.0), (625.0, -59.0), (672.0, -59.0)]
    false_edge = [(574.0, 0.0), (641.0, 0.0), (641.0, 59.0), (672.0, 59.0)]

    _d, tx, ty = c._polyline(true_edge)
    _d, fx, fy = c._polyline(false_edge)

    assert (tx, ty) == (648.5, -59.0)
    assert (fx, fy) == (656.5, 59.0)
    assert abs(ty - fy) > 80.0, "两个标签的纵向距离不够，会叠在一起"


def test_a_short_last_segment_falls_back_to_the_longest_one() -> None:
    """最后那段短到放不下字（< 12px）时退回最长的一段，别把标签挤到框边上。"""
    points = [(0.0, 0.0), (200.0, 0.0), (200.0, 100.0), (205.0, 100.0)]
    _d, mx, my = c._polyline(points)
    assert (mx, my) == (100.0, 0.0)


def test_labels_prefer_a_horizontal_segment() -> None:
    """标签挂**水平**段，哪怕它不是最长的那段。

    标签是横排文字放进一个横向胶囊里。挂在竖线上等于让线从文字中间穿过去，
    还会和线糊在一起——`prime` 图上两个 `False` 就是这么叠在一条竖线上的。
    所以：有水平段就挂水平段（取最长的），完全没有水平段才退回竖段并向右让开。
    """
    points = [(0.0, 0.0), (0.0, 200.0), (10.0, 200.0)]
    _d, mx, my = c._polyline(points)
    assert (mx, my) == (5.0, 200.0)


def test_labels_step_aside_when_the_whole_run_is_vertical() -> None:
    """整条边全是竖的（同层竖直通道）：标签向右让开半个胶囊，不压线。"""
    _d, mx, my = c._polyline([(100.0, 0.0), (100.0, 200.0), (100.0, 260.0)])
    assert my == 100.0  # 最长竖段（0→200）的中点
    assert mx > 100.0 + 20.0  # 让开的距离足够放下文字胶囊


def test_a_plain_two_point_edge_keeps_its_midpoint() -> None:
    """两个点直连的边没有别的落脚点，标签就跨在线上，不为了"整齐"挪偏。"""
    _d, mx, my = c._polyline([(0.0, 0.0), (0.0, 200.0)])
    assert (mx, my) == (0.0, 100.0)
