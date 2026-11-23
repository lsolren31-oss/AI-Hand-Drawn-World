"""花括号语言的代码转图回归：C / C++ / Java / Go / 仓颉 / JS / C# / Rust / Kotlin / Swift。

锁三件事，顺序就是重要程度：

1. **同一段算法，十门语言画出来是同一张图**。各语言各写一套发射逻辑就会漂，
   而拓扑就是全部语义 —— 漂了就是"看着像，跑出来错"。
2. **转出来的图真能跑对**。只断言节点数等于没验：`for` 的边界写成 `range(1, n + 1)`
   还是 `range(1, n)`，节点数一样，结果差一个 n。
3. **读不懂一定报错，且带行号**。给一张编出来的图，用户会拿去执行、去演示。

对应的实现分工：``inputs/code_brace.py``（词法 + 子集解析）、
``inputs/code_dialects.py``（语言差异表）、``inputs/code_build.py``（唯一的发射器）。
"""

from __future__ import annotations

import pytest

from engines.dispatch import run_graph
from inputs.code_dialects import detect, get, names
from inputs.code_reader import CodeReadError, to_graph

# ---------------------------------------------------------------- 样例

#: 十门语言写同一件事：读入 n，累加 1..n，输出。输入语法各不相同是重点。
SUM_PROGRAMS: dict[str, str] = {
    "c": """
#include <stdio.h>
int main() {
    int n, total = 0;
    scanf("%d", &n);
    for (int i = 1; i <= n; i++) {
        total += i;
    }
    printf("%d\\n", total);
    return 0;
}
""",
    "cpp": """
#include <iostream>
using namespace std;
int main() {
    int n, total = 0;
    cin >> n;
    for (int i = 1; i <= n; i++) {
        total += i;
    }
    cout << total << endl;
    return 0;
}
""",
    "java": """
import java.util.Scanner;
public class Main {
    public static void main(String[] args) {
        Scanner sc = new Scanner(System.in);
        int n = sc.nextInt();
        int total = 0;
        for (int i = 1; i <= n; i++) {
            total += i;
        }
        System.out.println(total);
    }
}
""",
    "go": """
package main
import "fmt"
func main() {
    var n int
    fmt.Scan(&n)
    total := 0
    for i := 1; i <= n; i++ {
        total += i
    }
    fmt.Println(total)
}
""",
    "cangjie": """
main() {
    let n = Int64.parse(readln())
    var total: Int64 = 0
    for (i in 1..=n) {
        total += i
    }
    println(total)
}
""",
    "javascript": """
let n = parseInt(prompt("n"));
let total = 0;
for (let i = 1; i <= n; i++) {
    total += i;
}
console.log(total);
""",
    "csharp": """
using System;
class Program {
    static void Main(string[] args) {
        int n = int.Parse(Console.ReadLine());
        int total = 0;
        for (int i = 1; i <= n; i++) {
            total += i;
        }
        Console.WriteLine(total);
    }
}
""",
    "kotlin": """
fun main() {
    val n = readLine()!!.toInt()
    var total = 0
    for (i in 1..n) {
        total += i
    }
    println(total)
}
""",
    "swift": """
var n = Int(readLine()!)!
var total = 0
for i in 1...n {
    total += i
}
print(total)
""",
}

#: Rust 没有教学级的"读一行整数"写法（真写要 `stdin().read_line` + `parse` 两行，
#: 表达式层也表达不了），所以样例直接把 n 写成字面量 —— 这不影响拓扑验证。
RUST_PROGRAM = """
fn main() {
    let n: i32 = 10;
    let mut total: i32 = 0;
    for i in 1..=n {
        total += i;
    }
    println!("{}", total);
}
"""

#: 带输入的九门：整齐的 START → INPUT → PROCESS → FOR → PROCESS → OUTPUT → END
EXPECTED_KINDS = ["START", "INPUT", "PROCESS", "FOR", "PROCESS", "OUTPUT", "END"]


def _kinds(graph) -> list[str]:
    return [node.kind.value for node in graph.nodes]


