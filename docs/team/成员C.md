# 成员 C 角色说明书 —— 界面与交付

> 适用：成员 C（界面与交付负责人）｜ 版本：v1.0（2026-11-17）
> 配套必读：仓库根目录 `README.md` 的「IR v1.0 冻结契约」、同目录 `BACKLOG.md`
> 本文件是**独立可读**的：只拿到这一份也能开工；也是给 AI 助手的最完整上下文。
> **状态更新（2026-11-29）**：文中的「工作流搭建器」（`workflow_builder.py` / D6 / 5.3 节）
> 已整体移除，仅作为历史排期记录保留；当前页面清单以 `README.md` 与 `docs/界面说明.md` 为准。

---

## 1. 你的角色

**一句话**：把后端能力变成**用户能看、能点、能演示**的界面，并负责素材与演示文档。

你**不做**的事：不写 CV 识别、不写 LLM 调用、不写调度算法、不改 IR 字段。
你的全部技术风险只有一个——**只依赖 `services.AppService` 这一个接缝**。

**最大的优势：你不需要等任何人。** 后端骨架已就绪，`interface/mock_service.py` 一写，
你今天下午就能把四个页面全部跑起来。D9 只改一行代码切真实服务。

---

## 2. 你负责的文件（只能改这些）

| 文件 / 目录 | 内容 | 交付日 |
|---|---|---|
| `interface/app.py` | 四页路由、侧边栏、服务实例初始化 | D2（今日补 D1） |
| `interface/mock_service.py` | 与 `AppService` 同签名的假实现 | D2（今日补 D1） |
| `interface/upload_page.py` | 上传 / 拍摄页 | D3 |
| `interface/editor_page.py` | 人工校正页（节点/边表格增删改） | D4 |
| `interface/execution_page.py` | 执行可视化（事件逐步回放） | D5 |
| `interface/report_page.py` | 诊断报告 + 测试报告 | D7 |
| `storage/project_store.py` | 项目保存 / 加载 / 历史列表 | D9 |
| `assets/examples/` | 3 个案例：手绘图、输入数据、预期输出 | D8 |
| `docs/` | 演示脚本、PPT 大纲 | D12 |

**禁止**：修改 `ir/*`、`engines/*`、`inputs/*`、`llm/*`、`services.py`、`config.py`。
需要改这些时在群里找 A 或 B。

---

## 3. 你唯一要认的接口：`AppService`

`services.py` 的门面**已于 A9 全部接线完毕**（8 个方法都有真实实现，没有一个再抛
`NotImplementedError`），**签名冻结、不得变更**：

```python
class AppService:
    def create_from_text(self, text: str, domain: Domain) -> FlowGraph: ...
    def create_from_image(self, image_bytes: bytes, domain: Domain) -> FlowGraph: ...
    def validate(self, graph: FlowGraph) -> list[Issue]: ...
    def execute(self, graph: FlowGraph, inputs: dict | None = None,
                *, subflows: dict[str, FlowGraph] | None = None) -> ExecutionResult: ...
    def generate_code(self, graph: FlowGraph) -> str: ...
    def generate_tests(self, graph: FlowGraph) -> TestReport: ...
    def save_project(self, graph: FlowGraph, name: str) -> str: ...
    def load_project(self, project_id: str) -> FlowGraph: ...
```

**你只 import 这一个类**，不 import `engines.*` / `inputs.*` / `llm.*`。这是铁律。

### 3.1 默认服务：真实门面 + 兜底（D9 已切换）

```python
# interface/app.py
from interface.mock_service import MockAppService

SERVICE = MockAppService()   # 真名：真实 AppService + 失败降级。名字是历史遗留
# SERVICE = AppService()     # 裸门面：调试用，任何异常直接抛到页面
```

**别被类名骗了**：`MockAppService` 现在默认包着一个真的 `AppService`，
8 个方法全是"先调真实现、失败才演"。早期它确实只造假数据，D9 之后不是了。

页面靠两个只读属性判断"这次是不是用了兜底数据"：

```python
svc.degradation_count   # 累计降级次数（0 = 全部走真实现）
svc.degradations        # 最近若干条降级说明，如 "文字通道（TextAdapterError）"
```

