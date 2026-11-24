"""多语言生成的**验收**：不是"看着像 C"，而是真的编译、真的运行、和 Python 版对答案。

这个文件存在的理由，写在 ``engines/code_targets.py`` 的模块 docstring 里：

    支持 Python / C / C++ / Java / JavaScript —— 这五种本机有运行时，
    ``tests/test_code_targets.py`` 会真的编译并运行生成物、和 Python 版对答案。

为什么非跑不可：「生成的代码能不能跑」和「生成的代码看着对不对」是两件事。
占位符挑错（``%d`` 打浮点）、忘了声明中间变量（``'acc' undeclared``）、
布尔没翻（``'False' undeclared``）—— 这三类毛病**全都长得像对的**，
只有把编译器请出来才会现形。上一轮就是这么抓到的。

两条设计原则：

1. **Python 版是唯一的口径**。不写死期望值，而是先跑 Python 版取输出，
   再要求其余四门语言的 stdout 与它逐字一致。图改了、期望值不用改。
2. **工具链缺席就跳过，不假装通过**。机器上没装 gcc 时这条测试是 ``skipped``
   而不是 ``passed``——宁可显式留白，也不要一个骗人的绿勾。
"""

from __future__ import annotations

import pathlib
import shutil
import subprocess
import sys

import pytest

from engines.code_generator import CodeGenError, generate
from engines.code_targets import TARGETS, get_target
from ir.flow_ir import FlowGraph, load_graph

# ==================== 工具链 ====================

#: 语言 → 跑它需要哪些可执行文件（第一个用于编译/解释，全都有才算"能用"）
_TOOLCHAIN: dict[str, tuple[str, ...]] = {
    "python": (),
    "c": ("gcc",),
    "cpp": ("g++",),
    "java": ("javac", "java"),
    "javascript": ("node",),
}


def _missing(language: str) -> list[str]:
    return [tool for tool in _TOOLCHAIN[language] if shutil.which(tool) is None]


def _skip_if_no_toolchain(language: str) -> None:
    missing = _missing(language)
    if missing:
        pytest.skip(f"本机没有 {', '.join(missing)}，{language} 版没法真跑")


# ==================== 用例 ====================

#: 夹具名 → 命令行参数。只放**纯标量**的图：
#: 列表 / 字典那几张按设计只能出 Python（已知边界 #35），由下面的拒绝对照组覆盖。
_CASES: dict[str, list[str]] = {
    "circle_area": ["3"],
    "factorial": ["5"],
    "odd_even": ["7"],
    "prime": ["7"],
    "sum_to_n": ["10"],
}

#: 多语言必须全部拒收的夹具（动态容器）
_CONTAINER_CASES = ("stack_bracket", "heap_insert", "linked_max")


def _fixture_path(name: str) -> str:
    return f"tests/fixtures/ir/{name}.flow.json"


def _text(raw: bytes) -> str:
    """编译器的诊断信息按平台编码输出（Windows 上是 GBK），不能假定 UTF-8。

    只影响**失败信息**的呈现，不影响生成物本身——但失败信息读不出来，
    这条测试就白写了，所以老老实实先试 UTF-8 再退回 GBK。
    """
    for encoding in ("utf-8", "gbk"):
        try:
            return raw.decode(encoding)
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8", "replace")


def _build(cmd: list[str]) -> subprocess.CompletedProcess[bytes]:
    return subprocess.run(cmd, capture_output=True, timeout=120)


def _run(language: str, code: str, args: list[str], workdir: pathlib.Path) -> str:
    """把生成物落盘、编译（如果需要）、运行，返回 stdout。

    任何一步失败都断言失败并带上编译器的原话——被编译器的报错喂了一轮之后，
    我确认没有比"原样贴出来"更好用的失败信息。
    """
    target = get_target(language)

    if language == "python":
        script = workdir / f"prog{target.ext}"
        script.write_text(code, encoding="utf-8")
        cmd = [sys.executable, str(script), *args]

    elif language in {"c", "cpp"}:
        compiler = "gcc" if language == "c" else "g++"
        std = "-std=c11" if language == "c" else "-std=c++17"
        source = workdir / f"prog{target.ext}"
        source.write_text(code, encoding="utf-8")
        binary = workdir / "prog.exe"
        build = _build([compiler, std, "-o", str(binary), str(source)])
        assert build.returncode == 0, f"{compiler} 编译失败：\n{_text(build.stderr)}"
        cmd = [str(binary), *args]

    elif language == "java":
        # 生成物里是 `public class Main`，文件名必须跟着叫 Main.java，否则 javac 直接拒。
        source = workdir / "Main.java"
        source.write_text(code, encoding="utf-8")
        build = _build(["javac", "-encoding", "UTF-8", "-d", str(workdir), str(source)])
        assert build.returncode == 0, f"javac 编译失败：\n{_text(build.stderr)}"
        cmd = ["java", "-Dfile.encoding=UTF-8", "-cp", str(workdir), "Main", *args]

    else:  # javascript
        script = workdir / f"prog{target.ext}"
        script.write_text(code, encoding="utf-8")
        cmd = ["node", str(script), *args]

    done = _build(cmd)
    stdout = _text(done.stdout)
    stderr = _text(done.stderr)
    assert done.returncode == 0, f"{language} 版运行失败（退出码 {done.returncode}）：\n{stderr}"
    return stdout


