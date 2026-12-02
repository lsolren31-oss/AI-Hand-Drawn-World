
from __future__ import annotations

import ast
from dataclasses import dataclass

from engines.code_generator import CodeGenError, _FlowchartEmitter, entry_inputs
from engines.code_targets import INDENT, PythonTarget, Target, get_target, split_assign
from inputs.code_build import CodeReadError
from inputs.code_reader import to_graph
from ir import Domain, FlowGraph

__all__ = ["LANGUAGES", "RoundTripResult", "algorithm_source", "check_roundtrip", "skeleton"]

LANGUAGES: tuple[str, ...] = ("python", "c", "cpp", "java", "javascript")

_NOP = "NOP"




def _norm_expr(text: str) -> str:
    """表达式归一化：能过 ``ast`` 就按标准形重排，过不了就只压空白。

    ``ast.unparse`` 顺手抹掉目标语言加的括号：C 目标把 ``total + i`` 渲染成
    ``(total + i)``，读回来再 unparse 又是 ``total + i`` —— 同一件事不该报不一致。
    """
    s = str(text).strip()
    if not s:
        return ""
    try:
        return ast.unparse(ast.parse(s, mode="eval"))
    except SyntaxError:
        return " ".join(s.split())


def _norm_stmt(text: str) -> str:
    """语句归一化：赋值拆成「左值 运算符 右值」，右值走表达式归一化。

    ``split_assign`` 对普通赋值返回空运算符，这里统一补成 ``=``，好与 ``+=`` 区分。
    """
    s = " ".join(str(text).split())
    if not s:
        return ""
    parts = split_assign(s)
    if parts is None:
        return s
    target, op, value = parts
    sign = f"{op}=" if op else "="
    return f"{target.strip()} {sign} {_norm_expr(value)}"




class _SkeletonTarget(Target):
    """把控制流渲染成语言中立的骨架行（没有语法，只有结构）。

    只实现 ``_FlowchartEmitter`` 会调用的那几个钩子；``wrap`` / ``snapshot`` 用不上。
    """

    key = "skeleton"
    name = "骨架"
    ext = ".skeleton"

    def stmt(self, code: str) -> str:
        return f"S {_norm_stmt(code)}"

    def empty_stmt(self) -> str:
        return _NOP

    def if_open(self, cond: str) -> str:
        return f"IF {_norm_expr(cond)}"

    def else_open(self) -> str:
        return "ELSE"

    def while_open(self, cond: str) -> str:
        return f"WHILE {_norm_expr(cond)}"

    def for_open(self, var: str, spec: str) -> str:
        return f"FOR {var.strip()} IN {_norm_expr(spec)}"

    def close_block(self) -> str | None:
        return "}"

    def loop_exit_return(self) -> str:
        return "RET"

    def output(self, expr: str, kinds: dict[str, str]) -> list[str]:
        return [f"OUT {_norm_expr(expr)}"]

    def snapshot(self, name: str, kinds: dict[str, str]) -> list[str]:
        return []

    def wrap(self, body: list[str], *, graph: object, input_vars: list[str]) -> str:
        return "\n".join(body)


def skeleton(graph: FlowGraph) -> tuple[str, ...]:
    """图的骨架（控制流 + 语句序列），语言中立、与节点 id 无关。

    INPUT 不参与：它由函数签名承载、不落进算法段；入参契约由 ``entry_inputs`` 单独比。
    空块占位（``NOP``）在返回前去掉——``pass`` 有没有被读回来，不是结构差异。
    """
    emitter = _FlowchartEmitter(graph, _SkeletonTarget())
    emitter.emit_body(0)
    return tuple(line for line in emitter.lines if line.strip() and line.strip() != _NOP)




