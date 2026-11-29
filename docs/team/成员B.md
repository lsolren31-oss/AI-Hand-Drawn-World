# 成员 B 角色说明书 —— AI 与生成

> 适用：成员 B（AI 与生成负责人）｜ 版本：v1.0（2026-11-17）
> 配套必读：仓库根目录 `README.md` 的「IR v1.0 冻结契约」、同目录 `BACKLOG.md`、`ir/flow_graph.schema.json`
> 本文件是**独立可读**的：只拿到这一份也能开工；也是给 AI 助手的最完整上下文。

---

## 1. 你的角色

**一句话**：所有「输入 → IR」和「IR → 代码 / 测试」的转换，都归你。

你**不做**的事：不改 IR 字段、不写解释器和调度器（A 的活）、不写界面（C 的活）。

**技术难点在你这里，但风险最低**：IR 于 D1 已冻结，你不必等任何人，现在就能独立开发；
只有 `services.py` 的接线（A9）需要 A 做，所以你写完的适配器先自己用 `to_graph()` 直接验证。

---

## 2. 你负责的文件（只能改这些）

| 文件 / 目录 | 内容 | 交付日 |
|---|---|---|
| `llm/client.py` | LLM 客户端封装：超时、重试、日志、JSON 输出 | D2（今日补 D1） |
| `llm/schema.py` | 加载 `ir/flow_graph.schema.json`，做结构化输出约束 | D2 |
| `llm/prompts/` | few-shot 样例（≥5 条中文） | D2 |
| `inputs/text_adapter.py` | 文字 → IR（flowchart + workflow 两个 domain） | D3 |
| `engines/code_generator.py` | IR → 可运行 Python 代码 | D5 / D6 |
| `engines/test_generator.py` | 边界值用例生成 + 跑验证 → `TestReport` | D7 |
| `inputs/image_processor.py` | 灰度、去噪、透视矫正 | D8 |
| `inputs/shape_detector.py` | 5 类图形分类（≥80% 准确率） | D8 |
| `inputs/text_recognizer.py` | PaddleOCR 接入 | D9 |
| `inputs/edge_detector.py` | 先节点后连线，输出 edges | D10 |
| `inputs/sketch_adapter.py` | 整图 → FlowGraph | D10 |
| `tests/test_parser.py` | 你的单测 | 随代码 |

**禁止**：修改 `ir/*`、`engines/execution_engine.py`、`engines/workflow_scheduler.py`、
`engines/logic_validator.py`、`engines/types.py`、`services.py`、`interface/*`。
需要改这些文件时，在群里找对应负责人。

---

## 3. 你必须遵守的接口契约（已冻结，不得变更）

### 3.1 你对外提供的四个函数签名

```python
# inputs/text_adapter.py
def to_graph(text: str, domain: Domain) -> FlowGraph: ...

# inputs/sketch_adapter.py
def to_graph(image_bytes: bytes, domain: Domain) -> FlowGraph: ...

# engines/code_generator.py
def generate(graph: FlowGraph) -> str: ...

# engines/test_generator.py
def generate_cases(graph: FlowGraph) -> list[TestCase]: ...
def run_and_verify(graph: FlowGraph, executor) -> TestReport: ...
```

`executor` 是一个**已构造好的可调用对象**（实际入口是 `engines.dispatch.run_graph(graph, inputs)`，
等价于 `services.AppService.execute`；**仓库中不存在 `Executor` 类**，不要按类名 import），
你不要依赖它的内部结构，只按 `executor.run(graph, inputs) -> ExecutionResult` 调用即可。
`engines/test_generator.py` 的 `DispatchExecutor` 就是这层适配的标准写法，生成代码请照抄它。

### 3.2 IR 数据形状（唯一真相来源：`ir/flow_ir.py`）

```python
FlowGraph:
  schema_version: "1.0"
  domain: "flowchart" | "workflow"
  name: str
  nodes: list[Node]
  edges: list[Edge]
  variables: dict          # 声明式：{"n": {"type": "int", "default": 0}}
  provenance: Provenance   # source: text|sketch|canvas|manual; confidence: 0~1; needs_review: bool

Node: id, kind, label, params, position{x,y}, retry, timeout, inputs, outputs
Edge: from, to, label, type, join_key      # ⚠️ JSON 里是 "from"，内部字段是 from_
```

完整样例直接看 `tests/fixtures/ir/odd_even.flow.json` 和 `sum_to_n.flow.json`，
**照着这两个的写法生成，不要自己发明结构**。

