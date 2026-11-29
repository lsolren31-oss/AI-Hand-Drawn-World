"""技术路线图渲染器（``diagram/``）的测试。

这张图是要印进论文的，所以错误的代价不是"报个 bug"，而是"印出来才发现字叠在一起"。
下面按**会真的发生**的坏法分组，每组都对应一次实际踩到的坑：

1. **spec 校验**：位置要说清是第几行第几列。图里少一个字没人看得出，标题填错栏
   却会安静地印出去。
2. **量高 = 绘制**：`_panel_height` 与 `_draw_panel_content` 各算一遍高度，只要两边
   对着同一份内容给出不同答案，最后一张卡片的字就会压到边框上（或下面空一大块）。
   这条靠"同一函数产出的数字"保证，测试锁的是**产物里没有越界坐标**。
3. **chip 不丢失**：早先版本放不下就 `break`，那排标签会静默消失 —— 图上少两个标签
   不会报错，只有人在答辩时才会发现"我明明写了"。
4. **印刷字号**：正文磅数只跟印刷宽度有关，跟 ``width`` 无关。这条最容易想反，
   一旦哪天有人把 ``width`` 当成"字号旋钮"，图会悄无声息地小一半。
5. **外观不雷同**：风格由内容指纹决定（可复现，重出不跳变），18 套组合都要能出图、
   两两不同；颜色是算出来的，深色字/浅底必须过 WCAG AA；四个槽位要靠色相分开
   （亮度分不开它们）；三种版式必须是结构级差异，不能只是换了配色。

所有断言只看 SVG 文本本身（不引浏览器、不引 cairo），因此跑在 CI 的无依赖环境里。
"""

from __future__ import annotations

import json
import re
import xml.etree.ElementTree as ET
from pathlib import Path

import pytest

from diagram import Roadmap, SpecError, dumps, load, render, render_to_file, save, svg_document
from diagram.palette import contrast, hue
from diagram.svg import measure, physical, text_width, wrap
from diagram.theme import LOOKS, THEMES, resolve, style_for

SVG_NS = "{http://www.w3.org/2000/svg}"
EXAMPLE = Path(__file__).resolve().parent.parent / "data" / "examples" / "sketch2world.roadmap.json"


# ---------------------------------------------------------------- 造 spec 的小工具


def _minimal(**over: object) -> dict:
    """一份能渲染的最小 spec，用例只覆盖自己关心的字段。"""
    data: dict = {
        "title": "标题",
        "columns": [{"title": "甲", "accent": "blue"}],
        "rows": [{"title": "第一步", "cells": ["一个内容块"]}],
    }
    data.update(over)
    return data


def _rects(svg: str) -> list[dict[str, float]]:
    """取出所有 rect 的几何（用来查越界）。"""
    root = ET.fromstring(svg)
    out = []
    for node in root.iter(f"{SVG_NS}rect"):
        out.append({k: float(v) for k, v in node.attrib.items() if k in ("x", "y", "width", "height")})
    return out


# ---------------------------------------------------------------- 1. spec 校验


def test_roadmap_requires_title_and_columns() -> None:
    with pytest.raises(SpecError, match="缺少必填字段：title"):
        Roadmap.of({"columns": [{"title": "甲"}]})
    with pytest.raises(SpecError, match="缺少必填字段：columns"):
        Roadmap.of({"title": "标题"})


def test_roadmap_rejects_too_many_columns() -> None:
    with pytest.raises(SpecError, match="本版式支持 1~4 列"):
        Roadmap.of(_minimal(columns=[{"title": str(i)} for i in range(5)]))


def test_roadmap_rejects_too_many_rows() -> None:
    rows = [{"title": f"第{i}步", "cells": ["x"]} for i in range(10)]
    with pytest.raises(SpecError, match="超过 9 行"):
        Roadmap.of(_minimal(rows=rows))


def test_roadmap_rejects_more_cells_than_columns() -> None:
    with pytest.raises(SpecError, match=r"rows\[0\]\.cells 有 2 个"):
        Roadmap.of(_minimal(rows=[{"title": "第一步", "cells": ["a", "b"]}]))


