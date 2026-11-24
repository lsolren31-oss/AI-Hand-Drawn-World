"""成员 B 单测：LLM 封装 / 文字→IR / 代码生成 / 测试生成 / 手绘链路。

运行：pytest tests/test_parser.py -q
CV 相关用例在未安装 opencv 时自动跳过；OCR 真模型用例默认跳过
（设置环境变量 RUN_OCR_TESTS=1 启用，避免 CI 下载模型）。
"""

from __future__ import annotations

import contextlib
import io
import math
import os
from pathlib import Path

import pytest

from engines.code_generator import generate
from engines.test_generator import CodeExecutor, generate_cases, run_and_verify
from inputs.text_adapter import TextAdapterError, to_graph
from ir import Domain, diagnose_payload, load_graph
from llm.client import LLMClient, LLMError, LLMNotConfiguredError, extract_json
from llm.schema import build_messages, load_few_shots, load_schema

FIXTURES = Path(__file__).parent / "fixtures" / "ir"
PROJECT_ROOT = Path(__file__).resolve().parents[1]

SAMPLES = [
    ("输入整数n，判断奇偶，偶数输出偶数否则输出奇数", Domain.FLOWCHART),
    ("输入n，累加1到n求和并输出total", Domain.FLOWCHART),
    ("输入三个数a、b、c，求最大值并输出", Domain.FLOWCHART),
    ("输入字符串s，反转后输出", Domain.FLOWCHART),
    ("输入成绩score，按分数分级：90以上优秀，80以上良好，60以上及格，否则不及格", Domain.FLOWCHART),
    ("输入年份year，判断是否闰年", Domain.FLOWCHART),
    ("输入n，判断是否素数", Domain.FLOWCHART),
    ("找出所有水仙花数并输出", Domain.FLOWCHART),
    ("用冒泡思路对列表nums单趟冒泡出最大值并输出", Domain.FLOWCHART),
    ("工作流：先HTTP请求接口，状态200则并行调用两个接口后汇合，否则人工处理", Domain.WORKFLOW),
]


def _solve(graph, **inputs):
    namespace: dict = {}
    exec(compile(generate(graph), "<test-gen>", "exec"), namespace)
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        value = namespace["solve"](**inputs)
    return value, buf.getvalue()


# ==================== B1 LLM 客户端 ====================

def test_client_import_and_no_key_error():
    client = LLMClient()
    if not client.settings.llm_ready:
        with pytest.raises(LLMNotConfiguredError):
            client.chat([{"role": "user", "content": "你好"}])


def test_extract_json_variants():
    assert extract_json('{"a": 1}') == {"a": 1}
    assert extract_json('```json\n{"a": 1}\n```') == {"a": 1}
    assert extract_json('前言 {"a": 1} 后语') == {"a": 1}
    with pytest.raises(LLMError):
        extract_json("完全不是 JSON")


class _FakeResponse:
    def __init__(self, content: str, status: int = 200):
        self.status_code = status
        self.text = content
        self._content = content

    def json(self):
        return {
            "choices": [{"message": {"content": self._content}}],
            "usage": {"total_tokens": 42},
        }


def _fake_settings(**kw):
    import dataclasses

    from config import get_settings

    return dataclasses.replace(get_settings(), llm_api_key="test-key", **kw)


def test_client_chat_success(monkeypatch):
    import llm.client as lc

    calls = []

    def fake_post(url, json=None, headers=None, timeout=None):
        calls.append((url, timeout))
        return _FakeResponse("你好，流程图是一种图。")

    monkeypatch.setattr(lc.requests, "post", fake_post)
    client = LLMClient(settings=_fake_settings(llm_timeout=7))
    text = client.chat([{"role": "user", "content": "hi"}])
    assert "流程图" in text
    assert calls[0][1] == 7  # 统一超时来自配置


def test_client_chat_retries_then_succeeds(monkeypatch):
    import llm.client as lc

    attempts = []

    def fake_post(url, json=None, headers=None, timeout=None):
        attempts.append(1)
        if len(attempts) == 1:
            raise lc.requests.Timeout("模拟超时")
        return _FakeResponse("ok")

    monkeypatch.setattr(lc.requests, "post", fake_post)
    client = LLMClient(settings=_fake_settings(llm_max_retries=1))
    assert client.chat([{"role": "user", "content": "hi"}]) == "ok"
    assert len(attempts) == 2  # 失败按 llm_max_retries 重试