def _normalise(text: str) -> str:
    """抹平**表示差异**，但不抹平数值差异。

    - 布尔：Python 打 ``True``，C/Java/JS 打 ``true`` —— 同一个值，不同拼法。
    - 行尾空白：``%.17g`` 之后没有尾随空格，但 Java 有时会有，不值得为它判红。
    """
    out = []
    for line in text.replace("\r\n", "\n").split("\n"):
        stripped = line.rstrip()
        if stripped in {"True", "False"}:
            stripped = stripped.lower()
        out.append(stripped)
    return "\n".join(out).strip()


# ==================== 主矩阵：五种语言对同一张图给出同一个答案 ====================


@pytest.mark.parametrize("language", list(TARGETS))
@pytest.mark.parametrize("fixture", list(_CASES))
def test_every_language_runs_and_agrees_with_python(
    language: str, fixture: str, tmp_path: pathlib.Path
) -> None:
    """同一张流程图，五门语言各生成一份，编译运行后输出必须逐字一致。"""
    _skip_if_no_toolchain(language)
    graph = load_graph(_fixture_path(fixture))
    args = _CASES[fixture]

    # Python 版当口径：先跑它拿期望值，期望值不写死在文件里，图改了不用回来改数字。
    py_dir = tmp_path / "py"
    py_dir.mkdir()
    expected = _run("python", generate(graph, "python"), args, py_dir)

    lang_dir = tmp_path / language
    lang_dir.mkdir()
    actual = _run(language, generate(graph, language), args, lang_dir)

    assert _normalise(actual) == _normalise(expected), (
        f"{fixture} 用 {language} 跑出来的结果和 Python 版不一致："
        f"{_normalise(actual)!r} != {_normalise(expected)!r}"
    )


# ==================== 编译器自己的口味：零告警 ====================

_STRICT_CASES = ("circle_area", "prime", "sum_to_n")


@pytest.mark.parametrize(
    ("language", "compiler", "std"),
    [("c", "gcc", "-std=c11"), ("cpp", "g++", "-std=c++17")],
)
def test_generated_c_family_compiles_without_a_single_warning(
    language: str, compiler: str, std: str, tmp_path: pathlib.Path
) -> None:
    """``-Wall -Wextra -Werror``：生成的 C/C++ 必须一条告警都没有。

    这不是洁癖。生成的代码会被用户直接贴进自己的项目，一串 ``unused variable``
    会让"生成的代码质量差"变成第一印象；而 ``-Werror`` 能顺带抓住
    "声明了没赋值""精度截断"这类还没表现成错误的问题。
    """
    _skip_if_no_toolchain(language)
    for name in _STRICT_CASES:
        graph = load_graph(_fixture_path(name))
        source = tmp_path / f"{name}{get_target(language).ext}"
        source.write_text(generate(graph, language), encoding="utf-8")
        build = _build(
            [compiler, std, "-Wall", "-Wextra", "-Werror", "-o", str(tmp_path / "prog.exe"), str(source)]
        )
        assert build.returncode == 0, f"{name}（{language}）有告警：\n{_text(build.stderr)}"


def test_generated_java_survives_lint(tmp_path: pathlib.Path) -> None:
    """``-Xlint:all`` 下 javac 也得闭嘴：未用变量、序列化警告都算。"""
    _skip_if_no_toolchain("java")
    for name in _STRICT_CASES:
        # 生成物是 `public class Main`，每个用例单独一个目录，文件都得叫 Main.java。
        work = tmp_path / name
        work.mkdir()
        graph = load_graph(_fixture_path(name))
        source = work / "Main.java"
        source.write_text(generate(graph, "java"), encoding="utf-8")
        build = _build(["javac", "-encoding", "UTF-8", "-Xlint:all", "-d", str(work), str(source)])
        assert build.returncode == 0, f"{name}（java）有告警：\n{_text(build.stderr)}"


# ==================== 反过来守：该拒绝的必须拒绝，且说清为什么 ====================