class _ReparsePython(PythonTarget):
    """Python 的"可反解析"形态：输出直出，不经过 ``_result`` 记账。

    ``PythonTarget.output`` 是 ``_result = expr`` + ``print(_result)``，为的是 ``return``
    语义；但读入器明确拒绝下划线开头的标识符（"引擎内部命名空间"），所以反解析这一侧
    关掉记账。被换掉的只是两条记账语句，控制流一个字都不变；带 ``_result`` 的真实文件
    由 ``tests/test_codegen_cli.py`` 用真跑一遍覆盖。
    """

    def output(self, expr: str, kinds: dict[str, str]) -> list[str]:
        return [f"print({expr})"]


_WRAPPERS: dict[str, tuple[str, str, str]] = {
    "python": ("def main():\n", "", INDENT),
    "c": ("int main(void) {\n", "\n}", ""),
    "cpp": ("int main() {\n", "\n}", ""),
    "java": ("public class RoundTrip { public static void main(String[] args) {\n", "\n}\n}", ""),
    "javascript": ("function main() {\n", "\n}", ""),
}


def algorithm_source(graph: FlowGraph, language: str = "python") -> str:
    """只发射算法段（不含文件头、命令行解析、变量声明），包成可解析的最小程序。

    刻意不含外层壳里的输入处理：那是**包装**，不是图的一部分（图里没有"解析 argv"
    这个节点）。外壳本身由 ``test_codegen_cli`` 真跑覆盖。

    非 flowchart 域直接拒绝：workflow 生成的是调度脚本，内嵌 IR payload 与执行器
    import，反解析没有意义。
    """
    target = get_target(language)
    key = target.key
    if graph.domain is not Domain.FLOWCHART:
        raise CodeGenError("往返一致性门禁只适用于流程图；workflow 生成物是调度脚本，不是算法")
    if key not in _WRAPPERS:
        raise CodeGenError(f"{target.name} 没有往返通道：反解析只认 {', '.join(LANGUAGES)}")
    emit_target = _ReparsePython() if key == "python" else target
    emitter = _FlowchartEmitter(graph, emit_target)
    emitter.emit_body(0)
    pre, post, pad = _WRAPPERS[key]
    body = "\n".join(pad + line if line else "" for line in emitter.lines)
    return pre + body + post




@dataclass(frozen=True)
class Diff:
    """一处骨架不一致。``line`` 是骨架行号（从小到大即执行顺序）。"""

    line: int
    expected: str
    actual: str

    def describe(self) -> str:
        if self.line == 0:
            return f"入参契约：图里是 {self.expected}，读回来是 {self.actual}"
        if not self.actual:
            return f"第 {self.line} 行：代码里少了 `{self.expected}`（生成时丢了这一步）"
        if not self.expected:
            return f"第 {self.line} 行：代码里多出 `{self.actual}`（读回来多了一步）"
        return f"第 {self.line} 行：图里是 `{self.expected}`，读回来是 `{self.actual}`"