def _run(graph, inputs: dict | None = None):
    out = run_graph(graph, inputs or {})
    assert out.success, out.error
    return out


# ---------------------------------------------------------------- 拓扑一致


@pytest.mark.parametrize("language", sorted(SUM_PROGRAMS))
def test_same_algorithm_gives_the_same_graph(language: str) -> None:
    """十门语言写同一段算法，画出来必须是同一张图。

    不比节点序号：C 的 `int n, total = 0;` 里 `total = 0` 出现在读入之前，
    序号自然会和 Java 差一位。要锁的是"有哪几种节点、循环怎么接"。
    """
    graph = to_graph(SUM_PROGRAMS[language], language=language)
    kinds = _kinds(graph)
    assert kinds[0] == "START"
    assert kinds[-1] == "END"
    assert sorted(kinds) == sorted(EXPECTED_KINDS), kinds

    loop = next(node for node in graph.nodes if node.kind.value == "FOR")
    assert loop.params["range"] == "range(1, n + 1)"
    body = next(edge.to for edge in graph.edges if edge.from_ == loop.id and edge.label == "True")
    assert any(edge.from_ == body and edge.to == loop.id for edge in graph.edges), "循环体必须回边"
    outside = next(edge.to for edge in graph.edges if edge.from_ == loop.id and edge.label == "False")
    assert outside != loop.id


@pytest.mark.parametrize("language", sorted(SUM_PROGRAMS))
def test_same_algorithm_gives_the_same_result(language: str) -> None:
    """转完真跑一遍：n=10 → 55。

    这条能抓住一组光看拓扑看不出的错：`i <= n` 被读成 `range(1, n)` 时
    节点数完全一样，只是少了最后一项。
    """
    graph = to_graph(SUM_PROGRAMS[language], language=language)
    assert list(_run(graph, {"n": 10}).outputs.values()) == [55]


def test_rust_range_is_inclusive_at_the_right_end() -> None:
    """Rust 的 `1..=n` 含 n；写成 `1..n` 就少一项。"""
    graph = to_graph(RUST_PROGRAM, language="rust")
    assert _kinds(graph) == ["START", "PROCESS", "PROCESS", "FOR", "PROCESS", "OUTPUT", "END"]
    assert list(_run(graph).outputs.values()) == [55]


# ---------------------------------------------------------------- 自动识别


@pytest.mark.parametrize("language", sorted(SUM_PROGRAMS))
def test_auto_detect_finds_the_language(language: str) -> None:
    """不带 ``language`` 也要能认出来（Swift 只认带 `import Foundation` 的写法，
    见 ``test_swift_needs_explicit_language``）。"""
    if language == "swift":
        pytest.skip("Swift 脚本没有独占关键字，靠用户在下拉里选")
    dialect = detect(SUM_PROGRAMS[language])
    assert dialect is not None, f"{language} 没被认出来"
    assert dialect.key == language


def test_swift_needs_explicit_language() -> None:
    """Swift 长得像 Kotlin / JS：不猜，让它报"请选语言"而不是按错的语法读。"""
    source = "var n = 3\nprint(n)\n"
    assert detect(source) is None or detect(source).key == "swift"
    with pytest.raises(CodeReadError):
        to_graph(source)  # 自动模式：两种都不像 → 指路让用户选


def test_unknown_language_name_lists_what_is_supported() -> None:
    with pytest.raises(CodeReadError) as excinfo:
        to_graph(SUM_PROGRAMS["c"], language="brainfuck")
    assert "不认识的语言" in str(excinfo.value)
    assert "仓颉" in str(excinfo.value)


def test_alias_is_accepted() -> None:
    """`c++` / `golang` / `仓颉` 这些写法都得认。"""
    for alias, expected in [("c++", "cpp"), ("golang", "go"), ("仓颉", "cangjie"), ("py", None)]:
        if expected is None:
            continue
        assert get(alias) is not None and get(alias).key == expected