def test_roadmap_rejects_unknown_accent_and_says_what_is_allowed() -> None:
    roadmap = Roadmap.of(
        _minimal(columns=[{"title": "甲", "accent": "red"}])
    )
    with pytest.raises(SpecError, match="不认识"):
        roadmap.validate()


def test_roadmap_rejects_empty_row() -> None:
    """四列全空的行 = 一条横线，读者会以为漏了内容；直接拒绝。"""
    roadmap = Roadmap.of(_minimal(rows=[{"title": "空行", "cells": [None]}]))
    with pytest.raises(SpecError, match="四列都空"):
        roadmap.validate()


def test_roadmap_rejects_bad_width_and_print_cm() -> None:
    with pytest.raises(SpecError, match="超出合理范围"):
        Roadmap.of(_minimal(width=200))
    with pytest.raises(SpecError, match="print_cm"):
        Roadmap.of(_minimal(print_cm=200))


def test_cells_are_padded_to_column_count() -> None:
    """``cells`` 少于列数时补 ``None``，绘制方按返回值下标对齐，不用自己判长度。"""
    roadmap = Roadmap.of(
        _minimal(
            columns=[{"title": "甲"}, {"title": "乙"}, {"title": "丙"}],
            rows=[{"title": "第一步", "cells": ["只有第一列"]}],
        )
    )
    assert len(roadmap.rows[0].cells) == 3
    assert roadmap.rows[0].cells[1] is None


def test_cell_accepts_plain_string_and_object() -> None:
    roadmap = Roadmap.of(
        _minimal(
            columns=[{"title": "甲"}, {"title": "乙"}],
            rows=[{"title": "第一步", "cells": ["字符串", {"header": "乙：", "chips": ["标签"]}]}],
        )
    )
    assert roadmap.rows[0].cells[0].paragraphs == ["字符串"]
    assert roadmap.rows[0].cells[1].header == "乙："
    assert roadmap.rows[0].cells[1].chips == ["标签"]


# ---------------------------------------------------------------- 2. 渲染出的 SVG 结构


def test_render_emits_well_formed_svg_with_matching_viewbox() -> None:
    roadmap = Roadmap.of(_minimal())
    svg = render(roadmap)
    root = ET.fromstring(svg)  # 不合法 XML 会在这里抛
    width, height = measure(roadmap)
    assert root.attrib["viewBox"] == f"0 0 {width:.0f} {height:.0f}"
    assert root.attrib["width"] == f"{width:.0f}"
    assert root.attrib["aria-label"] == "标题"


def test_render_escapes_xml_metacharacters() -> None:
    """标题里出现 ``&`` / ``<`` 时不能让整份 SVG 变成非法 XML。"""
    roadmap = Roadmap.of(_minimal(title="A & B <对比>"))
    root = ET.fromstring(render(roadmap))
    assert root.attrib["aria-label"] == "A & B <对比>"


def test_print_cm_sets_physical_size_attributes() -> None:
    roadmap = Roadmap.of(_minimal(print_cm=17))
    root = ET.fromstring(render(roadmap))
    assert root.attrib["width"] == "17cm"
    assert root.attrib["height"].endswith("cm")


def test_no_rect_escapes_the_canvas() -> None:
    """所有矩形（卡片、色条、药丸）都必须落在画布内。

    越界不会让 SVG 报错，只会让卡片被裁一条边 —— 截图里看不出来，印出来才发现。
    """
    width, height = measure(load(EXAMPLE))
    for rect in _rects(render(load(EXAMPLE))):
        if "x" not in rect:
            continue
        assert rect["x"] >= -0.5, rect
        assert rect["x"] + rect["width"] <= width + 0.5, rect
        assert rect["y"] + rect["height"] <= height + 0.5, rect