@dataclass(frozen=True)
class RoundTripResult:
    """一次往返的结论。``status`` 三态：pass / fail / skipped。

    ``skip_kind`` 只在 ``skipped`` 时有值，区分两种完全不同的原因：

    - ``generate``：目标语言根本发不出这段代码（如 C 没有动态容器，边界 #35）；
    - ``parse``：代码发出来了，但反解析通道的子集读不了（如 C 的 ``?:``）。
    """

    language: str
    status: str
    diffs: tuple[Diff, ...] = ()
    skip_reason: str = ""
    skip_kind: str = ""
    inputs: tuple[str, ...] = ()
    lines: int = 0
    skeleton: tuple[str, ...] = ()

    @property
    def ok(self) -> bool:
        """通过（含"按已知原因跳过"）——门禁是否该判红。"""
        return self.status in {"pass", "skipped"}

    @property
    def verified(self) -> bool:
        """真的比过（不是跳过）。报告里要把"验过"和"跳过"分开说。"""
        return self.status == "pass"

    @property
    def skip_label(self) -> str:
        """跳过的短标签：去掉前缀与具体行号，好让同类原因聚成一行统计。

        完整原因留在 ``skip_reason``（JSON、测试白名单都按它判），这里只管显示。
        """
        text = self.skip_reason
        if self.skip_kind == "parse":
            text = text.rsplit("：", 1)[-1]
        elif "：" in text:
            text = text.split("：", 1)[-1]
        text = text.strip()
        return text if len(text) <= 56 else text[:55] + "…"

    @property
    def detail(self) -> str:
        """一行细节：通过给规模，跳过给原因，不一致给第一处差异。"""
        if self.status == "pass":
            return f"骨架 {self.lines} 行 · 入参 {self._inputs_text()}"
        if self.status == "skipped":
            return self.skip_label
        return self.diffs[0].describe() if self.diffs else "结构不一致"

    def summary(self) -> str:
        """一句话结论，给 CLI 与测试失败信息用。"""
        if self.status == "pass":
            return f"{self.language}: 通过（骨架 {self.lines} 行，入参 {self._inputs_text()}）"
        if self.status == "skipped":
            return f"{self.language}: 跳过 —— {self.skip_reason}"
        head = f"{self.language}: 不一致（{len(self.diffs)} 处）"
        return head + "；" + self.diffs[0].describe() if self.diffs else head

    def _inputs_text(self) -> str:
        return ", ".join(self.inputs) if self.inputs else "无"


def _diff(expected: tuple[str, ...], actual: tuple[str, ...]) -> tuple[Diff, ...]:
    """逐行比对，最多留 5 处。

    不做 LCS/对齐：骨架行是按执行顺序展开的，多一行/少一行之后的整体位移本身就是
    最该看的信号（"从这一步开始就分叉了"），对齐反而把问题摊平。
    """
    out: list[Diff] = []
    for index in range(max(len(expected), len(actual))):
        want = expected[index] if index < len(expected) else ""
        got = actual[index] if index < len(actual) else ""
        if want != got:
            out.append(Diff(line=index + 1, expected=want, actual=got))
            if len(out) >= 5:
                break
    return tuple(out)


def check_roundtrip(graph: FlowGraph, language: str = "python") -> RoundTripResult:
    """跑一次往返：图 → 代码 → 图'，比骨架与入参契约。

    - ``fail``：读回来了，但结构与原图不一致（``diffs`` 指出第几行开始分叉）；
    - ``skipped``：反解析通道读不了生成物（``skip_reason`` 说明读不了的原因）。
      调用方必须显式接受跳过，别让它悄悄变成"通过"。
    """
    target = get_target(language)
    want = skeleton(graph)
    try:
        source = algorithm_source(graph, language)
    except CodeGenError as exc:
        return RoundTripResult(
            language=target.key,
            status="skipped",
            skip_reason=str(exc),
            skip_kind="generate",
            lines=len(want),
            skeleton=want,
        )

    try:
        rebuilt = to_graph(source, language=target.key)
    except CodeReadError as exc:
        reason = " ".join(str(exc).split())
        return RoundTripResult(
            language=target.key,
            status="skipped",
            skip_reason=f"反解析读不了生成物：{reason}",
            skip_kind="parse",
            lines=len(want),
            skeleton=want,
        )

    got = skeleton(rebuilt)
    inputs_from = tuple(entry_inputs(graph))
    inputs_back = tuple(entry_inputs(rebuilt))
    diffs: list[Diff] = []
    if inputs_from != inputs_back:
        # 入参契约排最前：它是"这张图还要不要外部输入"级别的差异，比第几行写错更根本
        diffs.append(
            Diff(
                line=0,
                expected=", ".join(inputs_from) or "无",
                actual=", ".join(inputs_back) or "无",
            )
        )
    diffs.extend(_diff(want, got))
    return RoundTripResult(
        language=target.key,
        status="fail" if diffs else "pass",
        diffs=tuple(diffs),
        inputs=inputs_from,
        lines=len(want),
        skeleton=want,
    )
