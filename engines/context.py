"""执行上下文（A4）—— handler 与解释器之间的变量环境。

实现 ``ir/registry.ExecutionContext`` 协议（结构型，不继承），handler 只依赖
``variables`` / ``inputs`` / ``assign()`` / ``evaluate()`` 这四个成员。

## 变量环境怎么来的

``FlowGraph.variables`` 是**声明式**的（D1 冻结）：

```json
{"n": {"type": "int", "default": 0}}
```

也兼容直接写字面量（``{"n": 0}``），因为手写 JSON / C 的画布可能更愿意写短的。
`build_initial_variables()` 的优先级：

1. 外部传入的 ``inputs``（会按声明类型转换）；
2. 声明里的 ``default``；
3. 都没有 → 变量暂时不存在，等 INPUT 节点去要（要不到就报"缺少输入 X"）。

**不允许静默补 None**：缺输入属于用户数据问题，必须报错并指出变量名，
否则界面会显示一堆 ``None`` 让人无从下手。

## 内部保留键

FOR 循环的迭代状态需要跨节点保存（回到循环头时继续下一轮），放在
``variables`` 里以 ``__s2w_`` 开头，例如 ``__s2w_for_loop1``。
这样做的原因：handler 只拿得到协议里的四个成员，没有别的存放位置；
好处是天然随执行上下文一起销毁。

用户变量名禁止下划线开头（表达式求值器会拒绝），因此不会撞键。
生成事件快照时用 `StateContext.snapshot()` 过滤掉这些内部键，
C 的变量表格里不会出现它们。
"""

from __future__ import annotations

import copy
from collections.abc import Mapping
from typing import Any, Final

from engines.errors import InputError
from engines.expression import evaluate, run_assignment
from ir.flow_ir import FlowGraph

#: 内部变量前缀（迭代状态等）。用户变量名不允许下划线开头，故不会冲突。
INTERNAL_PREFIX: Final = "__s2w_"

#: 声明里的"没有 default"哨兵（不能用 None，None 可能是合法默认值）
_MISSING: Final = object()

_INT_TYPES: Final = {"int", "integer", "long"}
_FLOAT_TYPES: Final = {"float", "double", "number", "decimal"}
_STR_TYPES: Final = {"str", "string", "text"}
_BOOL_TYPES: Final = {"bool", "boolean"}
_LIST_TYPES: Final = {"list", "array", "tuple"}
_DICT_TYPES: Final = {"dict", "object", "map"}

_TRUE_WORDS: Final = {"1", "true", "yes", "y", "on", "是", "真"}
_FALSE_WORDS: Final = {"0", "false", "no", "n", "off", "否", "假"}


class StateContext:
    """一次执行对应的变量环境。实现 ``ir.registry.ExecutionContext``。

    生命周期与 ``ProgramInterpreter.run()`` 一致：一次执行一个实例，
    跑完由 ``ExecutionResult`` 带走 ``outputs`` 与变量快照。
    """

    def __init__(
        self,
        graph: FlowGraph,
        inputs: Mapping[str, Any] | None = None,
        *,
        subflows: Mapping[str, FlowGraph] | None = None,
        depth: int = 0,
    ) -> None:
        self.graph = graph
        raw_inputs: dict[str, Any] = dict(inputs or {})
        #: 变量环境（可读写；内部键以 ``__s2w_`` 开头）
        self.variables: dict[str, Any] = build_initial_variables(graph, raw_inputs)
        #: 外部输入，**与 variables 同源**（已按声明类型转换）。
        #: 不能直接存原始值：界面传来的 ``"3"`` 若原样落进变量环境，
        #: `i <= n` 这类比较会立刻抛"int 与 str 不可比"。
        self.inputs: dict[str, Any] = {
            name: self.variables[name] for name in raw_inputs if name in self.variables
        }
        #: OUTPUT 节点产出，键为节点 id 或 ``params["var"]``
        self.outputs: dict[str, Any] = {}
        #: 可调用的子图（SUBFLOW 节点按名字取，见 engines/subflow.py）
        self.subflows: dict[str, FlowGraph] = dict(subflows or {})
        #: 子流程嵌套深度（0 = 顶层）
        self.depth: int = depth

    # ---------- 协议要求 ----------
    def assign(self, statement: str) -> dict[str, Any]:
        """执行赋值语句，返回本次更新的变量（不合规抛 `AssignmentError`）。"""
        return run_assignment(statement, self.variables)

    def evaluate(self, expression: str) -> Any:
        """求值表达式（变量未定义 / 语法错都会抛 `ExpressionError`）。"""
        return evaluate(expression, self.variables)

    # ---------- 便利方法（解释器用，不属于协议） ----------
    def snapshot(self) -> dict[str, Any]:
        """变量快照：深拷贝 + 过滤内部键。

        **必须深拷贝**：否则每条事件共享同一个 dict，C 回放时看到的全是最终值。
        不可拷贝的对象降级为 ``repr`` 字符串，宁可显示不精确也不让执行崩掉。
        """
        result: dict[str, Any] = {}
        for name, value in self.variables.items():
            if name.startswith(INTERNAL_PREFIX):
                continue
            try:
                result[name] = copy.deepcopy(value)
            except Exception:  # noqa: BLE001 - 深拷贝失败不该拖垮执行
                result[name] = repr(value)
        return result

    def declared_names(self) -> list[str]:
        """图里声明过的变量名（A8 静态校验"变量是否声明"用）。"""
        return [name for name in self.graph.variables if not name.startswith(INTERNAL_PREFIX)]

    def __repr__(self) -> str:  # pragma: no cover - 仅调试用
        return f"StateContext(variables={self.snapshot()!r})"