def test_client_chat_exhausts_retries(monkeypatch):
    import llm.client as lc

    def fake_post(url, json=None, headers=None, timeout=None):
        return _FakeResponse("server error", status=500)

    monkeypatch.setattr(lc.requests, "post", fake_post)
    client = LLMClient(settings=_fake_settings(llm_max_retries=2))
    with pytest.raises(LLMError):
        client.chat([{"role": "user", "content": "hi"}])


def test_client_chat_json_repairs_bad_output(monkeypatch):
    client = LLMClient(settings=_fake_settings())
    outputs = iter(["这不是 JSON", '{"a": 1}'])
    monkeypatch.setattr(client, "chat", lambda msgs, json_mode=False, timeout=None: next(outputs))
    assert client.chat_json([{"role": "user", "content": "hi"}]) == {"a": 1}


def test_text_adapter_llm_path_with_repair(monkeypatch, tmp_path):
    import dataclasses

    import inputs.text_adapter as ta
    from config import get_settings

    monkeypatch.setattr(
        ta, "get_settings",
        lambda: dataclasses.replace(get_settings(), llm_api_key="test-key", base_dir=tmp_path),
    )
    good = load_few_shots()[1]["graph"]  # 奇偶判断
    bad = {**good, "edges": good["edges"][:2]}  # 制造 S009 分支出口错误
    payloads = iter([bad, good])
    calls = []

    class FakeClient:
        def chat_json(self, messages, schema=None):
            calls.append(messages)
            return next(payloads)

    monkeypatch.setattr(ta, "LLMClient", FakeClient)
    graph = to_graph("判断奇偶", Domain.FLOWCHART)
    assert len(calls) == 2  # 诊断有错 → 回喂重试 1 次
    assert any("[S009]" in m["content"] for m in calls[1])
    assert graph.provenance.source == "text"
    assert diagnose_payload(graph.to_dict()) == []


def test_text_adapter_llm_failure_raises(monkeypatch, tmp_path):
    import dataclasses

    import inputs.text_adapter as ta
    from config import get_settings

    monkeypatch.setattr(
        ta, "get_settings",
        lambda: dataclasses.replace(get_settings(), llm_api_key="test-key", base_dir=tmp_path),
    )
    bad = {"schema_version": "1.0", "domain": "flowchart", "nodes": [], "edges": [],
           "provenance": {"source": "text"}}

    class FakeClient:
        def chat_json(self, messages, schema=None):
            return bad

    monkeypatch.setattr(ta, "LLMClient", FakeClient)
    with pytest.raises(TextAdapterError) as exc_info:
        to_graph("一段没有任何模板命中的描述 qqq", Domain.FLOWCHART)
    assert exc_info.value.errors  # message 携带最后一次错误列表


# ==================== B2 schema + prompts ====================

def test_schema_loaded_from_ir():
    schema = load_schema()
    assert schema["title"] == "Sketch2World FlowGraph"
    assert "nodes" in schema["properties"]


def test_few_shots_valid_and_covered():
    shots = load_few_shots()
    assert len(shots) >= 5
    for shot in shots:
        assert diagnose_payload(shot["graph"]) == [], shot["description"]
    domains = {shot["domain"] for shot in shots}
    assert domains == {"flowchart", "workflow"}
    assert any(shot["domain"] == "workflow" for shot in shots)


def test_build_messages_with_repair():
    messages = build_messages("测试描述", Domain.FLOWCHART)
    assert messages[0]["role"] == "system"
    assert messages[-1]["role"] == "user"
    repaired = build_messages(
        "测试描述", Domain.FLOWCHART, errors=["[S009] 分支出口错误"], previous={"nodes": []}
    )
    assert any("[S009]" in m["content"] for m in repaired)


# ==================== B3/B4 文字 → IR ====================

@pytest.mark.parametrize(("text", "domain"), SAMPLES)
def test_text_adapter_10_samples(text, domain):
    graph = to_graph(text, domain)
    assert graph.domain == domain
    assert graph.provenance.source == "text"
    assert graph.provenance.needs_review is False
    assert diagnose_payload(graph.to_dict()) == []
    assert graph.to_dict()["edges"][0].get("from")