侧边栏会显示「真实引擎」；一旦有降级，同一行变成「真实引擎 · 兜底 2 次」，
下一行给出最近一次的原因。**降级必须可见**——悄悄换数据来源比直接报错更伤人。

`MockAppService` 必须**拥有完全相同的 8 个方法签名**，返回结构正确的假数据。
假数据直接读现成的合法图，不要自己编：

```python
from ir import load_graph
GRAPH = load_graph("tests/fixtures/ir/odd_even.flow.json")   # 奇偶数，有判断分支
GRAPH2 = load_graph("tests/fixtures/ir/sum_to_n.flow.json")  # 累加，有循环
```

### 3.2 异常语义：哪些能降级，哪些必须原话报错

A9 之后门面里没有"未实现"了，剩下的失败分两类，处理方式完全不同：

| 异常 | 含义 | 页面该做什么 |
|---|---|---|
| `GenerationError`（含 `TestGenError`） | 这件事**本身做不到**，例如 workflow 域没有逐用例测试 | **原话展示**。降级成假报告 = 演示现场被追问就露馅 |
| 其它 `Exception` / `NotImplementedError` | 偶发故障、后端没跟上 | 可以降级成演示数据（`MockAppService` 已经这么做） |
| `load_project` 的 `ValueError` / `FileNotFoundError` | id 非法 / 存档被删 | 提示"存档不存在或已删除"，不要显示 Python 栈 |

判断标准只有一句：**这是能力边界还是临时故障**。前者说真话，后者兜底。

---

## 4. 你要渲染的三类数据（字段已冻结，别猜）

### 4.1 `StepEvent` —— 执行可视化页的唯一数据源

```python
@dataclass
class StepEvent:
    step: int          # 第几步，从 1 开始
    node_id: str       # 当前节点，用来在图上高亮
    kind: str          # 节点类型，如 "CONDITION"
    action: str        # 进入 / 执行 / 判断 / 结束
    variables: dict    # 执行**后**的变量快照 → 直接刷新变量表
    result: Any        # 节点产出（可能是 None）
    next_node: str | None   # 下一步去哪，用来画"当前走向"
    status: str        # running / success / failed / skipped → 决定颜色
    message: str       # 给用户看的一句话，别自己拼
```

**渲染约定**：
- 按 `step` 升序回放；每条事件 = 一行时间线 + 图上高亮 `node_id`。
- 变量表读 `event.variables`（**是"执行后"的快照**，不是增量的 diff）。
- `status == "failed"` 用红色、`"skipped"` 用灰色、`"success"` 用绿色（中国用户习惯：红=异常）。
- `ExecutionResult.outputs` 是最终输出，`final_variables` 是终态变量，页面底部展示这两项。

### 4.2 `Issue` —— 诊断报告页

```python
@dataclass
class Issue:
    node_id: str | None      # 可能为 None（图级问题）
    severity: str            # "error" | "warning"
    code: str                # E001 断开 / E002 不可达 / E003 判断单出口 …
    message: str
    suggestion: str          # 修复建议，直接展示，别自己写建议
```

展示成表格：`severity` 上色、`node_id` 可点击（点了图上高亮）、`suggestion` 单独一列。
`error` 必须阻止用户点"执行"按钮（或至少强提示）。

### 4.3 `TestCase` / `TestReport` —— 测试报告页

```python
TestCase:  inputs: dict, expected: Any, purpose: str
TestReport: total: int, passed: int, failed: int,
            details: list[dict]   # 每行至少 {"case": ..., "actual": ..., "ok": bool}
```

顶部三个指标卡片（总数 / 通过 / 失败），下面明细表，`ok=False` 的行标红。
提供"导出 CSV"（用 `st.download_button`）。

### 4.4 `FlowGraph` —— 校正页与预览图

字段清单见 `README.md` 的「IR v1.0 冻结契约」。两个要点：