def test_language_table_is_not_empty_and_has_unique_keys() -> None:
    dialects = names()
    assert len(dialects) >= 10
    assert len({d.key for d in dialects}) == len(dialects)
    assert {d.name for d in dialects} >= {"C", "C++", "Java", "Go", "仓颉"}


# ---------------------------------------------------------------- 判断 / 循环


def test_if_else_splits_into_two_labeled_branches() -> None:
    source = """
int main() {
    int n;
    scanf("%d", &n);
    if (n % 2 == 0) {
        printf("even");
    } else {
        printf("odd");
    }
    return 0;
}
"""
    graph = to_graph(source, language="c")
    cond = next(node for node in graph.nodes if node.kind.value == "CONDITION")
    branches = {edge.label: edge.to for edge in graph.edges if edge.from_ == cond.id}
    assert set(branches) == {"True", "False"}
    assert branches["True"] != branches["False"], "两条分支不能进同一个节点"
    assert cond.params["expr"] == "n % 2 == 0"
    # 两支最后都要汇到结束
    for target in branches.values():
        assert any(edge.from_ == target and edge.to == "end" for edge in graph.edges)


def test_while_loop_has_a_back_edge() -> None:
    source = """
int main() {
    int i = 0;
    int total = 0;
    while (i < 5) {
        total += i;
        i++;
    }
    printf("%d", total);
    return 0;
}
"""
    graph = to_graph(source, language="c")
    loop = next(node for node in graph.nodes if node.kind.value == "WHILE")
    body = [edge.to for edge in graph.edges if edge.from_ == loop.id and edge.label == "True"]
    assert body, "WHILE 必须有 True 出口"
    back = [edge for edge in graph.edges if edge.to == loop.id and edge.from_ not in {"n1", loop.id}]
    assert back, "循环体末尾必须回到判断"
    assert list(_run(graph).outputs.values()) == [10]


def test_logical_operators_are_translated() -> None:
    """`&&` / `||` / `!` 要翻成 and / or / not —— 引擎的白名单按 Python 语法做。"""
    source = """
int main() {
    int a = 4;
    if (a > 0 && !(a > 10) || a == 4) {
        printf("ok");
    }
    return 0;
}
"""
    cond = next(n for n in to_graph(source, language="c").nodes if n.kind.value == "CONDITION")
    assert cond.params["expr"] == "a > 0 and not (a > 10) or a == 4"


@pytest.mark.parametrize(
    ("source", "needle"),
    [
        ("int main() { for (int i = 0; i < 3; i++) { break; } return 0; }", "break"),
        ("int main() { int x = 1; switch (x) { } return 0; }", "switch"),
        ("int main() { int a[3]; a[0] = 1; return 0; }", "下标赋值"),
        ("int main() { int x = 1 & 2; return 0; }", "位与"),
        ("int main() { int x = 1; int y = x > 0 ? 1 : 2; return 0; }", "三目"),
    ],
)
def test_unsupported_syntax_is_rejected_with_line(source: str, needle: str) -> None:
    with pytest.raises(CodeReadError) as excinfo:
        to_graph(source, language="c")
    message = str(excinfo.value)
    assert needle in message
    assert "第 1 行" in message


def test_error_points_at_the_real_line() -> None:
    source = """
int main() {
    int n = 3;
    while (n > 0) {
        break;
    }
    return 0;
}
"""
    with pytest.raises(CodeReadError) as excinfo:
        to_graph(source, language="c")
    assert "第 5 行" in str(excinfo.value)


def test_two_functions_without_main_is_explained() -> None:
    source = """
int add(int a, int b) {
    return a + b;
}
int sub(int a, int b) {
    return a - b;
}
"""
    with pytest.raises(CodeReadError) as excinfo:
        to_graph(source, language="c")
    assert "没有 main" in str(excinfo.value)


# ---------------------------------------------------------------- 声明与类型


def test_declared_types_reach_the_variable_table() -> None:
    """`int n` / `double rate` 要变成变量表里的类型 —— 否则 INPUT 拿到的是字符串。"""
    source = """
int main() {
    int n;
    double rate;
    scanf("%d", &n);
    rate = 0.5;
    printf("%f", rate);
    return 0;
}
"""
    graph = to_graph(source, language="c")
    assert graph.variables["n"]["type"] == "int"
    assert graph.variables["rate"]["type"] in {"double", "float"}