def test_render_grows_taller_when_content_grows() -> None:
    """加一行必须让图变高，而不是把那行挤掉。"""
    one = Roadmap.of(_minimal(rows=[{"title": "第一步", "cells": ["x"]}]))
    two = Roadmap.of(
        _minimal(rows=[{"title": "第一步", "cells": ["x"]}, {"title": "第二步", "cells": ["y"]}])
    )
    assert measure(two)[1] > measure(one)[1]


def test_render_survives_empty_footer_and_missing_panels() -> None:
    roadmap = Roadmap.of(_minimal())
    assert roadmap.footer is None and roadmap.panels == []
    ET.fromstring(render(roadmap))


# ---------------------------------------------------------------- 3. 折行与 chip


def test_wrap_keeps_every_line_inside_the_width() -> None:
    text = "连通块聚类定位每格文字区域，再整图读结构与标签；两条读写通道谁认得多用谁。"
    lines = wrap(text, 22.0, 200.0)
    assert "".join(lines) == text, "折行不能吞字"
    assert all(text_width(line, 22.0) <= 200.0 + 1e-6 for line in lines)


def test_wrap_prefers_breaking_latin_at_spaces() -> None:
    lines = wrap("AST CONDITION LOOP 混在中文字里也要能断开", 20.0, 120.0)
    assert "".join(lines).replace(" ", "") == (
        "ASTCONDITIONLOOP混在中文字里也要能断开"
    )


def test_every_chip_appears_in_the_output() -> None:
    """放不下就换行，绝不静默丢标签。早先版本超宽直接 ``break``，标签会消失。"""
    chips = [f"标签{i}" for i in range(8)]
    roadmap = Roadmap.of(
        _minimal(
            columns=[{"title": "甲"}],
            rows=[{"title": "第一步", "cells": [{"paragraphs": ["正文"], "chips": chips}]}],
        )
    )
    svg = render(roadmap)
    missing = [chip for chip in chips if chip not in svg]
    assert missing == []


def test_many_chips_make_the_row_taller() -> None:
    """chips 换行后高度要跟着长，否则最后一行标签会压到卡片边框上。

    用三列而不是一列：单列时卡片宽约 1400 单位，十个短标签也放得下，测不出换行。
    """
    def rows(chips: list[str]) -> list[dict]:
        return [{"title": "第一步", "cells": [{"paragraphs": ["正文"], "chips": chips}, None, None]}]

    columns = [{"title": "甲"}, {"title": "乙"}, {"title": "丙"}]
    few = Roadmap.of(_minimal(columns=columns, rows=rows(["短"])))
    many = Roadmap.of(_minimal(columns=columns, rows=rows([f"标签{i}" for i in range(12)])))
    assert measure(many)[1] > measure(few)[1]


def test_long_panel_title_wraps_instead_of_overflowing() -> None:
    """表头标题长到药丸装不下时折行，药丸跟着长高（不缩字号）。"""
    short = Roadmap.of(_minimal(panels=[{"title": "解析", "subtitle": "P"}]))
    long = Roadmap.of(_minimal(panels=[{"title": "很长很长的解析通道名字", "subtitle": "P"}]))
    svg = render(long)
    ET.fromstring(svg)
    assert measure(long)[1] >= measure(short)[1]


# ---------------------------------------------------------------- 4. 印刷字号


def test_body_pt_at_a4_column_is_readable() -> None:
    """双栏 17cm 印刷时正文应 ≥6pt：这是这张图能不能进论文的硬指标。"""
    info = physical(load(EXAMPLE), 17)
    assert 6.0 <= info["body_pt"] <= 9.0, info
    assert 15.0 <= info["height_cm"] <= 24.0, "整页范围，超了就该减内容"


def test_body_pt_ignores_the_width_knob() -> None:
    """``width`` 只改坐标精度，不改字号 —— 这条最容易被想反。"""
    narrow = load(EXAMPLE)
    narrow.width = 800
    wide = load(EXAMPLE)
    wide.width = 2400
    assert physical(narrow, 17)["body_pt"] == pytest.approx(physical(wide, 17)["body_pt"])
    assert measure(narrow)[1] / 800 == pytest.approx(measure(wide)[1] / 2400, rel=0.02)