def test_text_adapter_empty_and_unknown():
    with pytest.raises(TextAdapterError):
        to_graph("   ", Domain.FLOWCHART)
    client = LLMClient()
    if not client.settings.llm_ready:
        with pytest.raises(TextAdapterError):
            to_graph("一段完全无法匹配模板的随机描述 xyzzy", Domain.FLOWCHART)


def test_text_adapter_cache_roundtrip(tmp_path, monkeypatch):
    import dataclasses

    import inputs.text_adapter as ta
    from config import get_settings

    fake = dataclasses.replace(get_settings(), base_dir=tmp_path)
    monkeypatch.setattr(ta, "get_settings", lambda: fake)
    graph = to_graph("输入n，累加1到n求和并输出total", Domain.FLOWCHART)
    cache_files = list((tmp_path / "data" / "llm_cache").glob("*.flow.json"))
    assert cache_files, "应写入预生成 IR 缓存"
    assert load_graph(cache_files[0]).name == graph.name


# ==================== B5/B6 代码生成 ====================

def test_codegen_odd_even_fixture():
    graph = load_graph(FIXTURES / "odd_even.flow.json")
    for n, want in [(0, "偶数"), (3, "奇数"), (-4, "偶数")]:
        value, out = _solve(graph, n=n)
        assert value == want and out.strip() == want


def test_codegen_sum_fixture():
    graph = load_graph(FIXTURES / "sum_to_n.flow.json")
    for n, want in [(0, 0), (1, 1), (5, 15), (100, 5050)]:
        value, out = _solve(graph, n=n)
        assert value == want and out.strip() == str(want)