def test_input_keeps_the_declared_type() -> None:
    """`int n;` 后面 `cin >> n`：读入写法本身不带类型，不能把 int 冲成 any。"""
    source = """
#include <iostream>
using namespace std;
int main() {
    int n;
    cin >> n;
    cout << n << endl;
    return 0;
}
"""
    graph = to_graph(source, language="cpp")
    assert graph.variables["n"] == {"type": "int"}


def test_literal_initializer_becomes_default_value() -> None:
    source = "int main() { int total = 0; printf(\"%d\", total); return 0; }"
    graph = to_graph(source, language="c")
    assert graph.variables["total"] == {"type": "int", "default": 0}


def test_main_return_does_not_become_an_output_node() -> None:
    """`return 0;` 是进程退出码，不是算法的产出：画成"输出 0"会让图上多一个傻框。"""
    source = "int main() { int n = 5; printf(\"%d\", n); return 0; }"
    kinds = _kinds(to_graph(source, language="c"))
    assert kinds.count("OUTPUT") == 1


def test_helper_function_return_does_become_output() -> None:
    """非 main 的函数里 `return` 是"交出去"，按约定降级成输出 + 结束。"""
    source = """
int double_it(int n) {
    return n * 2;
}
"""
    graph = to_graph(source, language="c")
    assert _kinds(graph) == ["START", "INPUT", "OUTPUT", "END"]
    assert list(_run(graph, {"n": 21}).outputs.values()) == [42]


# ---------------------------------------------------------------- 输出 / 输入写法


@pytest.mark.parametrize(
    ("language", "source", "expected"),
    [
        ("c", 'int main() { printf("%d\\n", 7); return 0; }', 7),
        ("cpp", "int main() { int x = 7; cout << x << endl; return 0; }", 7),
        ("java", "class A { public static void main(String[] a) { System.out.println(7); } }", 7),
        ("go", 'package main\nimport "fmt"\nfunc main() { fmt.Println(7) }', 7),
        ("cangjie", "main() { println(7) }", 7),
        ("javascript", "console.log(7);", 7),
        ("csharp", "using System;\nclass P { static void Main(string[] a) { Console.WriteLine(7); } }", 7),
        ("rust", 'fn main() { println!("{}", 7); }', 7),
        ("kotlin", "fun main() { println(7) }", 7),
        ("swift", "print(7)", 7),
    ],
)
def test_every_language_can_print_a_number(language: str, source: str, expected: int) -> None:
    """十种"打印"写法都要落到同一个 OUTPUT 节点上。"""
    graph = to_graph(source, language=language)
    assert list(_run(graph).outputs.values()) == [expected]


def test_printf_with_two_placeholders_is_rejected() -> None:
    """一个输出框放不下两个占位符，报错比硬塞好。"""
    source = 'int main() { int a = 1; int b = 2; printf("%d %d", a, b); return 0; }'
    with pytest.raises(CodeReadError) as excinfo:
        to_graph(source, language="c")
    assert "占位" in str(excinfo.value)


def test_scanf_with_two_targets_is_rejected() -> None:
    source = 'int main() { int a; int b; scanf("%d %d", &a, &b); return 0; }'
    with pytest.raises(CodeReadError) as excinfo:
        to_graph(source, language="c")
    assert "一行读一个" in str(excinfo.value)


def test_scanner_declaration_is_not_a_step() -> None:
    """`Scanner sc = new Scanner(System.in)` 是准备工作，不该在图上占一格。"""
    source = """
import java.util.Scanner;
public class A {
    public static void main(String[] a) {
        Scanner sc = new Scanner(System.in);
        int n = sc.nextInt();
        System.out.println(n);
    }
}
"""
    graph = to_graph(source, language="java")
    assert _kinds(graph) == ["START", "INPUT", "OUTPUT", "END"]
    assert "sc" not in graph.variables