def test_physical_falls_back_to_96dpi_without_print_cm() -> None:
    roadmap = Roadmap.of(_minimal())
    info = physical(roadmap)
    assert info["width_cm"] == pytest.approx(roadmap.width / 96 * 2.54, rel=0.01)


# ---------------------------------------------------------------- 5. 读写往返


def test_save_then_load_roundtrips(tmp_path: Path) -> None:
    original = load(EXAMPLE)
    path = save(original, tmp_path / "x.roadmap.json")
    again = load(path)
    assert again.title == original.title
    assert again.print_cm == original.print_cm
    assert len(again.rows) == len(original.rows)
    assert again.footer is not None and original.footer is not None
    assert again.footer.center == original.footer.center
    assert again.rows[0].cells[0].chips == original.rows[0].cells[0].chips


def test_dumps_is_the_same_text_save_writes(tmp_path: Path) -> None:
    """``dumps`` 与 ``save`` 必须是同一份序列化。

    界面"下载 spec"和"预览 JSON"都走 ``dumps``（不再为了拿一段文本建临时目录）。
    两边分叉的话，界面上看到的内容和导出的文件就会不一致 —— 那种 bug 没人会想到去查。
    """
    roadmap = load(PROTOCOL)
    text = dumps(roadmap)
    assert text == save(roadmap, tmp_path / "x.roadmap.json").read_text(encoding="utf-8")
    assert text.endswith("\n"), "文件末尾留一个换行，diff 才干净"
    assert "\\u" not in text, "中文不能被转义成 \\uXXXX，手改 JSON 的人看不懂"


def test_load_reports_json_line_and_column(tmp_path: Path) -> None:
    broken = tmp_path / "broken.roadmap.json"
    broken.write_text('{\n  "title": "标题",\n  "columns": [,]\n}', encoding="utf-8")
    with pytest.raises(SpecError, match=r"第 3 行"):
        load(broken)


def test_load_reports_missing_file(tmp_path: Path) -> None:
    with pytest.raises(SpecError, match="找不到"):
        load(tmp_path / "nope.json")


def test_render_to_file_writes_directory(tmp_path: Path) -> None:
    out = render_to_file(EXAMPLE, tmp_path / "fig" / "route.svg")
    assert out.exists()
    assert out.read_text(encoding="utf-8").startswith("<?xml")


def test_example_spec_stays_in_sync_with_dataclasses() -> None:
    """示例 spec 的键必须都是模型认识的：多写的键会被静默忽略，图就少一块内容。"""
    data = json.loads(EXAMPLE.read_text(encoding="utf-8"))
    assert set(data) <= {
        "title", "subtitle", "footnote", "width", "print_cm", "style",
        "panels", "columns", "rows", "footer",
    }
    roadmap = Roadmap.of(data)
    assert len(roadmap.rows) == 4
    assert [column.accent for column in roadmap.columns] == ["blue", "green", "orange"]


def test_svg_document_is_xml_declared() -> None:
    doc = svg_document(Roadmap.of(_minimal()))
    assert doc.startswith("<?xml version=")
    assert doc.rstrip().endswith("</svg>")
    assert not re.search(r"NaN|Infinity", doc), "坐标里出现 NaN 说明某处除零了"


def test_committed_example_svg_matches_its_spec() -> None:
    """仓库里的示例图必须是**当前 spec** 渲染出来的。

    一致性是靠这条锁的：改了 JSON 忘了重出图，图就会悄悄落后于文字（论文里最怕
    "图上是 1494，正文写 1512"）。失败时的修法只有一条命令：
    ``python main.py roadmap data/examples/sketch2world.roadmap.json``。
    """
    for spec_path in (EXAMPLE, PROTOCOL):
        committed = spec_path.with_name(spec_path.name.replace(".roadmap.json", ".svg"))
        assert committed.exists(), f"{committed.name} 没进仓库；跑一次 roadmap 命令生成它"
        assert committed.read_text(encoding="utf-8") == svg_document(load(spec_path)), (
            f"{committed.name} 落后于 spec 了"
        )


