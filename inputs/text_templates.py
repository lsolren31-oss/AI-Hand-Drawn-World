"""文字通道兜底模板库（B3，契约第 9 节「LLM 不可用 → 预生成 IR 缓存」）。

每个模板是一份**已通过结构校验的预生成 IR**，按关键词命中用户描述。
用途：无 LLM key / 现场断网时，文字通道仍可演示；也作为 B3 验收的 10 条样本。
模板不是通用解析器——未命中时仍走 LLM 或抛 TextAdapterError。
"""

from __future__ import annotations

from typing import Any

from ir import Domain


def _prov() -> dict[str, Any]:
    return {"source": "text", "confidence": 0.8, "needs_review": False}


def _node(nid: str, kind: str, label: str, x: float, y: float, params: dict | None = None) -> dict:
    node: dict[str, Any] = {"id": nid, "kind": kind, "label": label, "position": {"x": x, "y": y}}
    if params:
        node["params"] = params
    return node


def _graph(name: str, domain: str, nodes: list[dict], edges: list[dict], variables: dict) -> dict:
    return {
        "schema_version": "1.0",
        "domain": domain,
        "name": name,
        "nodes": nodes,
        "edges": edges,
        "variables": variables,
        "provenance": _prov(),
    }


def _odd_even() -> dict:
    return _graph(
        "判断奇偶数", "flowchart",
        [
            _node("start", "START", "开始", 0, 140),
            _node("in_n", "INPUT", "输入整数 n", 160, 140, {"var": "n"}),
            _node("cond", "CONDITION", "n % 2 == 0 ?", 360, 140, {"expr": "n % 2 == 0"}),
            _node("out_even", "OUTPUT", "输出 偶数", 580, 60, {"expr": "'偶数'"}),
            _node("out_odd", "OUTPUT", "输出 奇数", 580, 220, {"expr": "'奇数'"}),
            _node("end", "END", "结束", 780, 140),
        ],
        [
            {"from": "start", "to": "in_n"},
            {"from": "in_n", "to": "cond"},
            {"from": "cond", "to": "out_even", "label": "True", "type": "conditional"},
            {"from": "cond", "to": "out_odd", "label": "False", "type": "conditional"},
            {"from": "out_even", "to": "end"},
            {"from": "out_odd", "to": "end"},
        ],
        {"n": {"type": "int", "default": 0}},
    )


def _sum_to_n() -> dict:
    return _graph(
        "累加 1 到 n", "flowchart",
        [
            _node("start", "START", "开始", 0, 160),
            _node("in_n", "INPUT", "输入 n", 140, 160, {"var": "n"}),
            _node("init_total", "PROCESS", "total = 0", 300, 160, {"assign": "total = 0"}),
            _node("init_i", "PROCESS", "i = 1", 460, 160, {"assign": "i = 1"}),
            _node("loop", "WHILE", "i <= n ?", 620, 160, {"expr": "i <= n"}),
            _node("body", "PROCESS", "total = total + i", 800, 60, {"assign": "total = total + i"}),
            _node("inc", "PROCESS", "i = i + 1", 800, 260, {"assign": "i = i + 1"}),
            _node("out_total", "OUTPUT", "输出 total", 960, 160, {"expr": "total"}),
            _node("end", "END", "结束", 1120, 160),
        ],
        [
            {"from": "start", "to": "in_n"},
            {"from": "in_n", "to": "init_total"},
            {"from": "init_total", "to": "init_i"},
            {"from": "init_i", "to": "loop"},
            {"from": "loop", "to": "body", "label": "True", "type": "conditional"},
            {"from": "loop", "to": "out_total", "label": "False", "type": "conditional"},
            {"from": "body", "to": "inc"},
            {"from": "inc", "to": "loop"},
            {"from": "out_total", "to": "end"},
        ],
        {"n": {"type": "int", "default": 5}, "total": {"type": "int", "default": 0},
         "i": {"type": "int", "default": 0}},
    )