# ---------------------------------------------------------------- 区间写法


@pytest.mark.parametrize(
    ("language", "source", "n", "expected"),
    [
        # `i < n` 与 `i <= n` 差一项，是这类转换最容易错的地方
        ("c", "int main() { int s = 0; for (int i = 1; i < 4; i++) { s += i; } printf(\"%d\", s); return 0; }", None, 6),
        ("c", "int main() { int s = 0; for (int i = 1; i <= 4; i++) { s += i; } printf(\"%d\", s); return 0; }", None, 10),
        ("swift", "var s = 0\nfor i in 1..<4 { s += i }\nprint(s)", None, 6),
        ("swift", "var s = 0\nfor i in 1...4 { s += i }\nprint(s)", None, 10),
        ("rust", 'fn main() { let mut s = 0; for i in 1..4 { s += i; } println!("{}", s); }', None, 6),
        ("rust", 'fn main() { let mut s = 0; for i in 1..=4 { s += i; } println!("{}", s); }', None, 10),
        ("kotlin", "fun main() { var s = 0\n for (i in 1..4) { s += i }\n println(s) }", None, 10),
        ("kotlin", "fun main() { var s = 0\n for (i in 1 until 4) { s += i }\n println(s) }", None, 6),
    ],
)
def test_range_bounds_keep_their_meaning(
    language: str, source: str, n: int | None, expected: int
) -> None:
    """含/不含右端必须跟着原语言走：直接照抄成 `range(a, b)` 会整体偏一项。"""
    graph = to_graph(source, language=language)
    assert list(_run(graph, {"n": n} if n else {}).outputs.values()) == [expected]


def test_descending_loop_uses_a_negative_step() -> None:
    source = "int main() { int s = 0; for (int i = 3; i > 0; i--) { s += i; } printf(\"%d\", s); return 0; }"
    graph = to_graph(source, language="c")
    loop = next(node for node in graph.nodes if node.kind.value == "FOR")
    assert loop.params["range"] == "range(3, 0, -1)"
    assert list(_run(graph).outputs.values()) == [6]


# ---------------------------------------------------------------- 门面


def test_python_still_goes_through_ast() -> None:
    """加语言不能动 Python 那条路：它走 ``ast``，精确度最高。"""
    graph = to_graph("n = int(input())\nprint(n * 2)\n", language="python")
    assert list(_run(graph, {"n": 21}).outputs.values()) == [42]


def test_auto_mode_handles_python_too() -> None:
    graph = to_graph("total = 0\nfor i in range(1, 5):\n    total += i\nprint(total)\n")
    assert "$" not in graph.name  # 只是确认没崩
    assert list(_run(graph).outputs.values()) == [10]


def test_auto_mode_falls_back_to_python_when_nothing_looks_like_c() -> None:
    """一行式 Python（带分号、没有冒号块）既不像 Python 也不像 C。

    这种情况先按 Python 试一把：能读就用它的结果，别让用户白白去点下拉。
    """
    graph = to_graph("x = 5; print(x)\n")
    assert list(_run(graph).outputs.values()) == [5]


def test_auto_mode_asks_for_a_language_when_it_cannot_tell() -> None:
    """两边都读不懂时，报"请选语言"，而不是把别人的语法错误甩给用户。"""
    with pytest.raises(CodeReadError) as excinfo:
        to_graph("BEGIN {\n  do_something();\n}\n")
    assert "没能判断" in str(excinfo.value)
    assert "C" in str(excinfo.value)  # 提示里要列出支持哪些语言


def test_workflow_domain_is_still_refused() -> None:
    from ir import Domain

    with pytest.raises(CodeReadError):
        to_graph(SUM_PROGRAMS["c"], Domain.WORKFLOW, "c")


# ---------------------------------------------------------------- 边角与报错