# ---------------------------------------------------------------- 5. 外观：18 套组合 / 3 种版式


def _wide_rects(svg: str) -> int:
    """从 x=0 起、几乎占满画布的矩形数量。带式版式每一行就是一条这种通栏色带。"""
    found = re.findall(r'<rect x="0\.0" y="[\d.]+" width="([\d.]+)"', svg)
    return sum(1 for w in found if float(w) > 1500)


def test_every_look_renders_a_wellformed_svg() -> None:
    """18 套组合每一套都得能出图。

    组合是**人工筛过**的清单（不是代码自由排列），所以"某套组合把字画到框外"这种事
    只会在没人跑过它的时候发生。顺带锁住"两套组合渲染结果一模一样"——那等于少一套。
    """
    roadmap = load(EXAMPLE)
    docs: dict[str, str] = {}
    for look in LOOKS:
        doc = svg_document(roadmap, look.build())
        ET.fromstring(doc)
        assert not re.search(r"NaN|Infinity", doc), f"{look.name} 的坐标里有 NaN"
        docs[look.name] = doc
    assert len(set(docs.values())) == len(LOOKS), "有两套组合的渲染结果完全相同，等于少一套"


def test_same_content_always_gets_the_same_style() -> None:
    """风格由内容指纹决定，不是随机：改完正文重出一张，外观不能跳变。"""
    first = style_for(load(EXAMPLE)).name
    second = style_for(load(EXAMPLE)).name
    assert first == second


def test_different_content_lands_on_different_looks() -> None:
    """不同内容要散到不同外观上，否则"每个人的图不雷同"只是句口号。"""
    names = {style_for(Roadmap.of(_minimal(title=f"题目{i}"))).name for i in range(10)}
    assert len(names) >= 4, f"10 份不同内容只落到 {len(names)} 种外观，指纹太集中"


def test_explicit_style_in_the_spec_wins_over_the_fingerprint() -> None:
    roadmap = Roadmap.of(_minimal(style="ocean-band-block-bar"))
    assert style_for(roadmap).name == "ocean-band-block-bar"


def test_theme_name_picks_that_theme_s_first_look() -> None:
    assert style_for(load(EXAMPLE), "morandi").name == "morandi-band-block-numeral"


def test_style_dict_filters_within_a_theme() -> None:
    picked = style_for(load(EXAMPLE), {"theme": "paper", "rail": "bar"})
    assert picked.name.startswith("paper-")
    assert picked.rail == "bar"


def test_unknown_style_names_the_alternatives() -> None:
    """写错风格名要能当场看出有哪些可选——不然用户只能一个个猜。"""
    with pytest.raises(ValueError) as err:
        resolve("warm-pastel", "0" * 64)
    message = str(err.value)
    assert "可选主题" in message
    assert LOOKS[0].name in message


def test_style_typo_is_a_spec_error_with_position() -> None:
    with pytest.raises(SpecError) as err:
        Roadmap.of(_minimal(style="ocean-band")).validate()
    assert "style" in str(err.value)


def test_style_round_trips_through_json(tmp_path) -> None:
    target = tmp_path / "x.roadmap.json"
    save(Roadmap.of(_minimal(style="forest-band-block-chip")), target)
    assert load(target).style == "forest-band-block-chip"


def test_three_layouts_are_structurally_different() -> None:
    """模板要换样子：三种版式不能只是配色不同。

    带式版式每一行是一条**通栏色带**（从 x=0 起占满画布），矩阵式和泳道式没有；
    这一条既是"确实换了模板"的证据，也顺手锁住"带式别退化成矩阵"。
    """
    roadmap = load(EXAMPLE)
    docs = {
        name: svg_document(roadmap, style_for(roadmap, name))
        for name in ("paper-matrix-pill-chip", "paper-swimlane-block-bar", "paper-band-bar-numeral")
    }
    band = docs["paper-band-bar-numeral"]
    assert _wide_rects(band) == len(roadmap.rows)
    assert _wide_rects(docs["paper-matrix-pill-chip"]) == 0
    assert _wide_rects(docs["paper-swimlane-block-bar"]) == 0
    assert len(set(docs.values())) == 3