### 3.3 节点必填参数（LLM 输出必须命中，否则结构校验 S008 直接报错）

| 节点类型 | 必填参数（`|` = 任选其一） | 说明 |
|---|---|---|
| `START` / `END` / `PARALLEL` / `JOIN` / `TRY` | 无 | — |
| `INPUT` | `var` / `name` | 变量名，如 `{"var": "n"}` |
| `OUTPUT` | `expr` / `value` | 输出表达式，如 `{"expr": "total"}` |
| `PROCESS` | `assign` / `expr` / `code` | 赋值语句，如 `{"assign": "total = total + i"}` |
| `CONDITION` | `expr` / `cond` | 布尔表达式，如 `{"expr": "n % 2 == 0"}` |
| `WHILE` | `expr` / `cond` | 循环条件 |
| `FOR` | `var` **+** `iter` / `range` | 两个都要：`{"var": "i", "iter": "range(1, n+1)"}` |
| `TOOL_CALL` | `tool` / `url` | 工作流用；结果接线写在**节点的 `outputs`**（见下） |
| `HUMAN` | `prompt` / `message` | 工作流用 |
| `SUBFLOW` | `ref` / `flow_id` | 工作流用 |
| `WAIT` | `seconds` / `ms` | 工作流用 |

**分支节点（CONDITION / WHILE / FOR）必须恰好两条出边**，且 `label` 只能是 `"True"` / `"False"`，
边的 `type` 必须是 `"conditional"`。这是 S009，不满足直接校验失败。

**domain 兼容性（S007）**：`flowchart` 不允许 `TOOL_CALL / SUBFLOW / PARALLEL / JOIN / HUMAN / WAIT / TRY`；
`workflow` 不允许 `WHILE / FOR`（工作流是 DAG）。

**结果接线（`Node.outputs`，IR v1.0 已有字段）**：`TOOL_CALL` / `SUBFLOW` / `WAIT` / `HUMAN` 的返回值
默认只进事件流，`CONDITION` 读不到。要判断接口状态，在节点上写
`"outputs": {"status": "status"}`（键 = 变量名，值 = 结果里的取值路径，空串 = 整体，`data.id` 可下钻），
变量须先在 `variables` 声明，否则运行期直接报错。**工具失败不会走 `CONDITION` 的 False 边**，
会把整图中止；兜底要用 `TRY` 包住，补偿边写 `"type": "error"`（`inputs/text_templates.py` 的
`_http_workflow` 就是标准范式，可直接照抄）。

### 3.4 校验与修复循环（这是你最高频使用的 API）

```python
from ir import diagnose_payload, parse_graph, load_graph, export_json_schema

# ① 拿到模型输出后：不要直接 FlowGraph.model_validate，先用软诊断拿错误列表
errors = diagnose_payload(raw_dict)        # 永不抛异常，返回 list[str]
if errors:
    # 把 errors 拼进下一轮 prompt，让模型自己修，最多重试 1 次（B3 验收要求）
    ...

# ② 通过了才构造对象
graph = parse_graph(raw_dict)              # 严格：字段 + 结构全查

# ③ 发给 A 之前，务必确认序列化正确
graph.to_dict()["edges"][0]["from"]        # 必须是 "from"，不是 "from_"
```

错误信息自带编码，可直接给用户看：

```
[S009] 分支节点 cond(CONDITION) 必须恰好有两条出边且 label 分别为 True/False；当前出边：end(True)
[字段] edges.2.label: 条件边 a->b 的 label 必须是 'True'/'False'，当前为 '是'
```

---

## 4. 交付物与验收标准

### 4.1 `llm/client.py`（D2）

| 要求 | 说明 |
|---|---|
| 配置来源 | `from config import get_settings`，**不要读 os.environ 硬编码** |
| 必用字段 | `llm_api_key`、`llm_base_url`、`llm_model`、`llm_timeout`、`llm_max_retries` |
| 能力 | `chat(messages) -> str`、`chat_json(messages, schema) -> dict` |
| 约束 | 统一超时；失败按 `llm_max_retries` 重试；每次调用记日志（模型、耗时、token 若有） |
| 异常 | 定义明确异常类型（如 `LLMError`），不要把 requests/openai 的原始异常直接漏给上层 |
| 无 key 行为 | `settings.llm_ready` 为 False 时立刻抛清晰错误，**不要在 import 期就崩** |

**验收**：无 key 时 `python -c "from llm.client import LLMClient"` 不报错；
有 key 时一句 `"用一句话解释什么是流程图"` 能返回文本。

### 4.2 `llm/schema.py` + `llm/prompts/`（D2）