- 边在 JSON 里叫 **`from`**，不是 `from_`；读写统一走 `graph.to_dict()`。
- **分支节点（CONDITION / WHILE / FOR）必须有且仅有两条出边**，`label` 为 `"True"` / `"False"`，
  `type` 为 `"conditional"`。校正页必须保证这一点，否则保存会失败。

---

## 5. 四个页面 + 一个搭建器，各要做到什么

### 5.1 `upload_page.py`（D3）

| 要素 | 要求 |
|---|---|
| 上传 | `st.file_uploader` 接收 png/jpg；显示缩略图 |
| 摄像头 | ~~`st.camera_input`（真支持，不用"占位"）~~ **已移除**：内网 http 下浏览器禁摄像头，页面上只会留一个点不动的按钮。手机拍好走「上传」即可 |
| 生成 | 调 `SERVICE.create_from_image(bytes, domain)`，用 `st.spinner` 显示"识别中" |
| 分流 | 返回 `graph.provenance.needs_review == True` → 提示"识别置信度 X，请人工校正"并跳校正页 |
| 备选 | 提供"跳过识别，直接手动建图"入口（演示时手绘识别不稳的兜底） |

### 5.2 `editor_page.py`（D4，工作量最大）

| 要素 | 要求 |
|---|---|
| 节点表 | `st.data_editor`：id / kind / label / params（params 用 JSON 文本列）可增删改 |
| 边表 | `st.data_editor`：from / to / label / type 可增删改 |
| 校验 | 每次改动后调 `SERVICE.validate(graph)`，右侧实时显示 Issue 列表 |
| 草稿保存 | **必须用宽松解析**：`from ir import parse_graph_soft`，画到一半也能存，不让用户丢工作 |
| 导出 | 导出 `.flow.json`（`graph.to_json()`）供下载 |
| 变量表 | 展示 `variables`（声明式 `{type, default}`），支持改 `default` |

**注意**：`st.data_editor` 返回的是 DataFrame，转回 `list[dict]` 时要处理 `None`/`NaN`，
否则 pydantic 会报一堆看不懂的类型错误（这是 Streamlit + 表格最常见的坑）。

### 5.3 `workflow_builder.py`（D6）

| 要素 | 要求 |
|---|---|
| 表单 | 选节点类型 → 按 `README` 参数表填 → 连到哪个节点（下拉选已有节点 id） |
| 约束 | `domain` 固定 `workflow`，只允许工作流节点（不允许 WHILE/FOR） |
| 并行 | 支持从 `PARALLEL` 连出多条边；`JOIN` 节点 + 边 `type="join"` 且带 `join_key` |
| 预览 | 生成静态预览图（推荐 `networkx` 布局 + `matplotlib` 出 PNG，再 `st.image`；核心依赖里已有 networkx） |
| 产出 | 生成 `FlowGraph` 交给后续执行页 |

### 5.4 `execution_page.py`（D5，演示高光）

| 要素 | 要求 |
|---|---|
| 输入 | 按 `graph.variables` 自动生成输入控件（int → `number_input`，str → `text_input`） |
| 执行 | 调 `SERVICE.execute(graph, inputs)`，拿到 `ExecutionResult` |
| 回放 | 「下一步 / 上一步 / 自动播放」三档；当前步高亮 `node_id`，变量表实时刷新 |
| 状态 | 按 `status` 上色；`message` 直接展示 |
| 断点 | 若 `success == False`，展示 `error` 并定位到最后一条失败事件 |

**实现提示**：`st.session_state` 存 `{result, cursor, playing}`；不要用 `time.sleep` 阻塞主线程
（会卡整个页面），自动播放用"按钮点击 + 单步"或 `st.rerun` 控制节奏。

### 5.5 `report_page.py`（D7）

诊断 Issue 表 + `TestReport` 明细 + 「生成代码」按钮（`SERVICE.generate_code`，
用 `st.code(..., language="python")` + `st.download_button` 下载 `.py`）。

### 5.6 `storage/project_store.py`（D9）

```python
def save(graph: FlowGraph, name: str) -> str        # 返回 project_id
def load(project_id: str) -> FlowGraph
def list_projects() -> list[dict]                    # [{"id","name","updated_at"}]
```