def test_band_layout_draws_every_line_of_a_wrapped_row_title() -> None:
    """带式版式里行标题太长会折行——折出来的每一行都必须画出来。

    早先这里只画 ``lines[0]``：行标题一长，后面几行就静默消失。图上少半句标题不会
    报错，只有人盯着看才会发现。
    """
    title = "感知解析与语义对齐" * 4
    data = _minimal(
        style="paper-band-bar-numeral",
        rows=[{"title": title, "subtitle": "Perception", "cells": ["一个内容块"]}],
    )
    doc = svg_document(Roadmap.of(data))
    root = ET.fromstring(doc)
    texts = [node.text or "" for node in root.iter(f"{SVG_NS}text")]
    joined = "".join(texts)
    assert title in joined, "行标题被折行后丢了内容：" + joined[:200]


@pytest.mark.parametrize("theme", sorted(THEMES))
def test_every_theme_is_readable_when_printed(theme: str) -> None:
    """颜色是算出来的，不是挑出来的：深色字压在浅底上必须过 WCAG AA。

    深色（``deep``）= 主色压暗 30%，专门用来当"浅色块上的字"；主色本身印在白纸上
    只有 3.2:1，达不到 AA 的 4.5，所以不能直接拿来写字。
    """
    style = next(look for look in LOOKS if look.theme == theme).build()
    body = style.ink["body"]
    for tone in (*style.slots, style.neutral):
        assert contrast(tone.deep, tone.tint) >= 4.5, f"{theme} 的 {tone.main} 在 tint 上读不清"
        assert contrast(tone.deep, "#FFFFFF") >= 4.5, f"{theme} 的 {tone.main} 在白底上读不清"
        assert contrast(tone.tint, body) >= 7.0, f"{theme} 的 {tone.main} 浅底配正文不够"


@pytest.mark.parametrize("theme", sorted(THEMES))
def test_theme_slots_stay_apart_in_hue(theme: str) -> None:
    """四个槽位得靠色相分开。

    亮度分不开它们（同主题四色的亮度差只有 0.01~0.03），所以缩到 8cm 印出来以后，
    "这条线是哪一列"只能靠色相认。相差不到 25° 的两色在印刷里就是同一个颜色。
    """
    style = next(look for look in LOOKS if look.theme == theme).build()
    hues = sorted(hue(tone.main) for tone in style.slots)
    gaps = [b - a for a, b in zip(hues, hues[1:], strict=False)] + [hues[0] + 360 - hues[-1]]
    assert min(gaps) >= 25, f"{theme} 有两列色相只差 {min(gaps):.0f}°，印小了分不开"


# ---------------------------------------------------------------- 6. 零件：装置链 / 说明框 / 分叉 / 贴图


PROTOCOL = Path(__file__).resolve().parent.parent / "data" / "examples" / "protocol.roadmap.json"


def _top_rects(svg: str) -> list[dict[str, float]]:
    """顶层 rect（不含 <g transform> 里的局部坐标矩形）。"""
    root = ET.fromstring(svg)
    out = []
    for node in root.findall(f"{SVG_NS}rect"):
        out.append({k: float(v) for k, v in node.attrib.items() if k in ("x", "y", "width", "height")})
    return out


def _png_bytes(width: int = 40, height: int = 20) -> bytes:
    """造一个只有文件头的「PNG」：尺寸读得出来，内容是不是真图不影响这些用例。"""
    ihdr = width.to_bytes(4, "big") + height.to_bytes(4, "big") + bytes([8, 2, 0, 0, 0])
    return b"\x89PNG\r\n\x1a\n" + (13).to_bytes(4, "big") + b"IHDR" + ihdr + b"\x00" * 4