def test_top_level_function_definition_is_skipped() -> None:
    """JS 脚本里先定义个函数、再写主流程：定义整段跳过，只画主流程。"""
    source = """
function helper(x) {
    return x * 2;
}
let total = 1 + 2;
console.log(total);
"""
    graph = to_graph(source, language="javascript")
    assert _kinds(graph) == ["START", "PROCESS", "OUTPUT", "END"]
    assert list(_run(graph).outputs.values()) == [3]


def test_printf_without_placeholder_prints_the_text() -> None:
    """`printf("done")` 没有任何占位：整句话就是一个输出。"""
    graph = to_graph('int main() { printf("done"); return 0; }', language="c")
    output = next(node for node in graph.nodes if node.kind.value == "OUTPUT")
    assert output.params["expr"] == '"done"'


def test_cout_with_two_values_is_rejected() -> None:
    source = "int main() { int a = 1; int b = 2; cout << a << b; return 0; }"
    with pytest.raises(CodeReadError) as excinfo:
        to_graph(source, language="cpp")
    assert "一行输出一个" in str(excinfo.value)


@pytest.mark.parametrize(
    ("step", "expected"),
    [
        ("i++", "range(1, 10)"),
        ("i += 2", "range(1, 10, 2)"),
        ("i = i + 3", "range(1, 10, 3)"),
    ],
)
def test_for_step_forms(step: str, expected: str) -> None:
    source = f"int main() {{ int s = 0; for (int i = 1; i < 10; {step}) {{ s += i; }} printf(\"%d\", s); return 0; }}"
    graph = to_graph(source, language="c")
    assert next(n for n in graph.nodes if n.kind.value == "FOR").params["range"] == expected


def test_for_condition_must_use_the_loop_variable() -> None:
    source = "int main() { int s = 0; for (int i = 1; s < 10; i++) { s += i; } return 0; }"
    with pytest.raises(CodeReadError) as excinfo:
        to_graph(source, language="c")
    assert "循环变量" in str(excinfo.value)


def test_cast_like_conversion_is_not_treated_as_input() -> None:
    """`int("5")` 不是读输入：把字面量误判成 INPUT 会让图上多一个假的输入框。"""
    graph = to_graph("int main() { int x = int(\"5\"); printf(\"%d\", x); return 0; }", language="c")
    assert "INPUT" not in _kinds(graph)


def test_prose_before_main_is_ignored() -> None:
    """`#include` / `using namespace` / `import` 这些行不该被当成语句。"""
    source = """
#include <stdio.h>
#include <stdlib.h>
int main() {
    int n = 3;
    printf("%d", n);
    return 0;
}
"""
    graph = to_graph(source, language="c")
    assert _kinds(graph) == ["START", "PROCESS", "OUTPUT", "END"]


# ---------------------------------------------------------------- 「我的代码没问题」

#: 用户真的会粘上来的那种程序：能编能跑，但一口气踩了四样超出子集的写法。
#: 第一版会停在第一个解析漏洞上，报「赋值语句 'arr = { 5, 3, 8, 1, 9' 超出支持范围」——
#: 用户看到这句话只能说"我的代码没问题啊"，因为这个报错根本指错了东西。
BUBBLE_SORT_C = r"""
#include <stdio.h>

void bubbleSort(int arr[], int n) {
    int i, j, temp;
    for (i = 0; i < n - 1; i++) {
        for (j = 0; j < n - 1 - i; j++) {
            if (arr[j] > arr[j + 1]) {
                temp = arr[j];
                arr[j] = arr[j + 1];
                arr[j + 1] = temp;
            }
        }
    }
}

int main() {
    int arr[5] = {5, 3, 8, 1, 9};
    int n = 5;
    bubbleSort(arr, n);
    for (int i = 0; i < n; i++) {
        printf("%d ", arr[i]);
    }
    printf("\n");
    return 0;
}
""".lstrip()