# ==================== 初始变量环境 ====================


def build_initial_variables(
    graph: FlowGraph, inputs: Mapping[str, Any] | None = None
) -> dict[str, Any]:
    """按声明 + 外部输入构建初始变量环境（见模块 docstring 的优先级）。"""
    remaining = dict(inputs or {})
    result: dict[str, Any] = {}

    for name, spec in graph.variables.items():
        type_name, default = _split_declaration(name, spec)
        if name in remaining:
            result[name] = _coerce(name, remaining.pop(name), type_name, source="外部输入")
        elif default is not _MISSING:
            result[name] = _coerce(name, default, type_name, source="声明默认值")
        # 没有输入也没有默认值：先不放进环境，交给 INPUT 节点报"缺少输入"

    # 未声明的输入照收：演示时 `--input n=7` 不该因为忘了声明就失败
    for name, value in remaining.items():
        result[name] = _coerce(name, value, None, source="外部输入")

    return result


def _split_declaration(name: str, spec: Any) -> tuple[str | None, Any]:
    """拆出 (类型名, 默认值)。兼容声明式字典与直接写字面量两种写法。"""
    if isinstance(spec, dict) and ("type" in spec or "default" in spec):
        type_name = spec.get("type")
        if type_name is not None and not isinstance(type_name, str):
            raise InputError(
                f"变量 {name!r} 声明的 type 必须是字符串，当前为 {type(type_name).__name__}"
            )
        default = spec["default"] if "default" in spec else _MISSING
        return (type_name.lower() if type_name else None, default)
    return (None, spec)


def _coerce(name: str, value: Any, type_name: str | None, *, source: str) -> Any:
    """按声明的类型转换值；无法转换时抛 `InputError`（消息里带变量名与来源）。"""
    if type_name is None:
        return value

    try:
        if type_name in _INT_TYPES:
            return _to_int(value)
        if type_name in _FLOAT_TYPES:
            return float(value)
        if type_name in _STR_TYPES:
            return value if isinstance(value, str) else str(value)
        if type_name in _BOOL_TYPES:
            return _to_bool(value)
        if type_name in _LIST_TYPES:
            return _to_list(value)
        if type_name in _DICT_TYPES:
            return dict(value)
    except (TypeError, ValueError) as exc:
        raise InputError(
            f"{source} {name!r} 无法转成 {type_name}：{value!r}（{type(exc).__name__}: {exc}）"
        ) from None

    # 未知类型名：不阻断执行（B 可能写 "int32" 之类），原样保留
    return value


def _to_int(value: Any) -> int:
    if isinstance(value, bool):
        return int(value)
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        if not value.is_integer():
            raise ValueError("有小数部分，转 int 会丢精度")
        return int(value)
    if isinstance(value, str):
        return int(value.strip(), 10)
    raise TypeError(f"{type(value).__name__} 不能转 int")


def _to_bool(value: Any) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, int | float):
        return bool(value)
    if isinstance(value, str):
        text = value.strip().lower()
        if text in _TRUE_WORDS:
            return True
        if text in _FALSE_WORDS:
            return False
        raise ValueError(f"无法识别的布尔文本 {value!r}")
    raise TypeError(f"{type(value).__name__} 不能转 bool")


def _to_list(value: Any) -> list[Any]:
    if isinstance(value, str):
        raise TypeError("字符串不会自动拆成字符列表，请先在表达式里用 list(...) 或分号分隔")
    return list(value)


__all__ = ["INTERNAL_PREFIX", "StateContext", "build_initial_variables"]