def test_every_glyph_draws_a_closed_group() -> None:
    """装置库每个图标都得画得出来，而且不能把 XML 写坏。

    40 多个图标是手写坐标，写错一个数字不会报错 —— 图里那一格会安静地少一块。
    """
    from diagram.glyphs import GLYPHS, draw_glyph
    from diagram.palette import Tone

    tone = Tone(main="#2E6DB4", line="#9CBBDD", tint="#E8F0FA")
    for name in GLYPHS:
        parts: list[str] = []
        assert draw_glyph(parts.append, 0, 0, name, 30, tone) is True
        body = "".join(parts)
        ET.fromstring(f'<svg xmlns="http://www.w3.org/2000/svg">{body}</svg>')
        assert body.count("<") > 2, f"{name} 什么也没画出来"


def test_unknown_glyph_falls_back_instead_of_crashing() -> None:
    """图标名写错一个字母，不该让整篇论文的插图生不出来。"""
    from diagram.glyphs import draw_glyph
    from diagram.palette import Tone

    tone = Tone(main="#000000", line="#CCCCCC", tint="#EEEEEE")
    parts: list[str] = []
    assert draw_glyph(parts.append, 0, 0, "tube_maybe", 30, tone) is False
    assert parts == []


def test_single_step_does_not_stretch_across_the_whole_cell() -> None:
    """一格一两步时链条居中收边，不把图标拉到格子两端。

    早先 step_w 永远吃满格宽：两个装置的图看起来像"隔着一条走廊各站一边"，
    一个装置的图则是空框中央漂一个点，很像拼凑出来的。
    """
    from diagram.spec import Cell, Step  # noqa: PLC0415
    from diagram.svg import _steps_layout  # noqa: PLC0415

    cell = Cell(steps=[Step(label="一步"), Step(label="两步")])
    bars, step_w, height = _steps_layout(cell, 1200.0, 1.0)
    assert len(bars) == 1 and height > 0
    assert step_w <= 96.0  # 不受格宽影响，除非放不下才让位


def test_step_chain_puts_every_label_on_the_canvas(tmp_path) -> None:
    """装置链的每一个标签都要出现在图里（换行可以，丢不行）。"""
    labels = [f"步骤{i}" for i in range(6)]
    data = _minimal(
        columns=[{"title": "流程", "accent": "blue"}],
        rows=[{
            "title": "第一步",
            "cells": [{"steps": [{"icon": "tube", "label": t} for t in labels]}],
        }],
    )
    doc = render(Roadmap.of(data))
    for label in labels:
        assert label in doc, f"{label} 没画出来"


def test_branch_shows_question_and_both_paths() -> None:
    data = _minimal(
        columns=[{"title": "流程", "accent": "blue"}],
        rows=[{
            "title": "判断",
            "cells": [{
                "steps": [{"icon": "centrifuge", "label": "离心"}],
                "branch": {"question": "可溶吗", "yes": "取上清", "no": "沉淀复性"},
            }],
        }],
    )
    doc = render(Roadmap.of(data))
    for text in ("可溶吗", "取上清", "沉淀复性", "是", "否"):
        assert text in doc, f"{text} 没画出来"


def test_note_takes_the_same_strip_on_every_row() -> None:
    """说明框占的那一条必须**逐行一致**，否则同一列在不同行里会错开。"""
    rows = [
        {
            "title": f"第{i}步",
            "cells": [{"paragraphs": ["内容"]}],
            "note": {"title": "参数", "items": ["a=b"]},
        }
        for i in range(3)
    ]
    roadmap = Roadmap.of(_minimal(columns=[{"title": "流程"}], rows=rows))
    from diagram import svg as S

    style = style_for(roadmap)
    s = roadmap.width / S._DESIGN_W
    rail, col_w, xs, _ws = S._body_geometry(roadmap, roadmap.width, s, style.layout)
    note_x, note_w = S._note_box(roadmap, roadmap.width, s, style.layout)
    assert note_w > 0
    assert note_x > xs[0] + col_w, "说明框压到正文列上了"
    assert note_x + note_w <= roadmap.width + 0.5