def _max_of_three() -> dict:
    return _graph(
        "求三个数的最大值", "flowchart",
        [
            _node("start", "START", "开始", 0, 160),
            _node("in_a", "INPUT", "输入 a", 140, 160, {"var": "a"}),
            _node("in_b", "INPUT", "输入 b", 280, 160, {"var": "b"}),
            _node("in_c", "INPUT", "输入 c", 420, 160, {"var": "c"}),
            _node("init_m", "PROCESS", "m = a", 560, 160, {"assign": "m = a"}),
            _node("cond_b", "CONDITION", "b > m ?", 700, 160, {"expr": "b > m"}),
            _node("set_b", "PROCESS", "m = b", 840, 60, {"assign": "m = b"}),
            _node("cond_c", "CONDITION", "c > m ?", 980, 160, {"expr": "c > m"}),
            _node("set_c", "PROCESS", "m = c", 1120, 60, {"assign": "m = c"}),
            _node("out_m", "OUTPUT", "输出最大值 m", 1260, 160, {"expr": "m"}),
            _node("end", "END", "结束", 1400, 160),
        ],
        [
            {"from": "start", "to": "in_a"},
            {"from": "in_a", "to": "in_b"},
            {"from": "in_b", "to": "in_c"},
            {"from": "in_c", "to": "init_m"},
            {"from": "init_m", "to": "cond_b"},
            {"from": "cond_b", "to": "set_b", "label": "True", "type": "conditional"},
            {"from": "cond_b", "to": "cond_c", "label": "False", "type": "conditional"},
            {"from": "set_b", "to": "cond_c"},
            {"from": "cond_c", "to": "set_c", "label": "True", "type": "conditional"},
            {"from": "cond_c", "to": "out_m", "label": "False", "type": "conditional"},
            {"from": "set_c", "to": "out_m"},
            {"from": "out_m", "to": "end"},
        ],
        {"a": {"type": "int", "default": 0}, "b": {"type": "int", "default": 0},
         "c": {"type": "int", "default": 0}, "m": {"type": "int", "default": 0}},
    )


def _reverse_string() -> dict:
    return _graph(
        "字符串反转", "flowchart",
        [
            _node("start", "START", "开始", 0, 100),
            _node("in_s", "INPUT", "输入字符串 s", 160, 100, {"var": "s"}),
            _node("rev", "PROCESS", "result = s[::-1]", 340, 100, {"assign": "result = s[::-1]"}),
            _node("out_r", "OUTPUT", "输出反转结果", 520, 100, {"expr": "result"}),
            _node("end", "END", "结束", 700, 100),
        ],
        [
            {"from": "start", "to": "in_s"},
            {"from": "in_s", "to": "rev"},
            {"from": "rev", "to": "out_r"},
            {"from": "out_r", "to": "end"},
        ],
        {"s": {"type": "str", "default": ""}, "result": {"type": "str", "default": ""}},
    )


def _grade() -> dict:
    return _graph(
        "成绩分级", "flowchart",
        [
            _node("start", "START", "开始", 0, 200),
            _node("in_score", "INPUT", "输入成绩 score", 140, 200, {"var": "score"}),
            _node("c90", "CONDITION", "score >= 90 ?", 300, 200, {"expr": "score >= 90"}),
            _node("c80", "CONDITION", "score >= 80 ?", 460, 280, {"expr": "score >= 80"}),
            _node("c60", "CONDITION", "score >= 60 ?", 620, 360, {"expr": "score >= 60"}),
            _node("out_a", "OUTPUT", "输出 优秀", 460, 120, {"expr": "'优秀'"}),
            _node("out_b", "OUTPUT", "输出 良好", 620, 200, {"expr": "'良好'"}),
            _node("out_c", "OUTPUT", "输出 及格", 780, 280, {"expr": "'及格'"}),
            _node("out_d", "OUTPUT", "输出 不及格", 780, 440, {"expr": "'不及格'"}),
            _node("end", "END", "结束", 960, 200),
        ],
        [
            {"from": "start", "to": "in_score"},
            {"from": "in_score", "to": "c90"},
            {"from": "c90", "to": "out_a", "label": "True", "type": "conditional"},
            {"from": "c90", "to": "c80", "label": "False", "type": "conditional"},
            {"from": "c80", "to": "out_b", "label": "True", "type": "conditional"},
            {"from": "c80", "to": "c60", "label": "False", "type": "conditional"},
            {"from": "c60", "to": "out_c", "label": "True", "type": "conditional"},
            {"from": "c60", "to": "out_d", "label": "False", "type": "conditional"},
            {"from": "out_a", "to": "end"},
            {"from": "out_b", "to": "end"},
            {"from": "out_c", "to": "end"},
            {"from": "out_d", "to": "end"},
        ],
        {"score": {"type": "int", "default": 0}},
    )