- 存到 `config.get_settings().storage_dir`（即 `data/projects/`，**已 gitignore**）。
- 文件后缀 `.flow.json`；文件内容就是 `graph.to_dict()`。
- `project_id` 用时间戳或短哈希，不要用中文文件名（Windows 编码坑）。

---

## 6. 验收标准（D14 前必须能演示）

1. 四个页面可互相跳转，启动一键：`python main.py ui`。
2. 走通**一条完整链路**：上传/文字 → 校正 → 执行（逐步回放）→ 报告（Issue + 测试）→ 导出代码。
3. `MockAppService` 切换到真实 `AppService` **只改一行**，页面代码零改动。
4. 故意画一张错图（如判断只连一条出口），界面能显示 `[S009]` 类错误，
   并且**草稿仍然能保存**（不崩、不丢数据）。
5. 演示时断网也不白屏（LLM 不可用时，页面给出明确提示而不是抛栈）。

---

## 7. 排期（你的部分，摘自 BACKLOG）

| 天 | 任务 | 必须可提交的产出 |
|---|---|---|
| D2（今日） | C1 + C2 | `app.py` 四页可切换 + `mock_service.py` 返回假图 |
| D3 | C3 | 上传页能显示出图 |
| D4 | C4 | 校正页表格可增删改并导出 |
| D5 | C6 | 执行页能回放假事件流 |
| D6 | C5 | 工作流搭建器 + 预览图 |
| D7 | C7 | 报告页（Issue + TestReport） |
| D8 | C9 | 3 个案例素材 |
| D9 | C8 | 保存/加载/历史列表 |
| D10 | 联调 | 切真实服务，全页面串联 |
| D11–D14 | 演示 | 演示脚本、PPT、彩排、录 Demo |

---

## 8. 六个必踩的坑

1. **Streamlit 每次交互都会重跑整个脚本**。`SERVICE`、`graph`、`result` 必须放 `st.session_state`，
   否则"点下一步就被重置"这类玄学 bug 会耗掉你半天。
2. **不要自己造 IR 结构**。手边就有两份合法样例，抄结构比自己拼快且不会错。
3. **不要让用户丢草稿**。任何"保存"动作都走 `parse_graph_soft`；严格校验只用在"执行/生成代码前"。
4. **`st.data_editor` 的 NaN**。空单元格回来是 `NaN`/`None`，写进 IR 前要清洗成 `""` 或删键。
5. **`status` 的颜色别用错**。红色=失败/异常（中国习惯），绿色=成功；和欧美惯例相反。
6. **中文路径 + Windows**。`project_id`、文件名一律用 ASCII；中文只出现在 `label` 这类展示字段。

---

## 9. 给 AI 助手的上下文清单

把这份文件交给 AI 助手时，请同时提供：

1. `services.py`（你唯一能调用的后端接口，签名已冻结）
2. `engines/types.py`（`StepEvent` / `ExecutionResult` / `Issue` / `TestCase` / `TestReport` 的准确字段）
3. `ir/flow_ir.py`（`FlowGraph` / `Node` / `Edge` 字段）
4. `tests/fixtures/ir/odd_even.flow.json`、`sum_to_n.flow.json`（直接当 mock 数据）
5. `config.py`（`storage_dir` 等路径配置）
6. `README.md` 的「IR v1.0 冻结契约」与「节点参数契约」

**给 AI 的行为约束**（请写进它的系统提示）：

- 只允许改第 2 节列出的文件；后端文件只读，**不得 import `engines.*` / `inputs.*` / `llm.*`**。
- 页面逻辑必须只通过 `SERVICE.<method>()` 访问后端，且能在 `MockAppService` 下跑通。
- 不得修改 IR 字段名或 `StepEvent` 字段名。
- 生成的 Streamlit 代码必须用 `st.session_state` 管理状态，不许用 `time.sleep` 做动画。
- 每次改完给出一条验证命令（如 `streamlit run interface/app.py`）和预期现象。

**验证命令**：

```bash
python main.py check            # 环境自检
python main.py ui               # 启动界面（需 interface/app.py 就绪）
pytest -q                       # 确认没弄坏别人的测试
```