def test_codegen_runs_as_standalone_file(tmp_path):
    import subprocess
    import sys

    graph = load_graph(FIXTURES / "sum_to_n.flow.json")
    target = tmp_path / "gen_sum.py"
    target.write_text(generate(graph), encoding="utf-8")
    result = subprocess.run(
        [sys.executable, str(target)], capture_output=True, text=True, timeout=60
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "15"


def test_codegen_has_annotations_and_docstring():
    graph = load_graph(FIXTURES / "sum_to_n.flow.json")
    code = generate(graph)
    assert "def solve(n: int = 5) -> object:" in code
    assert '"""' in code
    assert "eval(" not in code


@pytest.mark.parametrize(
    ("text", "inputs", "want"),
    [
        ("输入三个数a、b、c，求最大值并输出", {"a": 3, "b": 9, "c": 5}, 9),
        ("输入字符串s，反转后输出", {"s": "abcd"}, "dcba"),
        ("输入成绩score，按分数分级：90以上优秀，80以上良好，60以上及格，否则不及格", {"score": 59}, "不及格"),
        ("输入年份year，判断是否闰年", {"year": 1900}, "平年"),
        ("输入年份year，判断是否闰年", {"year": 2000}, "闰年"),
        ("输入n，判断是否素数", {"n": 97}, "是素数"),
        ("输入n，判断是否素数", {"n": 9}, "不是素数"),
        ("输入n，判断是否素数", {"n": 1}, "不是素数"),
        ("用冒泡思路对列表nums单趟冒泡出最大值并输出", {"nums": [5, 2, 9, 1]}, 9),
    ],
)
def test_codegen_template_algorithms(text, inputs, want):
    graph = to_graph(text, Domain.FLOWCHART)
    value, _ = _solve(graph, **inputs)
    assert value == want


def test_codegen_narcissistic():
    graph = to_graph("找出所有水仙花数并输出", Domain.FLOWCHART)
    _, out = _solve(graph)
    assert out.split() == ["153", "370", "371", "407"]


def test_codegen_workflow_orchestration():
    graph = to_graph(SAMPLES[-1][0], Domain.WORKFLOW)
    code = generate(graph)
    namespace: dict = {"__file__": __file__}
    exec(compile(code, "<workflow-gen>", "exec"), namespace)
    rebuilt = namespace["build_graph"]()
    assert rebuilt.domain == Domain.WORKFLOW
    kinds = {n.kind.value for n in rebuilt.nodes}
    assert {"PARALLEL", "JOIN", "TOOL_CALL"} <= kinds
    assert "from engines.dispatch import run_graph" in code  # 真实公共执行入口
    assert "execution_engine" not in code  # 曾引用不存在的 Executor，回归断言


def test_codegen_workflow_run_dispatches_to_engine(monkeypatch):
    """回归：生成的 run() 必须真能把图交给受控执行器，而不是只出现在字符串里。"""
    from engines import dispatch
    from engines.types import ExecutionResult

    graph = to_graph(SAMPLES[-1][0], Domain.WORKFLOW)
    seen: dict = {}

    def fake_run_graph(g, inputs=None, **kwargs):
        """替身执行器：只记录入参，避免单测里发真实 HTTP。"""
        seen["graph"], seen["inputs"] = g, inputs
        return ExecutionResult(success=True, outputs={"ok": 1})

    monkeypatch.setattr(dispatch, "run_graph", fake_run_graph)
    namespace: dict = {"__file__": __file__}
    exec(compile(generate(graph), "<workflow-gen>", "exec"), namespace)

    result = namespace["run"]({"seed": 1})
    assert result.success and result.outputs == {"ok": 1}
    assert seen["inputs"] == {"seed": 1}
    assert seen["graph"].domain == Domain.WORKFLOW


def _subprocess_env() -> dict:
    """子进程环境：去掉 coverage 注入变量，避免临时生成物被计入覆盖率分母。"""
    return {k: v for k, v in os.environ.items() if not k.startswith(("COV_CORE", "COVERAGE"))}


def test_generated_workflow_locates_project_root(tmp_path):
    """回归：生成物落到仓库子目录（output/ 等）后仍能 import 项目包。"""
    import subprocess
    import sys

    graph = to_graph(SAMPLES[-1][0], Domain.WORKFLOW)
    target = PROJECT_ROOT / "logs" / "gen_workflow_bootstrap.py"
    target.parent.mkdir(exist_ok=True)
    target.write_text(generate(graph), encoding="utf-8")
    probe = (
        "import runpy;"
        f"m = runpy.run_path(r'{target}', run_name='__generated__');"
        "print(m['build_graph']().domain.value)"
    )
    try:
        # cwd 在仓库之外：脚本只能靠自身引导 sys.path 找到 ir 包
        proc = subprocess.run(
            [sys.executable, "-c", probe],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=60,
            cwd=str(tmp_path),
            env=_subprocess_env(),
        )
    finally:
        target.unlink(missing_ok=True)
    assert proc.returncode == 0, proc.stderr
    assert proc.stdout.strip() == "workflow"


def test_generated_workflow_outside_repo_reports_clear_error():
    """仓外运行时应给出可读错误，而不是裸 ModuleNotFoundError。

    这里**不用** ``tmp_path``：这条测试的前提是"脚本落在仓库之外"，而 ``tmp_path``
    的位置取决于 ``--basetemp``——一旦把它指到仓库里（为了绕开临时目录清理的沙箱限制），
    脚本向上就能找到 ``ir/``，于是"能跑通"，测试反而红。用真正的系统临时目录才测的是
    "仓外"，不是"碰巧在仓外"。
    """
    import subprocess
    import sys
    import tempfile

    graph = to_graph(SAMPLES[-1][0], Domain.WORKFLOW)
    with tempfile.TemporaryDirectory() as outside:
        target = Path(outside) / "gen_workflow_outside.py"
        target.write_text(generate(graph), encoding="utf-8")
        proc = subprocess.run(
            [sys.executable, str(target)],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=60,
            cwd=outside,
            env=_subprocess_env(),
        )
    assert proc.returncode != 0
    assert "找不到 Sketch2World 的 ir 包" in proc.stderr
    assert "ModuleNotFoundError" not in proc.stderr


def test_workflow_retry_policy_embodied():
    graph = to_graph(SAMPLES[-1][0], Domain.WORKFLOW)
    tools = [n for n in graph.nodes if n.kind.value == "TOOL_CALL"]
    assert tools and all(n.retry is not None and n.retry.times > 0 for n in tools)
    assert all(n.timeout for n in tools)
    code = generate(graph)
    assert "'retry'" in code and "exponential" in code  # 重试策略进入编排脚本


def test_workflow_template_wires_status_and_compensation(monkeypatch):
    """回归：模板必须把 HTTP status 绑到变量，并用 TRY 把失败导到人工分支。

    修复前的问题：``cond`` 判断 ``status == 200``，但没有任何节点写过 ``status``，
    于是无论请求成功与否都走 False；且工具失败会整图中止，"否则人工处理"永远进不去。
    """
    import requests

    from engines.dispatch import run_graph
    from inputs.text_templates import _http_workflow
    from ir import parse_graph

    class _Resp:
        """鸭子类型的 requests 响应。"""

        def __init__(self, code: int) -> None:
            self.status_code = code
            self.reason = "stub"
            self.text = '{"ok": true}'

        def json(self) -> dict:
            return {"ok": True}

    def fake_request(method, url, **kwargs):
        """URL 里带 fail 就返回 500，其余 200。"""
        return _Resp(500 if "fail" in url else 200)

    monkeypatch.setattr(requests, "request", fake_request)

    ok = run_graph(parse_graph(_http_workflow()), {}, max_steps=200)
    assert ok.success, ok.error
    assert ok.final_variables["status"] == 200
    reached = [event.node_id for event in ok.events if event.status == "success"]
    assert reached == ["start", "guard", "fetch", "cond", "par", "task_a", "task_b", "join", "end"]
    assert "human" not in reached

    failing = _http_workflow()
    for node in failing["nodes"]:
        if node["id"] == "fetch":
            node["params"]["url"] = "https://example.com/fail"
    bad = run_graph(parse_graph(failing), {}, max_steps=200)
    assert bad.success, bad.error  # TRY 补偿过，不再整图中止
    reached_bad = [event.node_id for event in bad.events if event.status == "success"]
    assert "human" in reached_bad and "end" in reached_bad
    assert "par" not in reached_bad


def test_few_shots_cover_all_node_kinds():
    from ir import NodeKind

    covered = set()
    for shot in load_few_shots():
        covered.update(n["kind"] for n in shot["graph"]["nodes"])
    assert covered == {k.value for k in NodeKind}


# ==================== B7 测试生成 + 验证 ====================

def test_generate_cases_boundaries():
    graph = load_graph(FIXTURES / "sum_to_n.flow.json")
    cases = generate_cases(graph)
    values = [case.inputs["n"] for case in cases]
    for required in (0, 1, 5, 100):
        assert required in values
    assert all(case.purpose for case in cases)


def test_run_and_verify_sum_passes():
    graph = load_graph(FIXTURES / "sum_to_n.flow.json")
    report = run_and_verify(graph, CodeExecutor())
    assert report.total > 0
    assert report.failed == 0
    assert report.passed == report.total
    for row in report.details:
        assert {"case", "actual", "ok"} <= set(row)


def test_run_and_verify_wrong_expected_fails(monkeypatch):
    import engines.test_generator as tg

    graph = load_graph(FIXTURES / "sum_to_n.flow.json")
    cases = generate_cases(graph)
    bad = [
        type(case)(inputs=case.inputs, expected=case.expected + 1, purpose=case.purpose)
        for case in cases
    ]
    monkeypatch.setattr(tg, "generate_cases", lambda g: bad)
    report = run_and_verify(graph, CodeExecutor())
    assert report.failed == report.total > 0


def test_run_and_verify_odd_even():
    graph = load_graph(FIXTURES / "odd_even.flow.json")
    report = run_and_verify(graph, CodeExecutor())
    assert report.failed == 0


# ==================== B8/B9 预处理 + 形状检测 ====================


def _encode(img) -> bytes:
    import cv2

    ok, buf = cv2.imencode(".png", img)
    assert ok
    return buf.tobytes()


def _draw_shape(kind: str, img, ox: int, oy: int, s: float = 1.0) -> None:
    import cv2
    import numpy as np

    if kind == "rectangle":
        cv2.rectangle(img, (ox, oy), (ox + int(140 * s), oy + int(70 * s)), (0, 0, 0), 3)
    elif kind == "diamond":
        pts = np.array(
            [[ox + 70 * s, oy], [ox + 140 * s, oy + 50 * s],
             [ox + 70 * s, oy + 100 * s], [ox, oy + 50 * s]], np.int32)
        cv2.polylines(img, [pts], True, (0, 0, 0), 3)
    elif kind == "rounded_rect":
        cv2.line(img, (ox + 15, oy), (ox + 125, oy), (0, 0, 0), 3)
        cv2.line(img, (ox + 15, oy + 60), (ox + 125, oy + 60), (0, 0, 0), 3)
        cv2.ellipse(img, (ox + 15, oy + 30), (15, 30), 0, 90, 270, (0, 0, 0), 3)
        cv2.ellipse(img, (ox + 125, oy + 30), (15, 30), 0, -90, 90, (0, 0, 0), 3)
    elif kind == "parallelogram":
        pts = np.array(
            [[ox + 30, oy], [ox + 140, oy], [ox + 110, oy + 60], [ox, oy + 60]], np.int32)
        cv2.polylines(img, [pts], True, (0, 0, 0), 3)
    elif kind == "arrow":
        pts = np.array(
            [[ox, oy + 20], [ox + 80, oy + 20], [ox + 80, oy], [ox + 120, oy + 30],
             [ox + 80, oy + 60], [ox + 80, oy + 40], [ox, oy + 40]], np.int32)
        cv2.polylines(img, [pts], True, (0, 0, 0), 3)


def test_preprocess_pipeline():
    cv2 = pytest.importorskip("cv2")
    np = pytest.importorskip("numpy")
    from inputs.image_processor import preprocess

    img = np.full((400, 600, 3), 255, np.uint8)
    cv2.rectangle(img, (100, 100), (300, 200), (0, 0, 0), 3)
    result = preprocess(_encode(img))
    assert result.binary.ndim == 2
    assert result.binary.max() == 255  # 墨迹=白
    assert result.gray.ndim == 2


def test_shape_accuracy_five_kinds():
    pytest.importorskip("cv2")
    np = pytest.importorskip("numpy")
    from inputs.image_processor import preprocess
    from inputs.shape_detector import detect_shapes

    kinds = ["rectangle", "diamond", "rounded_rect", "parallelogram", "arrow"]
    correct = total = 0
    for kind in kinds:
        for scale in (1.0, 1.5, 0.8):
            img = np.full((600, 900, 3), 255, np.uint8)
            _draw_shape(kind, img, 100, 100, scale)
            shapes = detect_shapes(preprocess(_encode(img)).binary)
            total += 1
            correct += kind in [s.kind for s in shapes]
    assert correct / total >= 0.8, f"形状分类准确率 {correct}/{total} < 80%"


def test_ellipse_is_rounded_rect():
    cv2 = pytest.importorskip("cv2")
    np = pytest.importorskip("numpy")
    from inputs.image_processor import preprocess
    from inputs.shape_detector import detect_shapes

    img = np.full((600, 900, 3), 255, np.uint8)
    cv2.ellipse(img, (200, 150), (80, 35), 0, 0, 360, (0, 0, 0), 3)
    shapes = detect_shapes(preprocess(_encode(img)).binary)
    assert [s.kind for s in shapes] == ["rounded_rect"]


def test_perspective_correction():
    cv2 = pytest.importorskip("cv2")
    np = pytest.importorskip("numpy")
    from inputs.image_processor import correct_perspective

    img = np.full((500, 500, 3), 255, np.uint8)
    pts = np.array([[60, 90], [450, 40], [470, 430], [50, 460]], np.int32)
    cv2.polylines(img, [pts], True, (0, 0, 0), 4)
    corrected = correct_perspective(img)
    assert corrected.shape[0] > 100 and corrected.shape[1] > 100
    assert corrected.shape != img.shape  # 发生了矫正变换

# ==================== B7 × A4 真实引擎交叉验证 ====================

def test_run_and_verify_with_real_engine():
    from engines.test_generator import DispatchExecutor

    for fixture in ("sum_to_n.flow.json", "odd_even.flow.json"):
        graph = load_graph(FIXTURES / fixture)
        report = run_and_verify(graph, DispatchExecutor())
        assert report.failed == 0, (fixture, report.details)


def test_templates_compatible_with_expression_whitelist():
    from engines.dispatch import run_graph
    from inputs.text_templates import TEMPLATES
    from ir import parse_graph

    for tpl in TEMPLATES:
        if tpl["domain"] != Domain.FLOWCHART:
            continue  # workflow 会发真实 HTTP，不在单测里跑
        graph = parse_graph(tpl["build"]())
        result = run_graph(graph, {}, max_steps=20000)
        assert result.success, (graph.name, result.error)


@pytest.mark.parametrize(
    ("text", "inputs", "want"),
    [
        ("输入整数n，判断奇偶，偶数输出偶数否则输出奇数", {"n": 7}, "奇数"),
        ("输入n，累加1到n求和并输出total", {"n": 100}, 5050),
        ("输入三个数a、b、c，求最大值并输出", {"a": 3, "b": 9, "c": 5}, 9),
        ("输入字符串s，反转后输出", {"s": "abcd"}, "dcba"),
        ("输入成绩score，按分数分级：90以上优秀，80以上良好，60以上及格，否则不及格", {"score": 85}, "良好"),
        ("输入年份year，判断是否闰年", {"year": 2000}, "闰年"),
        ("输入n，判断是否素数", {"n": 97}, "是素数"),
        ("输入n，判断是否素数", {"n": 9}, "不是素数"),
        ("用冒泡思路对列表nums单趟冒泡出最大值并输出", {"nums": [5, 2, 9, 1]}, 9),
        ("找出所有水仙花数并输出", {}, 407),
    ],
)
def test_real_engine_matches_codegen(text, inputs, want):
    from engines.dispatch import run_graph

    graph = to_graph(text, Domain.FLOWCHART)
    result = run_graph(graph, inputs, max_steps=20000)
    assert result.success, result.error
    actual = list(result.outputs.values())[-1]
    assert actual == want, (graph.name, actual, want)
    value, _ = _solve(graph, **inputs)
    assert value == actual  # 解释器与生成代码两条独立路径结果一致


# ==================== B11 边检测 ====================

def test_edge_detector_direction():
    cv2 = pytest.importorskip("cv2")
    np = pytest.importorskip("numpy")
    from inputs.edge_detector import detect_edges
    from inputs.image_processor import preprocess
    from inputs.shape_detector import detect_shapes

    img = np.full((400, 800, 3), 255, np.uint8)
    cv2.rectangle(img, (50, 100), (190, 170), (0, 0, 0), 3)
    cv2.rectangle(img, (400, 100), (540, 170), (0, 0, 0), 3)
    cv2.line(img, (200, 135), (390, 135), (0, 0, 0), 3)
    for da in (1.3, -1.3):
        tip = (int(390 - 14 * math.cos(da)), int(135 - 14 * math.sin(da)))
        cv2.line(img, (390, 135), tip, (0, 0, 0), 3)
    processed = preprocess(_encode(img))
    shapes = detect_shapes(processed.binary)
    assert len(shapes) == 2
    node_ids = {i: f"n{i}" for i in range(len(shapes))}
    edges = detect_edges(processed.binary, shapes, node_ids)
    assert len(edges) == 1
    left = min(range(len(shapes)), key=lambda i: shapes[i].center[0])
    right = 1 - left
    assert edges[0].from_ == node_ids[left]
    assert edges[0].to == node_ids[right]


# ==================== B12 手绘 → IR ====================

def _disable_ocr(monkeypatch):
    import inputs.text_recognizer as tr

    def _raise(self):
        raise tr.OCRError("测试禁用 OCR")

    monkeypatch.setattr(tr.TextRecognizer, "_ensure_ocr", _raise)


def _sketch_flowchart() -> bytes:
    import cv2
    import numpy as np

    img = np.full((700, 1000, 3), 255, np.uint8)
    _draw_shape("rounded_rect", img, 45, 60)
    _draw_shape("parallelogram", img, 300, 60)
    pts = np.array([[620, 40], [700, 90], [620, 140], [540, 90]], np.int32)
    cv2.polylines(img, [pts], True, (0, 0, 0), 3)
    cv2.rectangle(img, (800, 60), (940, 120), (0, 0, 0), 3)
    _draw_shape("rounded_rect", img, 445, 300)

    def arrow(p1, p2):
        cv2.line(img, p1, p2, (0, 0, 0), 3)
        ang = math.atan2(p2[1] - p1[1], p2[0] - p1[0])
        for da in (1.3, -1.3):
            tip = (int(p2[0] - 14 * math.cos(ang + da)), int(p2[1] - 14 * math.sin(ang + da)))
            cv2.line(img, p2, tip, (0, 0, 0), 3)

    arrow((200, 90), (295, 90))
    arrow((475, 90), (535, 90))
    arrow((705, 90), (795, 90))
    arrow((870, 125), (600, 295))
    return _encode(img)


def test_sketch_adapter_end_to_end(monkeypatch):
    pytest.importorskip("cv2")
    pytest.importorskip("numpy")
    from inputs.sketch_adapter import to_graph as sketch_to_graph

    _disable_ocr(monkeypatch)
    graph = sketch_to_graph(_sketch_flowchart(), Domain.FLOWCHART)
    assert graph.provenance.source == "sketch"
    assert graph.provenance.needs_review is True
    assert diagnose_payload(graph.to_dict()) == []
    kinds = [n.kind.value for n in graph.nodes]
    assert len(graph.nodes) == 5, kinds
    assert kinds[0] == "START" and kinds[-1] == "END"
    assert kinds.count("CONDITION") == 1
    cond = next(n for n in graph.nodes if n.kind.value == "CONDITION")
    outs = graph.out_edges(cond.id)
    assert sorted(e.label for e in outs) == ["False", "True"]

    # 回归：OCR 缺失时兜底参数也必须合法——曾出现 {"code": "pass"} 与 {"expr": "result"}，
    # 结构校验能过，但 A8 报 E005、生成的代码一跑就 NameError。
    from engines.logic_validator import validate_graph

    errors = [issue for issue in validate_graph(graph) if issue.severity == "error"]
    assert errors == [], [(i.code, i.message) for i in errors]

    namespace: dict = {"__file__": __file__}
    exec(compile(generate(graph), "<sketch-gen>", "exec"), namespace)
    with contextlib.redirect_stdout(io.StringIO()):
        value = namespace["solve"]()
    assert value is not None  # 兜底输出是占位文本，不要求业务结果正确


def test_sketch_adapter_blank_image(monkeypatch):
    pytest.importorskip("cv2")
    np = pytest.importorskip("numpy")
    from inputs.sketch_adapter import SketchAdapterError
    from inputs.sketch_adapter import to_graph as sketch_to_graph

    _disable_ocr(monkeypatch)
    blank = np.full((400, 600, 3), 255, np.uint8)
    with pytest.raises(SketchAdapterError):
        sketch_to_graph(_encode(blank), Domain.FLOWCHART)


@pytest.mark.skipif(not os.getenv("RUN_OCR_TESTS"), reason="需下载 Paddle 模型，设 RUN_OCR_TESTS=1 启用")
def test_ocr_real_model():
    cv2 = pytest.importorskip("cv2")
    np = pytest.importorskip("numpy")
    from inputs.text_recognizer import recognize_text

    img = np.full((120, 400, 3), 255, np.uint8)
    cv2.putText(img, "input n", (30, 80), cv2.FONT_HERSHEY_SIMPLEX, 1.5, (0, 0, 0), 3)
    text = recognize_text(img)
    assert text.strip() != ""


def test_recognizer_join_lines_filters_low_score():
    from inputs.text_recognizer import TextRecognizer

    result = [[[[[0, 0], [1, 0], [1, 1], [0, 1]], ("输入 n", 0.95)],
               [[[0, 0], [1, 0], [1, 1], [0, 1]], ("噪", 0.2)]]]
    assert TextRecognizer._join_lines(result) == "输入 n"
    assert TextRecognizer._join_lines(None) == ""
    assert TextRecognizer._join_lines([None]) == ""


def test_recognizer_region_with_stub(monkeypatch):
    pytest.importorskip("cv2")
    np = pytest.importorskip("numpy")
    from inputs.text_recognizer import TextRecognizer

    class StubOCR:
        def ocr(self, image, cls=True):
            assert image.shape[0] > 0 and image.shape[1] > 0
            return [[[[[0, 0], [1, 0], [1, 1], [0, 1]], ("n > 0", 0.9)]]]

    recognizer = TextRecognizer()
    monkeypatch.setattr(recognizer, "_ensure_ocr", lambda: StubOCR())
    img = np.full((200, 300, 3), 255, np.uint8)
    assert recognizer.recognize_region(img, (50, 50, 100, 60)) == "n > 0"
    assert recognizer.recognize_region(img, (-100, -100, 10, 10)) == ""