def test_dialect_reports_every_blocker_in_one_message() -> None:
    """一次列全，而不是改一行冒一行 —— 撞到第一处就抛等于让用户抽卡。"""
    with pytest.raises(CodeReadError) as excinfo:
        to_graph(BUBBLE_SORT_C, language="c")
    message = str(excinfo.value)

    # 第一句就得把责任划清：代码是对的，是图的表达能力不够
    assert "没有语法问题" in message
    # 三样超范围的写法都要在：函数不展开、下标赋值（两行合成一条）
    assert "自定义函数 bubbleSort" in message
    assert "下标赋值" in message
    assert "第 9 行" in message
    assert "第 10 行还有同类写法" in message
    # 调用发生在 main 里，得把那一行指出来，否则用户不知道是哪儿触发的
    assert "第 19 行的调用" in message


def test_a_whole_report_carries_no_single_line_number() -> None:
    """多行报错不能挂一个行号：界面会把行号拼在最前面，读起来就是"第 8 行：…… 第 12 行：……"。"""
    with pytest.raises(CodeReadError) as excinfo:
        to_graph(BUBBLE_SORT_C, language="c")
    assert excinfo.value.line is None


def test_array_initializer_that_the_parser_could_read_is_not_reported() -> None:
    """`int arr[5] = {…}` 是合法的 C，不该出现在"表达不了"的清单里。"""
    with pytest.raises(CodeReadError) as excinfo:
        to_graph(BUBBLE_SORT_C, language="c")
    assert "int arr[5]" not in str(excinfo.value)


def test_array_initializer_becomes_a_list_step_and_still_runs() -> None:
    """花括号初始化 → 列表字面量：读下标本来就支持，补上初始化才画得完整。"""
    source = 'int main() { int arr[3] = {1, 2, 3}; printf("%d", arr[1]); return 0; }'
    graph = to_graph(source, language="c")
    assign = next(n for n in graph.nodes if n.kind.value == "PROCESS")
    assert assign.params["assign"] == "arr = [1, 2, 3]"
    assert list(_run(graph).outputs.values()) == [2]


def test_comma_separated_declarators_are_two_variables() -> None:
    """`int a = 3, b = 1;` 是两个变量，不是"a 等于 3, b = 1"这种怪物表达式。"""
    source = "int main() { int a = 3, b = 1; a = b; printf(\"%d\", a); return 0; }"
    graph = to_graph(source, language="c")
    assert {"a", "b"} <= set(graph.variables)
    assert list(_run(graph).outputs.values()) == [1]


def test_declaration_with_a_size_is_not_mistaken_for_an_array_write() -> None:
    """`int a[3] = {…}` 长得像 `a[3] = …`，但它是在声明，不是在下标赋值。"""
    source = "int main() { int a[3] = {7, 8, 9}; printf(\"%d\", a[2]); return 0; }"
    graph = to_graph(source, language="c")
    assert list(_run(graph).outputs.values()) == [9]


def test_subscript_expression_glues_the_bracket() -> None:
    """`arr [0]` 在 Python 里虽然合法，但生成出来的代码不该长这样。"""
    source = 'int main() { int arr[3] = {1, 2, 3}; printf("%d", arr[0]); return 0; }'
    graph = to_graph(source, language="c")
    out = next(n for n in graph.nodes if n.kind.value == "OUTPUT")
    assert out.params["expr"] == "arr[0]"


def test_helper_that_is_never_called_stays_quiet() -> None:
    """没被调用的函数整段不进图，它里面写了 `break` 也不该拦着转换。"""
    source = """
void unused() {
    for (int i = 0; i < 3; i++) { break; }
}
int main() {
    int n = 1;
    printf("%d", n);
    return 0;
}
"""
    graph = to_graph(source, language="c")
    assert _kinds(graph) == ["START", "PROCESS", "OUTPUT", "END"]


def test_called_helper_with_unsupported_body_is_still_listed() -> None:
    """函数被调用 = 用户想画的就是它；它里面的写法也要一起告诉他，别等他搬进 main 再撞一次。"""
    source = """
void scale(int x) {
    x += 1;
    switch (x) { }
}
int main() {
    int n = 3;
    scale(n);
    return 0;
}
"""
    with pytest.raises(CodeReadError) as excinfo:
        to_graph(source, language="c")
    message = str(excinfo.value)
    assert "自定义函数 scale" in message
    assert "switch" in message