@pytest.mark.parametrize("language", [lang for lang in TARGETS if lang != "python"])
@pytest.mark.parametrize("fixture", list(_CONTAINER_CASES))
def test_dynamic_containers_are_refused_with_a_pointer(language: str, fixture: str) -> None:
    """列表 / 字典只能出 Python，且报错要指向已知边界 #35。

    宁可当场拒绝，也不要生成一份 C 的"假 Python"——那种东西能编译、能跑，
    只是结果是错的，比报错难查一百倍。
    """
    graph = load_graph(_fixture_path(fixture))
    with pytest.raises(CodeGenError) as excinfo:
        generate(graph, language)

    message = str(excinfo.value)
    assert "#35" in message, f"拒绝理由没指向已知边界 #35：{message}"
    assert language in message or get_target(language).name in message


def test_container_graph_still_generates_python() -> None:
    """拒绝只发生在别的语言上：同一张图，Python 版照旧能出、能跑。"""
    graph = load_graph(_fixture_path("stack_bracket"))
    code = generate(graph, "python")
    assert "def solve(" in code


@pytest.mark.parametrize("language", [lang for lang in TARGETS if lang != "python"])
def test_workflow_can_only_be_python(language: str) -> None:
    """workflow 编排脚本要 import 本项目的执行器，别的语言没有对应运行时。"""
    graph = load_graph(_fixture_path("diamond_parallel"))
    with pytest.raises(CodeGenError, match="workflow"):
        generate(graph, language)

    assert "run_graph" in generate(graph, "python")


# ==================== 元数据与别名 ====================


def test_every_target_declares_a_complete_identity() -> None:
    """语言下拉框、下载按钮的 mime、代码块高亮全靠这几个字段，缺一个界面就残。"""
    for key, target in TARGETS.items():
        assert target.key == key
        assert target.name and target.ext.startswith(".")
        assert target.highlight and target.mime
        assert target.run_hint
        assert target.ext not in {t.ext for k, t in TARGETS.items() if k != key}, (
            f"{key} 的扩展名 {target.ext} 和别的语言撞了，下载下来会互相覆盖"
        )


def test_language_aliases_resolve() -> None:
    """界面上写 python / c / cpp / java / javascript，命令行里人爱写 py / c++ / js。"""
    assert get_target("py").key == "python"
    assert get_target("c++").key == "cpp"
    assert get_target("js").key == "javascript"
    assert get_target("node").key == "javascript"
    assert get_target("Python").key == "python"


def test_unknown_language_is_rejected_by_name() -> None:
    with pytest.raises(CodeGenError) as excinfo:
        get_target("rust")
    assert "rust" in str(excinfo.value)


def test_default_language_is_still_python() -> None:
    """B15 之前的老调用 ``generate(graph)`` 必须一字不差地继续工作。"""
    graph = load_graph(_fixture_path("circle_area"))
    assert generate(graph) == generate(graph, "python")
    assert "def solve(" in generate(graph)


# ==================== 拒绝矩阵：翻不动的写法必须当场拒绝 ====================

#: 只做一步赋值的极简图，用来单独喂一种"翻不动的写法"
def _one_step(assign: str) -> FlowGraph:
    return FlowGraph.model_validate(
        {
            "domain": "flowchart",
            "name": "probe",
            "nodes": [
                {"id": "s", "kind": "START"},
                {"id": "p", "kind": "PROCESS", "params": {"assign": assign}},
                {"id": "o", "kind": "OUTPUT", "params": {"expr": "x"}},
                {"id": "e", "kind": "END"},
            ],
            "edges": [
                {"from": "s", "to": "p"},
                {"from": "p", "to": "o"},
                {"from": "o", "to": "e"},
            ],
            "provenance": {"source": "manual"},
        }
    )


def _for_loop(spec: str) -> FlowGraph:
    """START → FOR(spec) → PROCESS(i = i + 0) → END（循环体故意保持最简）。"""
    return FlowGraph.model_validate(
        {
            "domain": "flowchart",
            "name": "probe_loop",
            "nodes": [
                {"id": "s", "kind": "START"},
                {"id": "f", "kind": "FOR", "params": {"var": "i", "iter": spec}},
                {"id": "b", "kind": "PROCESS", "params": {"assign": "total = total + i"}},
                {"id": "e", "kind": "END"},
            ],
            "edges": [
                {"from": "s", "to": "f"},
                {"from": "f", "to": "b", "label": "True", "type": "conditional"},
                {"from": "b", "to": "f"},
                {"from": "f", "to": "e", "label": "False", "type": "conditional"},
            ],
            "variables": {"total": {"type": "int", "default": 0}},
            "provenance": {"source": "manual"},
        }
    )