def _leap_year() -> dict:
    return _graph(
        "闰年判断", "flowchart",
        [
            _node("start", "START", "开始", 0, 140),
            _node("in_year", "INPUT", "输入年份 year", 160, 140, {"var": "year"}),
            _node("cond", "CONDITION", "是闰年 ?", 380, 140,
                  {"expr": "(year % 4 == 0 and year % 100 != 0) or year % 400 == 0"}),
            _node("out_leap", "OUTPUT", "输出 闰年", 620, 60, {"expr": "'闰年'"}),
            _node("out_common", "OUTPUT", "输出 平年", 620, 220, {"expr": "'平年'"}),
            _node("end", "END", "结束", 820, 140),
        ],
        [
            {"from": "start", "to": "in_year"},
            {"from": "in_year", "to": "cond"},
            {"from": "cond", "to": "out_leap", "label": "True", "type": "conditional"},
            {"from": "cond", "to": "out_common", "label": "False", "type": "conditional"},
            {"from": "out_leap", "to": "end"},
            {"from": "out_common", "to": "end"},
        ],
        {"year": {"type": "int", "default": 2000}},
    )


def _prime() -> dict:
    return _graph(
        "素数判断", "flowchart",
        [
            _node("start", "START", "开始", 0, 160),
            _node("in_n", "INPUT", "输入整数 n", 140, 160, {"var": "n"}),
            _node("lt2", "CONDITION", "n < 2 ?", 300, 160, {"expr": "n < 2"}),
            _node("out_no_small", "OUTPUT", "输出 不是素数", 460, 40, {"expr": "'不是素数'"}),
            _node("loop", "FOR", "i 从 2 到 sqrt(n)", 460, 240,
                  {"var": "i", "iter": "range(2, int(n**0.5)+1)"}),
            _node("div", "CONDITION", "n % i == 0 ?", 660, 160, {"expr": "n % i == 0"}),
            _node("out_no", "OUTPUT", "输出 不是素数", 860, 80, {"expr": "'不是素数'"}),
            _node("out_yes", "OUTPUT", "输出 是素数", 660, 340, {"expr": "'是素数'"}),
            _node("end", "END", "结束", 1060, 160),
        ],
        [
            {"from": "start", "to": "in_n"},
            {"from": "in_n", "to": "lt2"},
            {"from": "lt2", "to": "out_no_small", "label": "True", "type": "conditional"},
            {"from": "lt2", "to": "loop", "label": "False", "type": "conditional"},
            {"from": "out_no_small", "to": "end"},
            {"from": "loop", "to": "div", "label": "True", "type": "conditional"},
            {"from": "loop", "to": "out_yes", "label": "False", "type": "conditional"},
            {"from": "div", "to": "out_no", "label": "True", "type": "conditional"},
            {"from": "div", "to": "loop", "label": "False", "type": "conditional"},
            {"from": "out_no", "to": "end"},
            {"from": "out_yes", "to": "end"},
        ],
        {"n": {"type": "int", "default": 7}, "i": {"type": "int", "default": 0}},
    )


