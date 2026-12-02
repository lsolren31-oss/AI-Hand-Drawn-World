
from __future__ import annotations


class EngineError(Exception):
    """执行引擎所有错误的基类。调用方可以只 catch 这一个。"""


class ExpressionError(EngineError, ValueError):
    """表达式求值错误，自带源码与列号，便于界面精确报错。"""

    def __init__(
        self,
        message: str,
        *,
        expression: str = "",
        offset: int | None = None,
    ) -> None:
        self.message = message
        self.expression = expression
        self.offset = offset
        super().__init__(self._render())

    def _render(self) -> str:
        """``表达式 'a + ' 第 5 列：语法错误（invalid syntax）`` 这样的可读文本。"""
        if not self.expression:
            return self.message
        if self.offset is None:
            return f"表达式 {self.expression!r}：{self.message}"
        return f"表达式 {self.expression!r} 第 {self.offset + 1} 列：{self.message}"


class AssignmentError(ExpressionError):
    """赋值语句不合规（与纯表达式错误区分，便于提示"该怎么写"）。"""


class InputError(EngineError, ValueError):
    """输入值无法转成声明的类型。"""


class NodeExecutionError(EngineError):
    """单个节点执行失败。消息里必须包含节点 id，否则界面上定位不到。"""


class MissingInputError(NodeExecutionError):
    """INPUT 节点既没拿到外部输入，也没有声明默认值。"""


class StepLimitExceeded(EngineError):
    """步数超限（大概率死循环）。消息里带最近访问路径，否则没法排查。"""


class GenerationError(EngineError):
    """代码 / 测试**生成**阶段的失败（不是执行失败）。

    典型场景：该 domain 尚未支持测试生成、生成的参照实现编译不过、期望值算不出来。
    与 ``NotImplementedError`` 的区别是语义，不是严重程度：

    - ``NotImplementedError`` = "后端还没跟上"，界面可以降级成演示数据；
    - ``GenerationError`` = "这件事本身做不到"，降级成演示数据就是**撒谎**，
      界面必须把原话展示给用户。
    """


class PendingApproval(EngineError):
    """HUMAN 节点需要人工确认，但本次执行没有拿到审批结果。

    A6 的降级策略：**不做挂起恢复**（进程内没有可靠的唤醒机制），
    而是把这次执行判为"未完成"，在 ``error`` 里带上节点 id 与提示语。
    C 可以在界面收集审批结果后带 ``approve_<节点id>=true`` 重跑。
    """

    def __init__(self, node_id: str, prompt: str) -> None:
        self.node_id = node_id
        self.prompt = prompt
        super().__init__(
            f"等待人工审批（节点 {node_id}）：{prompt or '<无提示>'}。"
            f'确认后请带输入 approve_{node_id}=true 重新执行'
        )


class ExecutionCancelled(EngineError):
    """用户主动中止（界面的「■ 停止」）。

    为什么要一个专门的类型、而不是让回调随便抛个 ``RuntimeError``：
    这条异常会**穿过**执行引擎和 ``MockAppService`` 的兜底逻辑。兜底那一层
    ``except Exception`` 会把任何异常都翻译成"演示结果"，于是"我点了停止"
    会变成"执行失败：Cancelled"—— 把用户的主动行为说成故障。
    有类型之后，兜底逻辑可以显式 ``except ExecutionCancelled: raise``。

    也不算 ``failed`` 事件：引擎不把它记成某一步失败，而是原样冒泡，
    由调用方记成"已取消"（见 ``interface/runner.py``）。
    """


__all__ = [
    "AssignmentError",
    "EngineError",
    "ExecutionCancelled",
    "ExpressionError",
    "GenerationError",
    "InputError",
    "MissingInputError",
    "NodeExecutionError",
    "PendingApproval",
    "StepLimitExceeded",
]