def test_note_hugs_its_content_in_a_tall_row(tmp_path) -> None:
    """行被一张胶图撑高时，说明框不能跟着拉成一个空框。"""
    asset = tmp_path / "g.png"
    asset.write_bytes(_png_bytes(40, 20))
    data = _minimal(
        columns=[{"title": "流程"}],
        rows=[{
            "title": "纯度",
            "cells": [{"image": {"path": "g.png", "width": 0.6}, "steps": [{"label": "电泳"}]}],
            "note": {"title": "判定", "items": ["单一条带"]},
        }],
    )
    roadmap = Roadmap.of(data)
    roadmap.base_dir = str(tmp_path)
    roadmap.validate()
    from diagram import svg as S

    style = style_for(roadmap)
    s = roadmap.width / S._DESIGN_W
    note_w = S._note_width(roadmap, roadmap.width, s)
    note_h = S._note_height(roadmap.rows[0].note, note_w, s)
    _rail, col_w, _xs, _ws = S._body_geometry(roadmap, roadmap.width, s, style.layout)
    row_h = S._row_heights(roadmap, roadmap.width, s, style)[0]
    assert S._cell_max_height(roadmap.rows[0], col_w, s, str(tmp_path)) > row_h * 0.5
    assert note_h < row_h, "说明框高度应当小于行高（它贴内容收边）"


def test_image_is_inlined_as_base64() -> None:
    """贴图必须内联进 SVG：外链的话发给导师 / 投稿系统就少一张图。"""
    data = _minimal(
        columns=[{"title": "流程"}],
        rows=[{"title": "结果", "cells": [{"image": {"path": str(EXAMPLE.parent / "assets" / "gel.png")}}]}],
    )
    doc = render(Roadmap.of(data))
    assert "data:image/png;base64," in doc
    assert "<image " in doc


def test_image_probe_reads_png_and_rejects_other_formats(tmp_path) -> None:
    from diagram.svg import _image_probe

    mime, w, h = _image_probe(_png_bytes(120, 60))
    assert (mime, w, h) == ("image/png", 120, 60)
    with pytest.raises(SpecError, match="只认 PNG / JPEG"):
        _image_probe(b"GIF89a" + b"\x00" * 20)


def test_missing_image_file_fails_at_load_not_at_render(tmp_path) -> None:
    """图位空着渲染出来是白框，转成 PDF 才发现 —— 所以在读 spec 那一步就报。"""
    spec = tmp_path / "x.roadmap.json"
    spec.write_text(
        json.dumps(_minimal(
            columns=[{"title": "流程"}],
            rows=[{"title": "结果", "cells": [{"image": {"path": "nope.png"}}]}],
        ), ensure_ascii=False),
        encoding="utf-8",
    )
    with pytest.raises(SpecError, match="找不到文件"):
        load(spec)


def test_too_many_steps_in_one_cell_is_a_spec_error() -> None:
    steps = [{"icon": "tube", "label": str(i)} for i in range(9)]
    with pytest.raises(SpecError, match="最多 8 个"):
        Roadmap.of(_minimal(rows=[{"title": "x", "cells": [{"steps": steps}]}]))


def test_note_needs_at_least_one_item() -> None:
    with pytest.raises(SpecError, match="非空数组"):
        Roadmap.of(_minimal(rows=[{"title": "x", "cells": ["y"], "note": {"title": "注", "items": []}}]))


def test_protocol_example_renders_without_overflow() -> None:
    """对标"实验方法流程图"的示例：9 步、装置链、说明框、分叉、贴图一起上。"""
    roadmap = load(PROTOCOL)
    assert len(roadmap.rows) == 9
    width, height = measure(roadmap)
    doc = render(roadmap)
    # 只看顶层矩形：装置图标的坐标是 <g transform> 里的局部坐标（-50~50），
    # 拿局部坐标去比画布边界会得到一堆假越界。
    for rect in _top_rects(doc):
        assert rect["x"] >= -0.5, rect
        assert rect["x"] + rect["width"] <= width + 0.5, rect
        assert rect["y"] + rect["height"] <= height + 0.5, rect