- `ir/flow_graph.schema.json` **已经生成好了**，直接加载，**不要手写 schema**：
  ```python
  from ir import export_json_schema
  schema = export_json_schema()      # 或读 ir/flow_graph.schema.json
  ```
- few-shot ≥ 5 条，覆盖：顺序、判断、循环、工作流并行汇合、中文变量名。
- prompt 里必须显式交代三件事：边的键名是 `from`；分支 label 只能 `True`/`False`；
  `variables` 用声明式。

**验收**：把 schema 交给模型做 structured output，模型能稳定输出可被 `parse_graph` 接受的 JSON。

### 4.3 `inputs/text_adapter.py`（D3，最优先）

```python
def to_graph(text: str, domain: Domain) -> FlowGraph
```

| 要求 | 说明 |
|---|---|
| 返回值 | 必须是**通过严格校验**的 `FlowGraph`（内部先 `diagnose_payload` 再 `parse_graph`） |
| provenance | `source="text"`、`confidence` 用模型自评或固定 0.8、`needs_review=False` |
| 失败策略 | 诊断有错 → 把错误回喂模型重试 **1 次**；仍失败 → 抛你定义的 `TextAdapterError`，message 带最后一次错误列表 |
| domain 差异 | `flowchart` 产出算法图；`workflow` 产出编排图（可含 `TOOL_CALL` / `PARALLEL` / `JOIN`） |
| 中文 | 用户的描述是中文，节点 `label` 保留中文，变量名建议用 ASCII |

**验收（B3）**：准备 10 条中文描述（奇偶判断、求和、求最大值、字符串反转、成绩分级、
闰年判断、素数判断、水仙花数、冒泡思路、HTTP→条件→并行→汇合的工作流），
每条都能产出合法 IR，且 `python -m ir --check` 能通过你存下来的 JSON。

### 4.4 `engines/code_generator.py`（D5 / D6）

```python
def generate(graph: FlowGraph) -> str
```

| domain | 期望产物 | 验收 |
|---|---|---|
| `flowchart` | 一份完整可运行的 `.py`：含 `def solve(...)` 或顶层脚本 + 变量初始化 | 用 `tests/fixtures/ir/odd_even.flow.json` 生成的代码，`python 生成文件.py` 能跑出正确结果 |
| `workflow` | 编排脚本，调用受控执行器（不是裸业务逻辑），体现并行/汇合/重试 | 结构正确、能 import；不要求在本地真跑通所有工具 |

生成代码要求：**带类型注解与 docstring**（协作规范），不要生成 `eval` 到处飞的代码；
变量声明取自 `graph.variables`，`INPUT` 节点作为函数参数，`OUTPUT` 节点作为 `print` 或 return。

### 4.5 `engines/test_generator.py`（D7）

```python
def generate_cases(graph: FlowGraph) -> list[TestCase]   # TestCase(inputs, expected, purpose)
def run_and_verify(graph: FlowGraph, executor) -> TestReport
```

- 用例来源：从 `INPUT` 节点与 `CONDITION` 表达式推导边界值（最小值、0、负数、边界 ±1、典型值）。
- `TestReport(total, passed, failed, details)`，`details` 每行至少含 `{"case": ..., "actual": ..., "ok": bool}`。
- **验收（B7）**：对 `sum_to_n` 用 n=0/1/5/100 生成用例并跑出报告，`failed` 为 0；
  故意把 expected 改错时能正确报 failed。

### 4.6 手绘链路（D8–D10，次优先）

| 文件 | 要求 | 验收（规范样本） |
|---|---|---|
| `image_processor.py` | 灰度、去噪、自适应二值化、透视矫正 | 处理前后肉眼可辨、无畸变 |
| `shape_detector.py` | 矩形/菱形/圆角矩形/平行四边形/箭头 5 类 | 准确率 ≥ 80% |
| `text_recognizer.py` | PaddleOCR（`requirements-cv.txt` 里的版本，numpy<2） | 节点内文字可提取 |
| `edge_detector.py` | 先节点后连线 | 输出 `Edge` 列表且端点合法 |
| `sketch_adapter.py` | 整图 → `FlowGraph` | `provenance.source="sketch"`、`needs_review=True` |

**重要**：手绘结果**允许不完美**，因为 `needs_review=True` 会走 C 的人工校正页。
你的目标是"识别出大致结构 + 文字"，不是 100% 准确。

**但有一条底线**：宁可报错，也不许吐出一张"看起来能跑"的错图。A 在 26 例畸变压测里
修过这几处，改你的文件时不要退回去：