def _narcissistic() -> dict:
    return _graph(
        "水仙花数", "flowchart",
        [
            _node("start", "START", "开始", 0, 160),
            _node("loop", "FOR", "num 从 100 到 999", 160, 160,
                  {"var": "num", "iter": "range(100, 1000)"}),
            _node("d1", "PROCESS", "a = num // 100", 360, 60, {"assign": "a = num // 100"}),
            _node("d2", "PROCESS", "b = num // 10 % 10", 520, 60, {"assign": "b = num // 10 % 10"}),
            _node("d3", "PROCESS", "c = num % 10", 680, 60, {"assign": "c = num % 10"}),
            _node("cond", "CONDITION", "a**3 + b**3 + c**3 == num ?", 840, 60,
                  {"expr": "a**3 + b**3 + c**3 == num"}),
            _node("out_num", "OUTPUT", "输出 num", 1020, 0, {"expr": "num"}),
            _node("end", "END", "结束", 360, 260),
        ],
        [
            {"from": "start", "to": "loop"},
            {"from": "loop", "to": "d1", "label": "True", "type": "conditional"},
            {"from": "loop", "to": "end", "label": "False", "type": "conditional"},
            {"from": "d1", "to": "d2"},
            {"from": "d2", "to": "d3"},
            {"from": "d3", "to": "cond"},
            {"from": "cond", "to": "out_num", "label": "True", "type": "conditional"},
            {"from": "cond", "to": "loop", "label": "False", "type": "conditional"},
            {"from": "out_num", "to": "loop"},
        ],
        {"num": {"type": "int", "default": 0}, "a": {"type": "int", "default": 0},
         "b": {"type": "int", "default": 0}, "c": {"type": "int", "default": 0}},
    )


def _bubble_pass() -> dict:
    # A4 表达式白名单只允许单变量赋值（无元组解包/下标赋值），
    # 故用「单趟冒泡最大值」演示冒泡思路：最大值一路冒泡到 m。
    return _graph(
        "冒泡思路（单趟冒泡最大值）", "flowchart",
        [
            _node("start", "START", "开始", 0, 160),
            _node("in_nums", "INPUT", "输入列表 nums", 160, 160, {"var": "nums"}),
            _node("init_m", "PROCESS", "m = nums[0]（空列表取 0）", 320, 160,
                  {"assign": "m = nums[0] if len(nums) > 0 else 0"}),
            _node("loop", "FOR", "i 遍历 nums", 480, 160,
                  {"var": "i", "iter": "range(0, len(nums))"}),
            _node("cmp", "CONDITION", "nums[i] > m ?", 660, 80,
                  {"expr": "nums[i] > m"}),
            _node("set_m", "PROCESS", "m = nums[i]", 840, 0, {"assign": "m = nums[i]"}),
            _node("out_m", "OUTPUT", "输出最大值 m", 660, 260, {"expr": "m"}),
            _node("end", "END", "结束", 840, 260),
        ],
        [
            {"from": "start", "to": "in_nums"},
            {"from": "in_nums", "to": "init_m"},
            {"from": "init_m", "to": "loop"},
            {"from": "loop", "to": "cmp", "label": "True", "type": "conditional"},
            {"from": "loop", "to": "out_m", "label": "False", "type": "conditional"},
            {"from": "cmp", "to": "set_m", "label": "True", "type": "conditional"},
            {"from": "cmp", "to": "loop", "label": "False", "type": "conditional"},
            {"from": "set_m", "to": "loop"},
            {"from": "out_m", "to": "end"},
        ],
        {"nums": {"type": "list", "default": [5, 2, 9, 1]}, "i": {"type": "int", "default": 0},
         "m": {"type": "int", "default": 0}},
    )