#: (赋值写法, 报错里必须出现的关键词) —— 每一条都是"能翻但会算错"的形状，
#: 全部必须拒绝。翻出来能编译、结果不对，是最难查的一类 bug。
_REFUSED_EXPRESSIONS: list[tuple[str, str]] = [
    ("x = sum(items)", "sum()"),
    ("x = sorted(items)", "sorted()"),
    ("x = any(items)", "any()"),
    ("x = all(items)", "all()"),
    ("x = str(n)", "str()"),
    ("x = bool(n)", "bool()"),
    ("x = n // 2", "整除"),
    ("x = 1 < n < 10", "比较"),
    ("x = obj.method(n)", "内置函数"),
    ("x = frobnicate(n)", "frobnicate"),
    ("x = max(a, b, c)", "两个参数"),
    ("x = n if n > 0 else 0", ""),  # 三目是支持的，这条用来对照下面一条
]


@pytest.mark.parametrize(("assign", "keyword"), _REFUSED_EXPRESSIONS[:-1])
@pytest.mark.parametrize("language", [lang for lang in TARGETS if lang != "python"])
def test_untranslatable_expression_is_refused(language: str, assign: str, keyword: str) -> None:
    """这些写法各语言都能"译"出来，但语义会变——所以宁可拒绝。"""
    with pytest.raises(CodeGenError) as excinfo:
        generate(_one_step(assign), language)
    message = str(excinfo.value)
    assert keyword in message, f"报错没说清是哪个写法的问题：{message}"
    assert get_target(language).name in message, f"报错没说是哪门语言：{message}"


@pytest.mark.parametrize("language", [lang for lang in TARGETS if lang != "python"])
def test_ternary_expression_is_not_collateral_damage(language: str) -> None:
    """对照组：三目（`a if c else b`）四门语言都有，不能被上面那批误伤。"""
    code = generate(_one_step("x = n if n > 0 else 0"), language)
    assert "?" in code or "if" in code


@pytest.mark.parametrize("language", ["c", "cpp", "java", "javascript"])
def test_for_loop_step_is_refused_but_plain_range_works(language: str) -> None:
    """``range(1, 10, 2)`` 要写成"起始/步长"两段，四门语言的 for 写法都不一样，先拒。

    ``range(n)`` 和 ``range(a, b)`` 是支持的，下面顺手验一遍——不然"拒得对"和
    "什么都不给"就分不清了。
    """
    with pytest.raises(CodeGenError, match="步长"):
        generate(_for_loop("range(1, 10, 2)"), language)

    assert "i" in generate(_for_loop("range(1, 10)"), language)
    assert "i" in generate(_for_loop("range(10)"), language)


def test_for_loop_spec_must_be_range() -> None:
    """图上的 for 只认 ``range(...)``：别的可迭代对象在 IR 里本来就表达不了。"""
    with pytest.raises(CodeGenError, match="range"):
        generate(_for_loop("items"), "c")


def test_python_target_never_refuses_these() -> None:
    """Python 是母语，上面那批"别的语言翻不动"的写法它必须全都吃得下。

    这条是防"顺手把源语言也一起卡死"——拒绝逻辑写在 BraceTarget 上，
    PythonTarget 不该受任何影响。
    """
    for assign, _ in _REFUSED_EXPRESSIONS:
        assert generate(_one_step(assign), "python")


# ==================== 占位符：C 的 %d / %.17g 不能猜错 ====================


@pytest.mark.parametrize(
    ("assign", "fragment"),
    [
        ("x = 3", '"%d\\n"'),  # 整数字面量
        ("x = 3.5", '"%.17g\\n"'),  # 浮点字面量
        ("x = n % 2", '"%d\\n"'),  # 取余必是整数
        ("x = 1.5 + n", '"%.17g\\n"'),  # 一侧是浮点，结果就是浮点
        ("x = round(1.4)", '"%.17g\\n"'),  # round 给 float
        ('x = len("ab")', '"%d\\n"'),  # len 给 int
        ("x = n > 0", '? "true" : "false"'),  # 比较给 bool：要三元转字面量
        ("x = not n", '? "true" : "false"'),  # 布尔取反
        ("x = n if n > 0 else 0", '"%d\\n"'),  # 三目看分支的类型
        ('x = "hi"', '"%s\\n"'),  # 字符串字面量
    ],
)
def test_c_placeholder_follows_the_value_type(assign: str, fragment: str) -> None:
    """C 的 printf 占位符要跟变量类型对上，这道锁是被一个真 bug 逼出来的。

    之前 `面积 = 3.14*r*r` 在 C 里打出 `1546188226` —— 那是 3.14 的 IEEE 位模式
    被 `%d` 当整数读了。编译通过、运行成功、数字离谱，属于最难查的一类。
    另一个坑是 `%g` 只保留 6 位有效数字（`28.26` vs `28.259999999999998`），
    所以浮点一律用 `%.17g`。
    """
    code = generate(_one_step(assign), "c")
    line = next((ln for ln in code.splitlines() if "printf" in ln), "")
    assert line, f"{assign} 没生成 printf：\n{code}"
    assert fragment in line, f"{assign} 的占位符不对：{line}"