| 位置 | 曾经的写法 | 为什么不行 |
|---|---|---|
| `shape_detector._reading_order` | `sort(key=round(y/40))` 固定分桶 | 1200px 宽的一行倾斜 3° 纵向就跨 63px，被拆成两桶，节点顺序全乱 |
| `edge_detector` 方向兜底 | 比较 `(y, x)` 取"上/左"为起点 | 整行倾斜时 y 随 x 单调变化，兜底会把**整行箭头**判反 |
| `edge_detector` 去重 | 只按有序对 `(from, to)` 去重 | 同一根线被切成两段时会留下 a→b 与 b→a 双向边，后续无从修复 |
| `sketch_adapter` 方向纠正 | 贪心翻单条边 | 存在"必须同时翻两条才自洽"的僵局，也会为消掉末端违规把对的边翻反 |
| `image_processor.denoise` | 无条件 `medianBlur(3)` | 3×3 中值把 1px 细线整条洗掉，一个形状都认不出 |
| `code_generator` 展开 | 只挡循环头，不挡普通环 | 非法环上 `while` 无限迭代，**进程永久卡死**（现在抛 `CodeGenError`） |

回归用例：`tests/test_sketch_robustness.py`（需 `.venv-cv`）；压测入口 `logs/run_matrix.py`。

---

## 5. 排期（你的部分，摘自 BACKLOG）

| 天 | 任务 | 必须可提交的产出 |
|---|---|---|
| D2（今日） | B1 + B2 | `llm/client.py`、`llm/schema.py`、5 条 few-shot |
| D3 | B3 | `inputs/text_adapter.py` 跑通 1 条中文 |
| D4 | B3 | 10 条样本全通过 + `tests/test_parser.py` |
| D5 | B5 | flowchart 代码生成可运行 |
| D6 | B6 | workflow 编排脚本生成 |
| D7 | B7 | 测试生成 + 报告（里程碑） |
| D8 | B8/B9 | 预处理 + 形状检测 |
| D9 | B10 | OCR 接入 |
| D10 | B11/B12 | 边检测 + 整图 → IR |
| D11–D12 | 调优 | 准确率、few-shot 扩充 |
| D13–D14 | 修 bug / 验收 | — |

---

## 6. 五个必踩的坑（提前记住能省一天）

1. **`from` 不是 `from_`**。Python 里 `from` 是关键字，所以 pydantic 字段叫 `from_` 并用 alias；
   但**所有 JSON、prompt、代码生成都是 `from`**。读写一律走 `graph.to_dict()` / `Edge(**{"from": ...})`。
2. **中文标签要拒绝**。`label: "是"/"否"` 会被校验直接拒（我们只做大小写归一化，不做语义翻译）。
   prompt 里要写死这一点。
3. **`variables` 是声明，不是初值**。`{"n": {"type": "int", "default": 0}}`，不是 `{"n": 0}`。
4. **别把 `Node.params` 和 `Node.inputs` 搞混**。前者是节点语义参数（`var`/`expr`/`assign`），
   后者是"变量名 → 来源路径"的映射，用在数据流转，不是必填。
5. **`diagnose_payload` 是你最好的朋友**。不要 try/except `ValidationError` 去解析 pydantic 的报错文本，
   它已经把错误翻译成人话了。

---

## 7. 给 AI 助手的上下文清单

如果你把这份文件交给 AI 助手，请同时提供：

1. `ir/flow_ir.py`（模型定义，唯一可改 IR 的地方）
2. `ir/validation.py`（S001~S011 规则与参数表）
3. `ir/flow_graph.schema.json`（LLM 约束直接用）
4. `tests/fixtures/ir/odd_even.flow.json`、`sum_to_n.flow.json`（合法样例）
5. `config.py`（能读哪些配置项）
6. `engines/types.py`（`TestCase` / `TestReport` / `ExecutionResult` 的形状）

**给 AI 的行为约束**（请写进它的系统提示）：

- 只允许改第 2 节列出的文件；其它文件只读。
- 不得修改 `FlowGraph / Node / Edge` 的字段名或类型。
- 生成 IR 时必须调用 `diagnose_payload` 自检，不许"看起来对就交"。
- 生成代码后必须实际执行一次并给出运行输出，不许只贴代码。
- 不确定时先读 `README.md` 的「IR v1.0 冻结契约」，不要猜。

**验证命令**（每次提交前）：

```bash
python main.py check        # 环境与模块自检
pytest -q                   # 全量测试
python -m ir --check <你生成的.flow.json>
```