def _http_workflow() -> dict:
    graph = _graph(
        "HTTP 分发工作流", "workflow",
        [
            _node("start", "START", "开始", 0, 160),
            _node("guard", "TRY", "尝试请求（失败转人工）", 120, 160),
            _node("fetch", "TOOL_CALL", "请求数据接口", 260, 160,
                  {"tool": "http", "url": "https://example.com/api/data"}),
            _node("cond", "CONDITION", "status == 200 ?", 420, 160, {"expr": "status == 200"}),
            _node("par", "PARALLEL", "并行分发", 660, 80),
            _node("task_a", "TOOL_CALL", "调用接口 A", 820, 0,
                  {"tool": "http", "url": "https://example.com/api/a"}),
            _node("task_b", "TOOL_CALL", "调用接口 B", 820, 160,
                  {"tool": "http", "url": "https://example.com/api/b"}),
            _node("join", "JOIN", "汇合", 980, 80),
            _node("human", "HUMAN", "人工处理", 660, 300, {"prompt": "请求失败，请人工处理"}),
            _node("end", "END", "结束", 1140, 160),
        ],
        [
            {"from": "start", "to": "guard"},
            {"from": "guard", "to": "fetch"},
            {"from": "guard", "to": "human", "type": "error"},
            {"from": "fetch", "to": "cond"},
            {"from": "cond", "to": "par", "label": "True", "type": "conditional"},
            {"from": "cond", "to": "human", "label": "False", "type": "conditional"},
            {"from": "par", "to": "task_a", "type": "parallel"},
            {"from": "par", "to": "task_b", "type": "parallel"},
            {"from": "task_a", "to": "join", "type": "join", "join_key": "g1"},
            {"from": "task_b", "to": "join", "type": "join", "join_key": "g1"},
            {"from": "join", "to": "end"},
            {"from": "human", "to": "end"},
        ],
        {"status": {"type": "int", "default": 0}},
    )
    for node in graph["nodes"]:
        if node["kind"] == "TOOL_CALL":
            node["retry"] = {"times": 2, "backoff": "exponential"}
            node["timeout"] = 30
    # 关键接线：把 HTTP 返回里的 status 落到同名变量，否则 cond 永远读到默认值 0。
    next(n for n in graph["nodes"] if n["id"] == "fetch")["outputs"] = {"status": "status"}
    return graph


#: 每条模板：keywords 为「AND of ORs」——每个子列表内任一命中即可，子列表之间须全部命中。
TEMPLATES: list[dict[str, Any]] = [
    {"keywords": [["奇偶", "偶数", "奇数"]], "domain": Domain.FLOWCHART, "build": _odd_even},
    {"keywords": [["累加", "求和", "相加", "加到"], ["n", "总和", "total", "和"]],
     "domain": Domain.FLOWCHART, "build": _sum_to_n},
    {"keywords": [["冒泡"]], "domain": Domain.FLOWCHART, "build": _bubble_pass},
    {"keywords": [["最大值", "最大", "最大的"]], "domain": Domain.FLOWCHART, "build": _max_of_three},
    {"keywords": [["反转", "逆序", "倒序"]], "domain": Domain.FLOWCHART, "build": _reverse_string},
    {"keywords": [["成绩", "分数"], ["分级", "等级", "优秀", "及格"]],
     "domain": Domain.FLOWCHART, "build": _grade},
    {"keywords": [["闰年"]], "domain": Domain.FLOWCHART, "build": _leap_year},
    {"keywords": [["素数", "质数"]], "domain": Domain.FLOWCHART, "build": _prime},
    {"keywords": [["水仙花"]], "domain": Domain.FLOWCHART, "build": _narcissistic},
    {"keywords": [["http", "接口", "请求"], ["并行", "汇合", "工作流"]],
     "domain": Domain.WORKFLOW, "build": _http_workflow},
]


def match_template(text: str, domain: Domain) -> dict[str, Any] | None:
    """按关键词匹配兜底模板；未命中返回 None。domain 不符的模板跳过。"""
    normalized = "".join(text.lower().split())
    for tpl in TEMPLATES:
        if tpl["domain"] != domain:
            continue
        if all(any(kw in normalized for kw in group) for group in tpl["keywords"]):
            return tpl["build"]()
    return None


__all__ = ["TEMPLATES", "match_template"]