"""从一张图出题，并用执行引擎当判题器。

## 为什么这件事只有这个项目能做

大多数教学产品的题库是**人工编好、答案写死**的。这里不是：题从**学生自己刚画的图**里长出来，
答案由**执行引擎**算出来，判分也由执行引擎做。所以：

- 题库不用维护——图变了，题跟着变；
- 答案不会错——答案是"跑出来的"，不是"背下来的"；
- 判分不看字符串——填空题交上来一个新条件，**把它塞回图里真跑一遍**，输出对得上才算对。

## 三种题（都由同一次执行派生，口径一致）

| 类型 | 问什么 | 答案从哪来 | 判分 |
|---|---|---|---|
| ``output`` | 给定输入，最后输出什么 | ``ExecutionResult.outputs`` | 数值/文本比对 |
| ``trace`` | 循环体执行了几次 | 事件流里循环头的访问次数 − 1 | 整数比对 |
| ``fill`` | 把挖掉的条件补回来 | 原图的条件表达式 | **把学生的条件塞回去真跑** |

``fill`` 是重点：写 ``i < n``、``i <= n - 1``、``n > i`` 都算对——只要在这个输入下跑出同样的结果。
字符串比对做不到这一点；而"语义判分"正是执行引擎免费提供的能力。

## 边界

- 只支持 flowchart：workflow 是任务编排，没有"输出值"这种东西（同 ``generate_tests`` 的口径）。
- 出题用的是 ``test_generator.generate_cases`` 的输入集合：边界值优先，不随机。
  演示要的是"每次一样"，不是"每次新鲜"。
- 判分只比**输出**，不比过程：学生写了个更绕但结果对的条件，算对。这符合"图是给人读的"定位。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from engines.errors import GenerationError
from engines.execution_engine import execute_graph
from engines.expression import validate_expression
from engines.test_generator import generate_cases
from ir import Domain, FlowGraph, Node, NodeKind

__all__ = ["Question", "Quiz", "QuizError", "Verdict", "build_quiz", "grade"]


class QuizError(GenerationError):
    """出不了题（域不支持 / 图跑不起来）。属于能力边界，界面原话展示。"""


@dataclass(frozen=True)
class Question:
    """一道题。``answer`` 是参考答案，判分前不展示（``fill`` 题就是原条件）。"""

    qid: str
    kind: str                      # output / trace / fill
    prompt: str
    inputs: dict[str, Any]
    answer: str
    node_id: str = ""              # fill 题挖空的是哪个节点
    hint: str = ""

    @property
    def kind_label(self) -> str:
        return {"output": "读结果", "trace": "数次数", "fill": "补条件"}.get(self.kind, self.kind)


@dataclass(frozen=True)
class Quiz:
    """一份卷子：固定三题（图里缺循环 / 判断时自动少出）。"""

    questions: tuple[Question, ...]
    note: str = ""

    def __len__(self) -> int:
        return len(self.questions)


@dataclass(frozen=True)
class Verdict:
    """判分结论。``detail`` 是给人看的依据，不是"对不对"三个字。"""

    ok: bool
    detail: str
    answer: str


# ---------------------------------------------------------------- 取值与比对


def _display(value: Any) -> str:
    """把值显示成人能抄的样子：整数不带小数点，布尔说人话，字符串不加引号。"""
    if isinstance(value, bool):
        return "真" if value else "假"
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    if isinstance(value, str):
        return value
    return repr(value) if isinstance(value, (list, dict, tuple)) else str(value)


def _same(given: str, expected: str) -> bool:
    """比较两个"人写出来的值"：先按数字比，再按词比（真/假/是/否）。"""
    left, right = given.strip(), expected.strip()
    if not left:
        return False
    try:
        return abs(float(left) - float(right)) < 1e-9
    except ValueError:
        pass
    words = {"true": "真", "false": "假", "yes": "真", "no": "假", "是": "真", "否": "假"}
    norm = lambda text: words.get(text.strip().lower(), text.strip().strip("'\""))  # noqa: E731
    return norm(left) == norm(right)


def _last_output(result: Any) -> Any:
    """最后一次输出的值（与"生成代码返回最后一个 OUTPUT"的语义对齐）。"""
    if not result.outputs:
        return None
    return next(reversed(result.outputs.values()))


def _outputs_signature(result: Any) -> str:
    """一次执行的输出，用于判定"两次运行结果一致"。

    没有 OUTPUT 框的图退化成"全部变量终值"：填空题仍然判得动，而不是拿空串一路放行。
    """
    if result.outputs:
        return "、".join(_display(v) for v in result.outputs.values())
    return "、".join(f"{k}={_display(v)}" for k, v in sorted(result.final_variables.items()))


# ---------------------------------------------------------------- 出题


def _inputs_text(inputs: dict[str, Any]) -> str:
    if not inputs:
        return "这张图没有输入"
    return "、".join(f"{name} = {value!r}" for name, value in inputs.items())


def _usable_cases(graph: FlowGraph) -> list[tuple[dict[str, Any], Any]]:
    """所有能跑成功的输入（去重、保持边界值集合的顺序）。"""
    try:
        cases = generate_cases(graph)
    except GenerationError as exc:
        # 出题的参照实现就是"从这张图生成的代码"，它跑不起来说明图本身有问题。
        # 对出题层来说这仍是"出不了题"，统一成 QuizError，别让调用方去认识 TestGenError。
        raise QuizError(f"这张图跑不出成功结果，出不了题——{exc}") from exc
    usable: list[tuple[dict[str, Any], Any]] = []
    seen: set[str] = set()
    for case in cases:
        key = repr(sorted(case.inputs.items()))
        if key in seen:
            continue
        seen.add(key)
        try:
            result = execute_graph(graph, case.inputs)
        except Exception:  # noqa: BLE001 - 某个输入跑挂了就换下一个，不放弃整份卷子
            continue
        if not result.success:
            continue
        usable.append((dict(case.inputs), result))
    if not usable:
        raise QuizError("这张图跑不出成功结果，出不了题——先把诊断里的错误修掉")
    return usable


def _pick_inputs(
    usable: list[tuple[dict[str, Any], Any]],
) -> tuple[tuple[dict[str, Any], Any], tuple[dict[str, Any], Any]]:
    """挑两个输入：``rich``（能把循环真跑起来的）与 ``plain``（另一档，出读结果题）。

    为什么不能直接用第一个：边界集合是 ``[0, 1, -1, 2, 5, 100]``，第一个是 ``0``。
    在 ``n = 0`` 上问"循环跑几次"答案恒为 0，"补条件"也恒能靠一个恒假条件蒙对 ——
    题目 semantically 成立、教学上毫无价值。所以要挑"步数适中"的那一档：
    太短没过程可看，太长（n=100 → 300 步）学生心算不动。
    """
    ranked = sorted(usable, key=lambda pair: pair[1].steps)
    moderate = [pair for pair in ranked if 8 <= pair[1].steps <= 80]
    rich = moderate[-1] if moderate else ranked[-1]
    middle = ranked[len(ranked) // 2]
    plain = middle if middle[0] != rich[0] else (ranked[0] if ranked[0][0] != rich[0] else rich)
    return rich, plain


def _first_loop(graph: FlowGraph) -> Node | None:
    return next((n for n in graph.nodes if n.kind in (NodeKind.WHILE, NodeKind.FOR)), None)


def _fill_target(graph: FlowGraph) -> Node | None:
    """挖空对象：优先"环里的判断"（最贴近学生真实错误），其次任意判断，最后循环头。"""
    conditions = [n for n in graph.nodes if n.kind is NodeKind.CONDITION]
    if conditions:
        loop_ids = {n.id for n in graph.nodes if n.kind in (NodeKind.WHILE, NodeKind.FOR)}
        body: set[str] = set()
        for loop in graph.nodes:
            if loop.id in loop_ids:
                body.update(e.to for e in graph.out_edges(loop.id))
        inside = [n for n in conditions if n.id in body]
        return (inside or conditions)[0]
    return _first_loop(graph)


def build_quiz(graph: FlowGraph, *, count: int = 3) -> Quiz:
    """出一份卷子。同一张图每次出的题完全一样（确定性优先，演示要可复现）。"""
    if graph.domain is not Domain.FLOWCHART:
        raise QuizError("出题只支持流程图：工作流是任务编排，没有「输出值」可以问")

    usable = _usable_cases(graph)
    rich, plain = _pick_inputs(usable)
    rich_inputs, rich_result = rich
    plain_inputs, plain_result = plain
    questions: list[Question] = []

    last = _last_output(rich_result)
    if last is not None:
        questions.append(
            Question(
                qid="q_output",
                kind="output",
                prompt=(
                    f"当 {_inputs_text(plain_inputs)} 时，这张图最后输出什么？（填值即可）"
                ),
                inputs=plain_inputs,
                answer=_display(_last_output(plain_result)),
                hint="从最后一个输出框往前看：它的值是谁算出来的。",
            )
        )

    loop = _first_loop(graph)
    if loop is not None:
        visits = sum(1 for e in rich_result.events if e.node_id == loop.id)
        cond = str(loop.params.get("expr") or loop.params.get("cond") or loop.params.get("iter") or "")
        questions.append(
            Question(
                qid="q_trace",
                kind="trace",
                prompt=(
                    f"当 {_inputs_text(rich_inputs)} 时，条件为 `{cond}` 的那个循环，"
                    "它的**循环体**执行了几次？"
                ),
                inputs=rich_inputs,
                answer=str(max(0, visits - 1)),
                node_id=loop.id,
                hint="循环头的最后一次判断是「不成立、要往出口走」，那一次不算执行。",
            )
        )

    target = _fill_target(graph)
    if target is not None and last is not None:
        expr = str(target.params.get("expr") or target.params.get("cond") or "")
        what = "判断" if target.kind is NodeKind.CONDITION else "循环"
        # 标签里常常直接写着条件本身（`i <= n ?`），照抄就等于把答案印在题干上
        name = target.label or target.id
        if expr and expr in name:
            name = target.id
        if expr:
            questions.append(
                Question(
                    qid="q_fill",
                    kind="fill",
                    prompt=(
                        f"把图里那个{what}（节点 `{name}`）的条件补回来："
                        f"在 {_inputs_text(rich_inputs)} 时要让它仍然输出 "
                        f"`{_display(last)}`。（只填条件本身）"
                    ),
                    inputs=rich_inputs,
                    answer=expr,
                    node_id=target.id,
                    hint="等价写法都算对——判分是把你的条件塞回图里真跑一遍。",
                )
            )

    if not questions:  # pragma: no cover - 只有"图里既没输出也没循环"才会走到
        raise QuizError("这张图既没有输出框也没有循环，出不了题")

    return Quiz(
        questions=tuple(questions[:count]),
        note=f"题目由这张图自动生成，答案是执行引擎跑出来的（输入：{_inputs_text(rich_inputs)}）",
    )


# ---------------------------------------------------------------- 判分


def _grade_fill(graph: FlowGraph, question: Question, text: str) -> Verdict:
    """填空题：把学生写的条件塞回图里执行，比输出。

    这是"语义判分"：``i < n`` / ``i <= n - 1`` / ``n > i`` 都能过，
    只要在这个输入下跑出与图一致的结果。
    """
    try:
        validate_expression(text)
    except Exception as exc:  # noqa: BLE001 - ExpressionError，原话给用户
        return Verdict(False, f"这不是引擎支持的表达式：{exc}", question.answer)

    variant = graph.model_copy(deep=True)
    target = next((n for n in variant.nodes if n.id == question.node_id), None)
    if target is None:
        return Verdict(False, "找不到被挖空的那个节点（图被改过了？）", question.answer)
    if "cond" in target.params and "expr" not in target.params:
        target.params["cond"] = text
    else:
        target.params["expr"] = text

    baseline = execute_graph(graph, question.inputs)
    try:
        trial = execute_graph(variant, question.inputs)
    except Exception as exc:  # noqa: BLE001 - 写了个会炸的条件也是"跑不通"
        return Verdict(False, f"这样写跑不下去：{exc}", question.answer)
    if not trial.success:
        return Verdict(False, f"这样写跑不通：{trial.error}", question.answer)

    want, got = _outputs_signature(baseline), _outputs_signature(trial)
    if got == want:
        return Verdict(
            True,
            f"跑通了：在 {_inputs_text(question.inputs)} 下输出 {got}，与图一致"
            f"（原条件 `{question.answer}`）",
            question.answer,
        )
    return Verdict(
        False,
        f"条件能跑，但结果不对：你的条件输出 {got or '（无输出）'}，图给的是 {want}",
        question.answer,
    )


def grade(graph: FlowGraph, question: Question, answer: str) -> Verdict:
    """判一道题。**永不抛**：答错、写崩、空着，都返回 ``ok=False`` 并说明依据。"""
    text = (answer or "").strip()
    if not text:
        return Verdict(False, "还没填答案。", question.answer)
    if question.kind == "fill":
        return _grade_fill(graph, question, text)
    if _same(text, question.answer):
        return Verdict(True, f"对：{question.answer}", question.answer)
    return Verdict(False, f"不对：你答的是 {text}，执行引擎算出的是 {question.answer}", question.answer)
