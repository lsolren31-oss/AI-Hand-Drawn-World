# Sketch2World

用户用手绘、文字或可视化工作流表达逻辑 → 统一 `FlowGraph` IR → 生成可运行 Python 程序 → 逐步执行 → 自动诊断与测试。

> 本仓当前状态：**D14 最终验收已过**（门面整合 A9、真实服务切换 D9 均已接通）。
> 引擎（A4/A6/A7）、逻辑诊断（A8）、AI 通道（B1~B12）、界面六页与存档（C1~C8）均已连通，
> 默认服务是「真实门面 + 失败降级」，降级会在侧边栏计数显示。
> 全量测试 1159 passed / 3 skipped，覆盖率 88.49%；26 例畸变矩阵已进 CI。演示彩排：`python main.py demo --check`。
> 分工与接口契约见《Sketch2World_三人分工与接口契约.md》。
> **这套系统现在做不到什么、为什么刻意不做**：见 [`docs/已知边界.md`](docs/已知边界.md)
> （58 条：17 条已修留档 + 39 条刻意不做 + 2 条等 IR v2，每条都给验证命令 —— 别信文档，去跑一遍）。

## 快速开始

### 0) 拉取仓库（每台机器一次）

> 仓库是**私有**的。先由仓库所有者在 GitHub → `Settings` → `Collaborators` 里把队友加成
> Collaborator，队友收到邮件点 Accept 之后才能 clone。
> GitHub 已停用账号密码认证：HTTPS 方式下**密码栏要填 PAT**（classic token 勾 `repo`；
> fine-grained token 选该仓库并授予 `Contents: Read`），用户名填 GitHub 账号。

```bash
git clone https://github.com/lsolren31-oss/AI-Hand-Drawn-World.git
cd AI-Hand-Drawn-World
```

- 已上传 SSH 公钥的可以直接用 SSH：`git clone git@github.com:lsolren31-oss/AI-Hand-Drawn-World.git`
- 国内直连超时，给 git 单独挂代理（端口按本地客户端改）：
  `git config --global http.proxy http://127.0.0.1:7890`

> **Python 版本已统一为 3.12**（见 `.python-version`）。不要用 3.13：PaddleOCR 目前没有 3.13
> 的官方 wheel，B 的手绘链路在 3.13 上装不上。你本机若只有 3.13，请先装 3.12：
> 官网 <https://www.python.org/downloads/release/python-3128/> 下载安装包，
> 或用 `winget install Python.Python.3.12`。

```bash
# 1) 建虚拟环境（必须 3.12）
py -3.12 -m venv .venv
.venv\Scripts\activate          # Windows
# source .venv/bin/activate     # macOS / Linux

# 2) 装依赖
pip install -r requirements.txt
pip install -r requirements-dev.txt     # 跑测试才需要

# 3) 装提交钩子（每人一次，提交前自动跑 ruff + pytest）
git config core.hooksPath .githooks

# 4) 自检（应输出"全部通过"）
python main.py check

# 5) 跑测试
pytest -q
pytest -q --cov          # 带覆盖率（低于 70% 会失败，A10 门禁）

# 6) 诊断一张图（不执行，只看逻辑问题）
python main.py validate tests/fixtures/ir/sum_to_n.flow.json

# 7) 演示彩排：三个案例跑完诊断/执行/代码/测试四关（不联网，断网也能跑）
python main.py demo
python main.py demo --check      # 精简输出，任一案例失败返回 1（上台前的门禁）

# 8) 启动界面（需 interface/app.py 就绪，C1 之后可用）
python main.py ui
```

复制 `.env.example` 为 `.env` 并填 `LLM_API_KEY`（只影响文字通道的"任意描述"能力；
不填也能用，只是退化成模板 + 关键词，覆盖说法有限）。

侧边栏会显示「LLM 已配置 / 未配置」，页面 toast 会带本次耗时 —— 秒出是命中模板，
10 秒以上才是真走了模型。

### 手绘链路验证环境（`.venv-cv`，可选）

主 venv 装不了 cv2 / paddle（numpy 必须 <2，与 3.13 冲突），所以手绘链路的用例默认 skip。
要真跑 B8~B12，单独建一个 3.12 环境，只装跑测试需要的最小依赖：

```bash
py -3.12 -m venv .venv-cv
.venv-cv\Scripts\python.exe -m pip install -i https://pypi.tuna.tsinghua.edu.cn/simple ^
    "numpy<2" "opencv-python-headless>=4.9,<5" "pydantic>=2.9,<3" ^
    "networkx>=3.3,<4" "requests>=2.32,<3" "python-dotenv>=1,<2" "pytest>=8.2,<9"
.venv-cv\Scripts\python.exe -m pytest tests/test_parser.py tests/test_sketch_robustness.py -q
```

> **如果 `py -3.12` 报 `No suitable Python runtime found`**：说明你的 3.12 不是官方安装包
> （例如 uv 托管的 CPython），`py` 启动器不认它。`py -0p` 可以看到带 tag 的真实版本号，
> 用 tag 或绝对路径代替 `-3.12`：
>
> ```bash
> py -0p                                          # 例如显示 -V:Astral/CPython3.12.13
> py -V:Astral/CPython3.12.13 -m venv .venv-cv
> uv venv --python 3.12 .venv-cv                  # 或者直接用 uv 建
> ```

`paddlepaddle` / `paddleocr` 只有 OCR 真模型用例（`RUN_OCR_TESTS=1`）需要，形状/预处理/连线用例用
headless 版 opencv 就够。CI 里有独立的 `sketch-chain` 作业跑这批用例，避免"本地 skip、线上也 skip"。

### 手绘鲁棒性：识别不了会报错，不会给你一张错图

手绘通道做过一轮 26 例畸变压测（`tools/stress_sketch.py`：缩放 / 旋转 / 笔宽 1~6px /
手抖 / 噪声 / 模糊 / 低对比 / 透视 / 虚线 / 弧线 / 箭头大小 / 实心 / 组合），
用它把「静默出错」一个个修掉了。核心原则是两条：

1. **能认对就认对**：整行倾斜时按主方向投影分行（不再用固定像素分桶），
   箭头方向兜底改按阅读顺序（不再比较 y 坐标），同一对节点的双向边按证据归并。
2. **认不对就报错**：箭头方向判错会让图自相矛盾（多条出边 / 成环），
   此时按拓扑自洽性纠正；纠不回来就直接抛 `SketchAdapterError` / `CodeGenError`
   并说明是哪条边、哪个节点，绝不生成一张"看起来能跑"的错图。

```bash
.venv-cv\Scripts\python.exe tools\run_matrix.py     # 26 例矩阵，逐例子进程 + 超时
```

当前 26/26 通过，回归用例在 `tests/test_sketch_robustness.py`（含"带环的图必须报错
而不是卡死"这一条）。

> 矩阵本身不在 CI 门禁里跑（要 `.venv-cv`），所以**它会悄悄回归**：D14 前复跑发现
> "实心图形"一例已从通过跌到失败——为支持电子彩图加的"填充块通道"判定过宽
> （≥3 个填充块就接管），而涂黑的手绘框恰好只被它认出 3 个。现在已改成"两条通道
> 谁认得多用谁"，并把这一例钉进 `test_sketch_robustness.py`
> （`test_filled_blocks_pick_the_channel_that_sees_more`），主 venv 里也会 skip 而不是静默漏掉。

### 手绘识别：先读懂，再排成一张规整的图

手绘框大量不闭合（断笔、字压在框线上），靠"找闭合内孔"定位节点在真实手稿上只能认出
1 个框；而视觉模型不出精确坐标。最终的做法是**不追求复刻稿纸坐标**：

1. **位置**：把笔画里的小连通块按"一个节点框的尺寸上限"聚类，得到每个节点文字所在的
   区域（不需要 OCR），再与模型读出的节点按阅读顺序保序配对；
2. **拓扑**：识别结果一律按拓扑重新布局（`ir/layout.py`：入口在左、逐层向右、True 分支在上）；
3. **分支**：三段并列的流程不再被"按阅读顺序接下一个"硬串成一条链——孤岛与"缺出口"的
   节点就近配对（判断节点优先），配不上的按分支末端收尾；
4. **多路分叉**：一个框引出 3 条线时（产品首页并列三个入口），先删"删后仍全部可达"的
   冗余边，剩下的铺成二叉判断链并插标签为「分叉点」的推断节点——流程图 IR 只让
   `CONDITION` 有两条出边。推断节点逐条打 warning、置信度降档，见
   [`docs/已知边界.md`](docs/已知边界.md) 第 18 条。

实测一张 13 节点的真实手稿：12~17 秒出图，结构自检与逻辑校验都是 0 问题，
生成的代码可直接执行。回归锁在 `tests/test_sketch_structure.py`。

### 代码转图：十门语言，读不懂就报错

反方向也能走：已经写好的一段代码，粘进来就还原成流程图，接着走执行回放 / 诊断 / 代码生成。

| 语言 | 读法 | 认的输入 / 输出写法（举一例） |
|---|---|---|
| Python | 标准库 `ast` | `input()` / `print()` |
| C / C++ | 自写词法 + 子集解析 | `scanf` / `cin >>`，`printf` / `cout <<` |
| Java / C# | 同上 | `Scanner.nextInt()` / `Int.Parse(Console.ReadLine())`，`System.out.println` / `Console.WriteLine` |
| Go | 同上 | `fmt.Scan(&n)`，`fmt.Println` |
| 仓颉 | 同上 | `Int64.parse(readln())`，`println` |
| JS / Kotlin / Swift / Rust | 同上 | `parseInt(prompt())` / `readLine()!!.toInt()` / `Int(readLine()!)` / 无（Rust 只能写死值），`console.log` / `println` / `print` / `println!` |

同一段"读入 n、累加 1..n、输出"的代码，十门语言画出来是**同一张图**、跑出**同一个结果**
（`tests/test_code_brace.py` 逐语言验拓扑 + 真跑一遍，`i <= n` 写成 `range(1, n)` 这种
少一项的错就是这么抓出来的）。

**只转控制流骨架**：声明、赋值、`if/else`、`while`、计数 `for`、输入输出、`return`。
指针、模板、泛型、lambda、`break`、`switch`、异常一律**报错并指到行号**——源码是精确的，
读不懂就是真读不懂，给一张"看起来完整"的错图比报错危险得多（同手绘那条线的原则）。
语言差异全在 `inputs/code_dialects.py` 一张表里：**加一门语言 = 加一行数据 + 一份样例**。

**报错先划清责任，再一次报全**。这段冒泡排序本身没毛病，但它同时踩了"函数不展开"和
"下标赋值"两条边界，第一版会停在 `arr = { 5, 3, 8, 1, 9` 上——那其实只是解析器没吃下
花括号初始化，跟用户真正想问的完全不是一回事。现在报的是：

```text
这段代码本身没有语法问题 —— 是流程图表达不了下面这 2 处。工具只画「开始 → 顺序 →
判断 → 循环 → 结束」这一套骨架，骨架外的写法只能报错，不会硬画一张看着像、跑起来不对的图。

· 第 3 行：void bubbleSort(int arr[], int n) {
  为什么画不出：自定义函数 bubbleSort 不会展开 —— 图只画入口那一层，第 19 行的调用
  在图上没有对应的框，排序 / 计算的整段过程会从图里消失
  怎么改：把函数体整段搬进 main；或者整份文件只留这一个函数，它就自动是入口。……
· 第 9 行：arr[j] = arr[j + 1];
  为什么画不出：原地改数组的某一格（下标赋值 `arr[i] = x`）……（第 10 行还有同类写法）
```

一次列全、同类合并、每处都给改法——**改一行冒一行不叫排查，叫抽卡**。
`int a[3] = {1, 2, 3}` / `int a = 1, b = 2` 这类本来就在子集里的写法，也顺手补齐了
（花括号初始化翻成列表字面量 `arr = [1, 2, 3]`，读下标本来就支持）。

### 出代码：五种语言，每一种都编译运行过

进得来也得出得去。同一张图，报告页的「目标语言」下拉可选 **Python / C / C++ / Java / JavaScript**，
生成的每一份都当场 `gcc` / `g++` / `javac` / `node` 编译并运行过——不是"看着像 C"，是
**五份产物跑出同一个答案**：

| 图 | Python | C | C++ | Java | JavaScript |
|---|---|---|---|---|---|
| 累加 1..n（n=10） | `55` | `55` | `55` | `55` | `55` |
| 圆的面积（r=3） | `28.259999999999998` | 同 | 同 | 同 | 同 |
| 判断素数（n=7） | `True` | `true` | `true` | `true` | `true` |
| 判断奇偶（n=7） | `奇数` | `奇数` | `奇数` | `奇数` | `奇数` |
| 求阶乘（n=5） | `120` | `120` | `120` | `120` | `120` |

**为什么只有五种？** 判据不是"好不好写"，是**交付前能不能自己跑一遍**。本机装了
gcc / g++ / javac / node，所以这五种敢生成；Go / C# / Rust / Kotlin / Swift / 仓颉
本机没有编译器，生成出来的东西自己没跑过就交出去，等于把风险原样转给用户。
`tests/test_code_targets.py` 就是这条纪律的执法者：五门语言 × 五张图，**真编译、真运行、
和 Python 版逐字对答案**；机器上缺哪个工具链，对应用例显式 `skip`，而不是假装通过。

**结构只有一份**。控制流展开（分支怎么合、循环怎么收、`END` 在循环体里怎么处理）全在
`engines/code_generator.py` 里写一遍，各语言的差异——占位符、布尔字面量、`Math.` 前缀、
`System.out.println` 还是 `console.log`、`public class Main` 还是 `function main`——收进
`engines/code_targets.py` 的 Target 子类。**加一门语言 = 加一个子类**，不用碰发射器。
反过来（每门语言各写一份生成器）看着省事，但"抄错一份就是看着能画、跑出来是错的"，
这个项目已经在这类静默出错上栽过一次（`circle_area` 在 C 里打出 `1546188226`——
3.14 的 IEEE 位模式被当成 `%d` 打了）。

**该拒绝的当场拒绝**。图里有列表 / 字典 / 下标 / 切片 / f-string 时，选 C 会直接报
「列表 / 字典 `['(', '(']` 没法生成 C：C 没有动态容器，请改用 Python 生成（见已知边界 #35）」；
workflow 编排图选任何非 Python 也会被拒（它要 import 本项目的执行器）。硬翻一份出来
能编译、能跑、结果是错的——那比报错难查一百倍。

```python
from ir.flow_ir import load_graph
from engines.code_generator import generate

graph = load_graph("tests/fixtures/ir/sum_to_n.flow.json")
for language in ("python", "c", "cpp", "java", "javascript"):
    print(generate(graph, language))   # 默认还是 python，老调用一字不改
```

### 流程图怎么画：线不压框，也没有斜线

原先的连线是两点直连，跨层的边会从中间的框上横穿过去（`A → C` 直接从 `B` 上压过去）。
现在是**分层 + 正交折线**：

- 每层节点的顺序按邻居重心的均值排（Sugiyama 重心法，下扫 6 轮，交叉数压到最少）；
- 错层的边走 **Z 字**——出右 → 在层间空隙里竖直走 → 进左，拐点全落在**层间空隙**，
  那里本来就没有框；同层上下相邻的框之间就是一根竖线；
- `while` 的回头线不走中间，而是从右边出去、沿全图最右侧的专用竖通道下行、再从循环头
  **底下**进来，跟主干边抢不到位置；多条回边各占一条窄车道，不然会重合成"边框"；
- `True` / `False` 标签挂在**靠近目标框的那段水平线**上（挂中点会撞框，挂最长段会被线
  穿过，挂共用的起始小尾巴会让两条分支的标签叠成一坨——三种错法都真踩过）。

位置**一律由分层布局算**：IR 里的 `position` 只表达"True 往上、False 往下"，同层的两个
框 y 不同，直连就成了斜线——那正是"交叉挡住"的根因。

两条回归锁，都不靠肉眼：

- `test_no_edge_passes_through_an_unrelated_box`：每条边的每段采样 24 个点，逐个查是否
  落进**无关**的框里。第一次跑就抓到 `out → end` 压住 `end`；
- `test_no_edge_is_drawn_as_a_diagonal`：七张样例图的每条边必须是纯水平或纯竖直。
  它抓到 `prime` 一次出现 5 条斜线——当时人眼看截图只觉得"有点乱"。

## 目录结构

```text
.
├── main.py                     # 启动入口：check / ui / version
├── config.py                   # 全局配置（懒加载，import 无副作用）
├── services.py                 # 服务门面 AppService（A9 已整合完毕，界面唯一接缝）
├── BACKLOG.md                  # ★ D1~D14 任务清单（按人分组，勾选即进度）
├── 成员B.md                     # ★ 成员 B 角色说明书（AI 与生成）
├── 成员C.md                     # ★ 成员 C 角色说明书（界面与交付）
├── LICENSE                     # All Rights Reserved（比赛期，非开源）
├── .python-version             # 3.12（团队统一版本）
├── .editorconfig               # 缩进 / 换行 / 编码统一
├── .githooks/pre-commit        # 提交钩子：ruff + pytest
├── .github/                    # CI、CODEOWNERS、PR / Issue 模板
├── requirements.txt            # 核心依赖
├── requirements-dev.txt        # 测试 / lint
├── requirements-optional.txt   # LLM 客户端
├── requirements-cv.txt         # 手绘链路（paddle，numpy 必须 <2）
├── pyproject.toml              # pytest / ruff 配置
├── ir/                         # 统一 IR（A）
│   ├── flow_ir.py              # ★ v1.0 冻结：模型 + 字段级校验 + 序列化
│   ├── validation.py           # ★ v1.0 冻结：图级结构校验 S001~S011 + 参数契约表
│   ├── flow_graph.schema.json  # ★ 导出的 JSON Schema（B2 的 LLM 约束直接用）
│   ├── __main__.py             # python -m ir 入口
│   └── registry.py             # ★ 节点注册表：kind→handler + 节点元数据（A3）
├── engines/                    # 引擎（A/B）
│   ├── types.py                # ★ StepEvent / ExecutionResult / Issue / TestCase / TestReport
│   ├── errors.py               # ★ 引擎错误类型（表达式错 / 缺输入 / 步数超限）
│   ├── expression.py           # ★ 受限表达式求值器（AST 白名单，不用 eval）
│   ├── context.py              # ★ 执行上下文：变量环境 + 输入类型转换 + 快照
│   ├── execution_engine.py     # ★ flowchart 解释器：事件流 / 分支选边 / max_steps（A4）
│   ├── workflow_scheduler.py   # ★ DAG 调度：并行批次 / 汇合 / TRY 补偿 / 重试（A6）
│   ├── dispatch.py             # ★ 按 domain 分派解释器或调度器
│   ├── subflow.py              # ★ 子流程递归执行（深度上限 10）
│   ├── logic_validator.py      # ★ 逻辑诊断 A8：Exxx 编码，只返回 Issue 不抛异常
│   ├── code_generator.py       # ★ 代码生成 B5/B15：唯一的控制流发射器（结构只写一遍）
│   ├── code_targets.py         # ★ 出代码 B15：Python/C/C++/Java/JS 的 Target 子类（加语言=加子类）
│   ├── statement_parser.py     # ★ 框里的字 → 语句 B13：伪代码直认，散文不猜
│   ├── implementer.py          # ★ 补全实现 B13：规则先吃 + 模型兜底 + 白名单卡口
│   ├── test_generator.py       # ★ 测试生成 B7：边界值用例 + 与解释器交叉验证
│   ├── handlers/               # ★ 内置节点 handler（15 种全部已实现）
│   │   ├── control.py          # 控制流：输入/输出/处理/判断/循环
│   │   └── workflow.py         # 工作流：子流程/并行/汇合/工具/审批/等待/异常
│   └── tool_adapters/          # ★ 适配器注册表 + echo / delay / http / subflow（A7）
│       ├── __init__.py         # 注册表与 AdapterError
│       └── builtin.py          # 内置四件套（http 受白名单与超时约束）
├── inputs/                     # 输入通道（B）
│   ├── text_adapter.py         # ★ 文字 → IR B3：模型优先，无 key 回落缓存/模板
│   ├── code_reader.py          # ★ 代码 → IR B14 门面：认语言后分派，离线、带行号报错
│   ├── code_python.py          # ★ Python 走 ast → 中间语句
│   ├── code_brace.py           # ★ C/C++/Java/Go/仓颉/JS/C#/Rust/Kotlin/Swift 子集解析
│   ├── code_dialects.py        # ★ 方言表：语句结束符 / 类型词 / 输入输出写法（加语言=加一行）
│   ├── code_build.py           # ★ 唯一的发射器：中间语句 → IR 节点（判断拆两路、循环回边…）
│   ├── code_stmt.py            # ★ 语言无关的中间语句（Assign / Input / If / While / For …）
│   └── sketch_adapter.py 等    # ★ 手绘链路 B8~B12：CV 离线优先，失败才走 VLM
├── llm/                        # LLM 封装（B）
│   ├── client.py               # ★ 统一超时 / 重试 / 日志（B1）
│   ├── schema.py               # ★ JSON Schema 约束（B2）
│   └── prompts/                # few-shot 样例
├── interface/                  # 界面（C）
│   ├── app.py                  # ★ 入口：六页路由 + 侧边栏 + 一行切真实服务（C1）
│   ├── theme.py                # ★ 主题层：深/浅两套配色 + 自建 CSS（纯本地，不联网）
│   ├── components.py           # ★ 渲染件：SVG 流程图（直线连线 / 一键导出独立 .svg）/ 时间线 / 指标卡 / 表格清洗
│   ├── state.py                # ★ 会话状态中心：键名集中，避免 rerun 丢状态
│   ├── mock_service.py         # ★ 与 AppService 同签名（C2）：能真则真，不能则演
│   ├── board_page.py           # ★ 画板页：拖框 + 连线，画完直接生成 IR
│   ├── board.py                # ★ 画板组件封装（declare_component + postMessage）
│   ├── board_component/        # ★ 画板前端：单文件 HTML/JS，无 npm、无构建
│   ├── board_graph.py          # ★ 画板 payload → IR（缺开始/结束/分支自动补齐并标 inferred）
│   ├── text_plan.py            # ★ 文字 → IR：抽 `变量 = 表达式` 拼「输入→计算→输出」
│   ├── upload_page.py          # 上传 / 文字 / 粘贴代码 / 手动建图（C3）
│   ├── code_panel.py           # ★ 共用面板：补全实现 → 生成代码 → 下载 .py → 跑一次
│   ├── run_panel.py            # ★ 就地试跑：填输入 → 执行 → 看输出（与回放页同一 svc.execute）
│   ├── editor_page.py          # 人工校正：节点 / 边 / 变量三表 + 实时校验（C4）
│   ├── workflow_builder.py     # 表单式工作流搭建 + 预览（C5）
│   ├── execution_page.py       # 执行回放：单步 / 自动播放 / 图上高亮（C6）
│   ├── ds_view.py              # ★ 运行期结构视图：栈 / 队列 / 堆 / 链表（跟随当前步）
│   └── report_page.py          # 诊断 / 测试 / 代码 / 导出（C7）
├── storage/
│   └── project_store.py        # ★ 项目存档 save / load / list / delete（C8）
├── tests/                      # 单测
│   ├── test_ir_schema.py       # IR 契约测试（42 条，含 S001~S011）
│   ├── test_registry.py        # 节点注册表契约（A3）
│   ├── test_expression.py      # 表达式白名单：正向子集 + 必须拒绝的语法
│   ├── test_execution_engine.py # 解释器：事件流 / 快照隔离 / 死循环 / 边界
│   ├── test_workflow_scheduler.py # 调度器：并行 / 汇合 / 重试 / 补偿 / 审批
│   ├── test_logic_validator.py  # ★ A8 验收：5 类错误全中 + 合法图零误报
│   ├── test_cli.py             # ★ main.py 七个子命令与返回码（0/1/2）
│   ├── test_context.py         # 变量环境：初始化优先级 / 类型转换 / 快照隔离
│   ├── test_tool_adapters.py   # ★ 适配器：echo / delay / http 三道闸门（不碰网络）
│   ├── test_contracts.py       # ★ 门面签名冻结 + ir 惰性重导出
│   ├── test_config.py          # 环境变量解析与非法值兜底
│   ├── test_interface_mock.py  # ★ 门面签名逐方法一致 + 降级记账 + 骨架代码诚实性
│   ├── test_interface_components.py # ★ SVG 布局 / NaN 清洗 / 文件名 ASCII 化
│   ├── test_interface_pages.py # ★ 页面冒烟：AppTest 真跑六页 + 关键交互
│   ├── test_interface_text_plan.py  # ★ 文字通道：公式解析 / 不被单个关键词劫持
│   ├── test_interface_board_graph.py # ★ 画板 → IR：自动补齐必须标 inferred
│   ├── test_interface_codegen.py     # ★ 画板图 → 生成代码并 exec 跑一遍
│   ├── test_service_matrix.py        # ★ A9 联调矩阵：五张图 × 四关 + 代码/解释器对撞
│   ├── test_statement_parser.py      # ★ 框里文字 → 语句：伪代码直认、散文不猜
│   ├── test_implementer.py           # ★ 补全实现：规则先吃 / 模型兜底 / 白名单卡口
│   ├── test_codegen_cli.py           # ★ 生成的脚本能命令行跑：传参 / -h / bool / 终值打印
│   ├── test_code_targets.py          # ★ 多语言出代码：五门真编译真运行，和 Python 版对答案
│   ├── test_layout.py                # ★ 分层布局：层序 / 重心排序 / True 在上
│   ├── test_code_brace.py            # ★ 十门语言读进来：方言表 + 一次报全的边界报告
│   ├── test_sketch_refine.py         # ★ 识别后处理：三处「结束」不再互相接边
│   ├── test_execution_limits.py      # ★ D10 配额与事件流截断
│   ├── test_demo_cases.py            # ★ D11 演示案例：清单契约 + 四关全过 + CLI 门禁
│   ├── conftest.py             # ★ 全局夹具：默认断网（清 key + 换缓存目录）
│   ├── test_llm_live.py        # ★ 活体：真调模型验"任意描述"，E2E_LLM=1 才跑
│   ├── test_project_store.py   # ★ 存档：路径穿越防护 / 坏文件容错 / 草稿可存
│   ├── test_skeleton.py        # 骨架冒烟测试
│   └── fixtures/ir/            # ★ A2 验收样例：奇偶数 / 累加 / 素数 / 阶乘 / 并行汇合
│       ├── odd_even.flow.json
│       ├── sum_to_n.flow.json
│       ├── prime.flow.json     # 循环 + 嵌套分支，文字通道「判断素数」用这张
│       ├── factorial.flow.json # 连乘循环，文字通道「阶乘」用这张
│       ├── circle_area.flow.json # 线性最短链路，演示案例 1
│       └── diamond_parallel.flow.json
├── assets/examples/cases.json  # ★ 三个演示案例：讲法 / 预期输出 / 应急替代（D11）
├── data/projects/              # 运行时项目存档（*.flow.json，不入库）
├── tools/                      # 压测与演示内核
│   ├── bench_core.py           # ★ 大图四关 + 长循环压测（D10）
│   ├── demo_cases.py           # ★ 演示案例执行内核（D11）
│   └── run_matrix.py / stress_sketch.py # 手绘畸变压测（B）
├── docs/
│   ├── 界面说明.md             # 六页使用说明 + 设计取舍（C）
│   ├── 已知边界.md             # ★ 系统做不到什么 / 为什么不做 / 怎么验证（D13，权威口径）
│   └── 演示手册.md             # ★ 12 分钟脚本 / 三种故障应急 / PPT 提纲（D11）
└── logs/
```

## 角色说明书

三个人各一份，**独立可读**：只拿到自己那份也能开工，也是交给 AI 助手的完整上下文。

| 角色 | 文件 | 内容 |
|---|---|---|
| 成员 A（核心引擎） | 契约文档第 5.1 节 + 本 README「IR v1.0 冻结契约」 | IR、解释器、DAG 调度、诊断、门面 |
| 成员 B（AI 与生成） | [`成员B.md`](成员B.md) | 文字/手绘 → IR、代码生成、测试生成、LLM 封装 |
| 成员 C（界面与交付） | [`成员C.md`](成员C.md) | 四个页面、工作流搭建器、存储、素材与演示 |

每份说明书都包含：文件归属、接口契约、交付物与验收标准、排期、必踩的坑、
以及 **「给 AI 的上下文清单 + 行为约束」**——把文件连同清单里的几个源文件一起丢给 AI，
它就能按契约干活而不会乱改别人的文件。

## IR v1.0 冻结契约

**冻结日期**：2026-11-17（D1）｜ **文件**：`ir/flow_ir.py`、`ir/validation.py` ｜ **负责人**：成员 A
**冻结范围**：`FlowGraph` / `Node` / `Edge` / `Provenance` / `RetryPolicy` 的字段名、类型、别名与枚举值。
此后只允许**新增可选字段**，不允许改名、改类型、改语义。

### 1. 字段清单

| 对象 | 字段 | 类型 / 默认 | 说明 |
|---|---|---|---|
| `FlowGraph` | `schema_version` | `"1.0"` | 必须是 `主.次` 形式 |
| | `domain` | `flowchart` / `workflow` | 决定可用的节点类型 |
| | `name` | `"untitled"` | 项目名 |
| | `nodes` / `edges` | list | id 必须唯一 |
| | `variables` | dict | 声明式，见第 4 节 |
| | `provenance` | object | 来源与置信度，`needs_review=true` 时界面必须走校正 |
| `Node` | `id` | str | 非空、不含空白字符（会出现在事件流与界面高亮里） |
| | `kind` | `NodeKind` | 15 种，见第 3 节 |
| | `label` | `""` | 展示用文字 |
| | `params` | dict | 语义参数，见第 3 节 |
| | `position` | `{"x":0,"y":0}` | 缺失坐标自动补 0 |
| | `retry` / `timeout` | `None` | 工作流重试策略 / 单节点超时（秒，必须 > 0） |
| | `inputs` / `outputs` | dict | 变量名 → 来源 / 取值路径 |
| `Edge` | `from` | str | **JSON 里就叫 `from`**（内部字段 `from_`，`populate_by_name=True`） |
| | `to` | str | 目标节点 id |
| | `label` | `None` | 条件边必须是 `"True"` / `"False"`；`true`/`TRUE` 自动归一化 |
| | `type` | `data` | `data` / `conditional` / `parallel` / `join` / `error` |
| | `join_key` | `None` | `type=join` 时必填 |
| `RetryPolicy` | `times` / `backoff` | `0` / `fixed` | `times` 不能为负；`backoff` ∈ `fixed`、`exponential` |
| `Provenance` | `source` | `text`/`sketch`/`canvas`/`manual` | 来源通道 |
| | `confidence` | `1.0` | **必须在 0~1**（百分比请先除 100） |
| | `needs_review` | `false` | 手绘链路通常置 `true` |

### 2. 结构校验规则（构造 `FlowGraph` 时自动执行，违规即抛 `ValidationError`）

| 编码 | 含义 | 典型修复 |
|---|---|---|
| S001 | 图内没有任何节点 | 至少补 START/END |
| S002 | 缺少 START 节点 | 加一个 `START` |
| S003 | START 节点多于一个 | 只保留一个入口 |
| S004 | 缺少 END 节点 | 加一个 `END` |
| S005 | 边的端点指向不存在的节点 | 修正 id 或补节点 |
| S006 | 重复边（from/to/label/type 全同） | 删掉重复项 |
| S007 | 节点类型与 domain 不兼容 | flowchart 不能用 TOOL_CALL 等；workflow 不能用 WHILE/FOR |
| S008 | 缺少该类型必需的参数 | 按第 3 节补 `params` |
| S009 | 分支节点出边不是恰好两条 True/False | CONDITION/WHILE/FOR 必须连两条并标 label |
| S010 | 非分支节点存在 conditional 出边 | 把边改回 `data`，或把节点改成 CONDITION |
| S011 | 自环边（from == to） | 插入一个中间处理节点 |

> **边界**：断开、不可达、死循环、单出口、表达式语法错误属于**逻辑诊断**，由 A8
> `engines/logic_validator.py` 返回 `list[Issue]`（编码 `Exxx`），**不抛异常**。两套编码不重叠。

### 3. 节点参数契约（`params`）

同一行里用 `/` 分隔的是**同义键**，出现任意一个即可；`+` 表示**都要有**。

| 节点类型 | 必填参数 | 示例 |
|---|---|---|
| `START` / `END` / `PARALLEL` / `JOIN` / `TRY` | 无 | — |
| `INPUT` | `var` / `name` | `{"var": "n"}` |
| `OUTPUT` | `expr` / `value` | `{"expr": "total"}` |
| `PROCESS` | `assign` / `expr` / `code` | `{"assign": "total = total + i"}` |
| `CONDITION` | `expr` / `cond` | `{"expr": "n % 2 == 0"}` |
| `WHILE` | `expr` / `cond` | `{"expr": "i <= n"}` |
| `FOR` | `var` **+** `iter` / `range` | `{"var": "i", "iter": "range(1, n+1)"}` |
| `TOOL_CALL` | `tool` / `url` | `{"tool": "http", "url": "..."}`；结果接线见下方 `outputs` |
| `HUMAN` | `prompt` / `message` | `{"prompt": "确认订单"}` |
| `SUBFLOW` | `ref` / `flow_id` | `{"ref": "sub_flow_1"}` |
| `WAIT` | `seconds` / `ms` | `{"seconds": 5}` |

**`outputs`：把节点结果接进变量环境。** `TOOL_CALL` / `SUBFLOW` / `WAIT` / `HUMAN` 的返回值默认
只进事件流，`CONDITION` 读不到（这就是"判断 status == 200 但永远走 False"的成因）。要让判断生效，
在**节点上**写 `"outputs": {"status": "status"}`——键是变量名，值是结果里的取值路径（空串 = 整个结果，
`data.id` 逐层下钻），目标变量必须先在 `variables` 里声明。路径取不到时会直接报错并列出可用键。

工具调用失败**不会**走 `CONDITION` 的 `False` 边，而是让整图中止；要兜底就用 `TRY` 包住可能失败的
节点，补偿边写 `"type": "error"`，指向人工或降级分支。

参数表由 `ir.validation.REQUIRED_PARAMS` 单点维护，改表即改契约；新增 `NodeKind` 时
`tests/test_ir_schema.py::test_required_params_cover_all_kinds` 会强制你同步登记。

### 4. `variables` 语义：声明式

```json
"variables": {
  "n":     { "type": "int", "default": 0 },
  "total": { "type": "int", "default": 0 }
}
```

- **A4 引擎**据此建立初始变量环境（`default` 作为缺省输入值）；
- **C 的校正页**据此自动生成输入控件（int → 数字框，str → 文本框）；
- 运行时由 `INPUT` 节点写入的同名变量会覆盖 `default`。

### 5. 三档使用姿势

```python
from ir import load_graph, parse_graph, parse_graph_soft, diagnose_payload

# ① 严格：存档读取、执行前、生成代码前 —— 结构错直接抛
graph = load_graph("tests/fixtures/ir/odd_even.flow.json")

# ② 软校验：C 的草稿存档（画到一半）+ B 的 LLM 修复循环 —— 不抛异常
graph, errors = parse_graph_soft(payload)      # errors: list[str]
errors = diagnose_payload(payload)             # 只要错误、不要对象；永不抛异常

# ③ 序列化：对外 JSON 一律走 to_dict()，边字段名是 from
graph.to_dict() == graph.model_dump(by_alias=True, mode="json")
```

命令行：

```bash
python -m ir --dump-schema                      # 重新生成 ir/flow_graph.schema.json
python -m ir --check a.flow.json b.flow.json    # 校验存档，[ OK ] / [ FAIL ] + 错误码
```

### 6. 变更流程

1. 增字段：提 PR 说明用途 → A 审核 → 更新本文件与 `flow_graph.schema.json` → 群公告。
2. 改字段名 / 类型 / 语义：**禁止**。确需变更走 `schema_version` 升主版本 + 全员同步。
3. 每次改完必须跑：`pytest tests/test_ir_schema.py -q`（含 schema 与模型一致性校验）。

## 协作与质量门禁

### 分支与提交

- `main` 只放**可运行**版本；开发一律 `feat/<模块>-<姓名>`，如 `feat/engine-solren`。
- 提交信息：`feat(engine): 完成 DAG 并行调度` / `fix(ui): 修复变量表刷新`。
  作用域取值：`ir` `engine` `input` `llm` `ui` `storage` `ci` `docs`。
- 每天至少一次合并到 `main`，合并前 `python main.py check` 必须全绿。

### 三道门禁

| 门禁 | 位置 | 触发 | 拦什么 |
|---|---|---|---|
| 本地钩子 | `.githooks/pre-commit` | `git commit` | ruff 告警、pytest 失败 |
| CI | `.github/workflows/ci.yml` | push main / PR | 3.12 环境下的 pytest + ruff + 密钥泄露 |
| 文件归属 | `.github/CODEOWNERS` | PR | 自动指派负责人 review |

首次配置（每人各一次）：`git config core.hooksPath .githooks`
紧急绕过：`git commit --no-verify`（事后必须在群里说明原因）。

### 密钥与素材纪律

- LLM key 只写 `.env`（已忽略），`.env.example` 只放变量名。
- CI 会扫 `sk-…` / `ghp_…` 形态的字符串，命中即失败。
- 单文件 ≤ 10MB，素材放 `assets/examples/`，不入 Git LFS（MVP 阶段不值得引入）。

### 关于分支保护（重要）

本仓库是 **Private + 免费计划**，GitHub 不支持对私有库开启经典分支保护规则
（需 Pro / Team）。因此 `main` 的"不可直推"只能靠纪律，不能靠平台强制。
若比赛要求转为 Public，转公开后可在 **Settings → Rulesets** 里补上
「禁止直推 main + 必须 CI 通过」。

## 节点注册表与 handler 契约

**文件**：`ir/registry.py`（映射与元数据）｜ `engines/handlers/`（实现）｜ **负责人**：成员 A

### 职责划分（谁都不许越界）

| 层 | 负责 | 位置 |
|---|---|---|
| **handler** | 单节点语义：赋值、求值、调工具。**不决定下一步去哪** | `engines/handlers/*.py` |
| **解释器** | 下一步、分支选边、`max_steps`、事件流 | `engines/execution_engine.py`（A4） |
| **调度器** | 并行批次、拓扑序、汇合、重试 | `engines/workflow_scheduler.py`（A6） |
| **注册表** | `kind → handler` 映射、节点元数据、未注册报错 | `ir/registry.py` |

### handler 签名（冻结）

```python
def handle_xxx(node: Node, ctx: ExecutionContext) -> Any:
    """返回节点产出。分支节点（CONDITION/WHILE/FOR）返回 bool。"""
```

`ExecutionContext` 是一个 `Protocol`（`variables` / `inputs` / `assign()` / `evaluate()`），
A4 的上下文实现无需继承。**handler 不自己做循环**——`WHILE` 只返回条件 bool，
每轮由解释器回到该节点重新求值，这样才有逐步事件、`max_steps` 才能兜住死循环。

### 执行配额与事件流上限（D10）

两个参数管同一件事的两面，**别混**：

| 参数 | 默认 | 含义 | 超限后果 |
|---|---|---|---|
| `EXEC_MAX_STEPS` | `100000` | 最多走多少步 | 报错中止（`StepLimitExceeded`） |
| `EXEC_MAX_EVENTS` | `20000` | 最多记多少条回放事件 | **执行继续**，只停止记录（`events_truncated=True`） |

`max_steps` **不是死循环判定阈值**，只是"配额"。早期给 1000 的代价很实在：
「求和 1..1000」是 3 节点 × 1000 轮 ≈ 3007 步，会被判成"疑似死循环"——
一个完全正确的程序报了个吓人的错。所以超限消息现在写成
「可能是死循环，也可能是循环次数超过配额」，并直接告诉你调哪个变量。

事件流为什么要截断：每步都带一份变量快照。15 万步能留下 69 MB 对象，
而存活容器一多，GC 分代回收会把总耗时从 1.8 s 拖到 12.7 s（实测），
页面看起来就像卡死。截断到 2 万条后同一张图 1.5 s 跑完、峰值 8 MB。
回放页会把"实际走了 N 步、只保留前 M 步"写清楚。

复跑压测（大图四关 + 长循环，`--check` 超阈值非零退出）：

```bash
.venv\Scripts\python.exe tools\bench_core.py --check
```

### 使用

```python
from engines.handlers import load_default_handlers
from ir.registry import get_handler, DEFAULT_REGISTRY

load_default_handlers()                       # 幂等，加载 15 种内置 handler
DEFAULT_REGISTRY.assert_all_registered(graph)  # 执行前校验，缺 handler 会列出节点 id
handler = get_handler(NodeKind.PROCESS)        # 未注册时抛 UnregisteredNodeKind
```

未实现 handler 的报错长这样（不会静默返回 `None`）：

```text
[registry] 图 'tool_demo' 中有 1 类节点没有 handler：TOOL_CALL（节点：call）。
  提示：先调用 engines.handlers.load_default_handlers()，或为这些类型补充 @register(...) 实现。
```

### 节点元数据（单一来源）

`NODE_META` 提供每个节点的中文名、分类、可用 domain、必填参数参考。
**必填参数不另维护**，直接取 `ir.validation.REQUIRED_PARAMS`；两者不一致会被测试拦下。
C 的节点面板与工作流表单应从这里取数据，不要自己写死一份。

```bash
python main.py kinds                    # 全部 15 种：中文名 / 分类 / domain / 必填参数 / handler 状态
python main.py kinds --domain workflow  # 只看工作流可用的 13 种
```

### 当前实现状态

| 状态 | 节点 |
|---|---|
| 已实现 | 控制流 8 种：`START`、`END`、`INPUT`、`OUTPUT`、`PROCESS`、`CONDITION`、`WHILE`、`FOR` |
| 已实现 | 工作流 7 种：`SUBFLOW`、`PARALLEL`、`JOIN`、`TOOL_CALL`、`HUMAN`、`WAIT`、`TRY` |

`get_handler()` 对 15 种全部可取（A3 验收），15 种 handler 现在都有实现（A4 控制流 / A6 工作流）。

## 执行引擎（A4）

### 分层与边界

| 层 | 负责 | 文件 |
|---|---|---|
| handler | **单节点语义**：赋值、求值、调工具。条件类返回 bool | `engines/handlers/*` |
| 解释器 | 下一步去哪、分支选边、`max_steps`、事件流 | `engines/execution_engine.py` |
| 调度器 | 并行批次、拓扑序、汇合、重试 | `engines/workflow_scheduler.py`（A6） |

handler **不做循环、不决定下一步**：`WHILE` 只返回条件 bool，循环由解释器把执行流带回循环头，
这样每一轮都能产生事件，也才能被 `max_steps` 兜住。

### 事件流契约（C 的可视化页只认这个）

每访问一个节点产生一条 `StepEvent`，`step` 从 1 连续递增：

| 字段 | 含义 | 界面怎么用 |
|---|---|---|
| `step` | 第几步 | 时间轴序号 |
| `node_id` / `kind` | 当前节点 | 高亮画布上的节点 |
| `action` | `进入` / `执行` / `判断` / `结束` | 选图标 |
| `variables` | **该步结束时的变量深拷贝快照** | 刷新变量表 |
| `result` | 节点产出（判断节点是 bool） | 气泡显示 |
| `next_node` | 下一步去哪（末步为 None） | 画"走到哪了" |
| `status` / `message` | `success` / `failed` + 一句人话 | 红色标记失败节点 |

**快照是深拷贝**：界面回放时每条事件看到的是"当时的变量"，不是最终值。

### 错误策略

- **结构性错误直接抛异常**：没有 START、节点没注册 handler、domain 与执行器不匹配——调用方用错了。
- **运行期错误进 `ExecutionResult`**：表达式写错、缺输入、分支选不到边——返回 `success=False`，
  事件流保留到出错那一步，`error` 里带节点 id，界面能高亮。
- **handler 内部的真 bug 不吞**：只捕获 `EngineError`，`RuntimeError` 之类照常抛栈，便于调试。

### 表达式语言（A4 定稿，B5 生成代码必须对齐）

图里的表达式来自 LLM / 手绘识别，是不可信输入，因此**不使用 `eval`**：
`str → ast.parse → 逐节点白名单校验 → 自己递归求值`。

| 类别 | 允许 |
|---|---|
| 字面量 | int / float / str / bool / None，list / tuple / dict / set |
| 算术 | `+ - * / // % **`（幂指数 ≤ 64） |
| 比较 | `== != < <= > >= in not in`（支持链式 `1 < x < 10`） |
| 布尔 | `and or not`（短路，返回操作数，与 Python 一致） |
| 三元 | `a if cond else b`（惰性） |
| 下标 | `x[i]`、切片 `x[a:b:c]` |
| 函数 | `abs/all/any/bool/float/int/len/max/min/range/round/sorted/str/sum` |

**刻意不支持**：属性访问、方法调用、lambda、推导式、f-string、`*args/**kwargs`、`:=`、位运算。
赋值语句（`PROCESS`）只允许单变量赋值：`total = total + i`、`i += 1`、`a = 1; b = 2`；
链式赋值、元组解包、属性/下标赋值都会带"该怎么写"的提示报错。

```bash
python main.py run tests/fixtures/ir/sum_to_n.flow.json -i n=4   # 逐步事件流
python main.py run tests/fixtures/ir/odd_even.flow.json -i n=7 --json   # 给界面联调
```

## 工作流调度（A6）与工具适配器（A7）

### 一句话模型

**反复求"哪些节点可以跑了"，把这一批一起跑掉，再重新求。**
不引入常驻队列、不做优先级排序——DAG 的语义足够用，
而且每批结果都落成一条 `StepEvent`，C 的回放逻辑与流程图**完全一致**。

| 概念 | 流程图（A4） | 工作流（A6） |
|---|---|---|
| 推进方式 | 一次一步，沿边跳 | 一批一步，同批并发 |
| 并行 | 不支持（多出口报错） | `PARALLEL` 多出口 → 同批线程池并发 |
| 汇合 | 无 | `JOIN`：等前驱"完成或跳过" |
| 异常 | `success=False` 中止 | `TRY` + `type="error"` 边补偿后继续 |
| 重试 | 无（演示不需要） | `node.retry.times` + `fixed`/`exponential` |

### 状态机与三条判定规则

```text
PENDING ──(所有入边前驱 DONE)──▶ READY ──▶ DONE
   │                               │
   │(失败 / 分支没走)              └──▶ FAILED（TRY 补偿 或 整体中止）
   ▼
SKIPPED（branch: 可合并继续 / failure: 下游跟着死）
```

1. **条件分支**：`CONDITION` 未选中的 conditional 边被"封锁"，下游自然 SKIPPED，
   出现 `status="skipped"` 事件，界面可以把分支灰掉；
2. **汇合**：多入边 + 至少一路 DONE 就 READY —— 条件分支灰掉一路，汇合点照样走得到；
3. **异常补偿**：`TRY` 执行前预计算"保护范围"（正常出边可达、且不被 error 分支共享的节点）。
   范围内节点失败 → 范围剩余节点 SKIPPED、error 边解锁、补偿分支执行；
   与补偿分支共享的节点（汇合点、收尾节点）**不会被跳过**，否则补偿跑完回不到主干。

### 工具适配器（A7）

`TOOL_CALL` 只写 `params: {"tool": "http", ...}`，**不直接 import requests**：

| 适配器 | 用途 | 参数 |
|---|---|---|
| `echo` | 原样返回，测试 / 演示用，零 IO | `value` / `args` |
| `delay` | 延时（上限 10s，返回实际等待） | `seconds` / `ms` |
| `http` | HTTP 请求 | `url` / `method` / `headers` / `json` / `timeout` |
| `subflow` | 调用另一张图（等价 `SUBFLOW` 节点） | `ref` / `flow_id` / `inputs` |

三道闸门：只允许 http/https（拒 `file://`）、`HTTP_ALLOWED_HOSTS` 非空时按域名后缀白名单、
超时取 `params["timeout"]` 或 `HTTP_TIMEOUT`。失败统一抛 `AdapterError`，
由调度器决定"重试 / 补偿 / 中止"。自定义适配器：

```python
from engines.tool_adapters import register_adapter
register_adapter("webhook", my_fn)   # my_fn(node, ctx) -> Any
```

### 人工审批（A6 降级版，别当成完整实现）

`HUMAN` 节点**不做进程内挂起**——没有持久化执行状态就没有可靠的唤醒机制，假装支持只会更糟。
当前语义是"要么已批，要么报未完成"：

1. `inputs["approve_<节点id>"]` 有值 → 按它判定（界面审批后重跑，推荐）；
2. 没有则看 `params["auto_approve"]`（默认 `true`，事件里标注"演示模式自动通过"）；
3. 判为否 → 返回 `success=False`，`error` 里写明节点 id 与 `approve_<id>=true` 提示。

### 子流程

```python
AppService().execute(workflow, {"n": 5}, subflows={"sum": sum_graph})
```

`SUBFLOW.params.ref` 在 `subflows` 里查图；`inputs` 里写 `"$n"` 表示取当前变量，
否则当字面量；`output_var` 可把子图 outputs 整体写回变量。嵌套上限 10 层，防循环引用。

## 逻辑诊断（A8）

**文件**：`engines/logic_validator.py` ｜ **入口**：`AppService.validate(graph)` ｜ **负责人**：成员 A

### 三套编码各管一段（不许串味）

| 前缀 | 模块 | 回答的问题 | 违规表现 |
|---|---|---|---|
| `Sxxx` | `ir/validation.py` | 作为**数据结构**是否自洽 | 构造 `FlowGraph` 时抛 `ValidationError` |
| `Exxx` | `engines/logic_validator.py` | 作为**程序**能否跑通 | 返回 `list[Issue]`，**永不抛异常** |
| — | `engines/errors.py` | 跑起来才发现的错 | 进 `ExecutionResult.error` |

### 错误编码表

| 编码 | 含义 | 严重度 | 典型修复 |
|---|---|---|---|
| E001 | 断路：非 END 节点没有出边，流程无法继续 | error | 连一条出边，或把它改成 END |
| E002 | 不可达：从 START 遍历不到（死代码） | warning | 从主干连边过来，或删掉 |
| E003 | 出口异常：分支缺 True/False；流程图非分支节点多出口；判断两侧同一目标 | error / warning | 分支补成对；分叉改 CONDITION |
| E004 | 死循环：环上节点都到不了 END；`WHILE` 条件恒真；工作流成环 | error | 环里加一条通往 END 的出口 |
| E005 | 表达式错误：语法错、白名单外语法、变量未声明、赋值目标非法 | error | 按白名单重写；检查变量名拼写 |

> `E002` 与「判断两侧同一目标」是 deliberate 的 **warning**：图能跑，只是没意义，
> 不该拦住演示。其余一律 `error`——`has_errors()` 为真时界面应禁用「运行」。

### 为什么不用执行就能判出来

- **断路 / 不可达**：纯图遍历，与输入无关；
- **死循环**：先求「能到达 END 的节点集合」，落在集合外还成环的必然永远出不去。
  条件取值静态不可知，所以**会退出的环一律不报**——诊断宁可漏报，也不能把
  `while i <= n` 判成死循环；
- **表达式**：`ast.parse` + 白名单遍历（复用 A4 的 `validate_expression` /
  `validate_assignment`），全程**不求值**，所以 `x = 1 / 0` 不算错。

变量名集合取「`variables` 声明 ∪ 任何节点写入」的并集，与执行顺序无关，
`total = total + i` 只要图里某处给过初值就不会误报。

### 用法

```python
from engines.logic_validator import has_errors, summarize, validate_graph

issues = validate_graph(graph)          # 空列表 = 通过
if has_errors(issues):
    print(summarize(issues))            # "2 个错误 / 1 个警告"
for issue in issues:                    # 已按 (编码, 节点 id) 排序
    print(issue.code, issue.node_id, issue.message, issue.suggestion)
```

```bash
python main.py validate tests/fixtures/ir/sum_to_n.flow.json          # 表格输出
python main.py validate logs/broken.flow.json --json                  # 给界面联调
```

退出码：`0` 无 error（可能有 warning）/ `1` 有 error / `2` 图读不进来。

### 与执行引擎的口径一致

诊断判出来的问题，执行时一定会以对应形式失败——两边不是各写一套：

| 诊断 | 执行时的对应失败 |
|---|---|
| E003 流程图多出口 | 解释器 `_route`：`A4 仅支持单出口` |
| E004 死循环 | 真跑下去会撞步数配额（`StepLimitExceeded`）。**反之不成立**：撞上限也可能只是循环次数多，见「执行配额与事件流上限」 |
| E005 表达式错 | handler 包装成 `NodeExecutionError`，进 `ExecutionResult.error` |

## 测试与覆盖率（A10）

**当前**（2026-11-24，多语言生成 + 连线路由后）：收集 1162 条（1159 passed / 3 skipped），覆盖率 **88.49%**（阈值 70%，写在 `pyproject.toml`）。
三个 skip 是设计内跳过：活体模型用例（`E2E_LLM=1` 才跑）、Paddle OCR 真模型用例（`RUN_OCR_TESTS=1` 才跑），
以及**缺工具链的多语言用例**——本机没装 gcc / javac / node 时，`test_code_targets.py` 的对应用例显式 skip 而不是假装通过。

> A10 交付时是"369 条 / 93%"——那时只统计引擎与 IR。后来界面层、AI 通道、
> 存档都进了同一个分母，数字下降是**统计范围变大**，不是质量变差：
> 未覆盖的大头是 `inputs/` 的 CV/VLM 分支（要 GPU 与网络，只在 `.venv-cv` 里跑）。

```bash
pytest -q                                   # 只跑测试
pytest -q --cov --cov-report=term-missing   # 带覆盖率；低于 70% 以非零码退出
```

CI 与本地钩子都跑 `pytest --cov`，所以覆盖率是**会红的门禁**，不是给人看的数字。

### 统计口径

`[tool.coverage.run] source = ["."]` + `omit = tests/ data/ logs/`。
不写 `source` 时，coverage 会把解释器或宿主注入的模块（例如沙箱的 `sitecustomize.py`）
也算进分母，覆盖率会被稀释到 75% 左右，失去参考价值——踩过一次。

### 三条测试纪律

1. **不碰网络**：`http` 适配器用假的 `requests.request` 顶替，验三道闸门
   （scheme / 域名白名单 / 超时）而不发真实请求。依赖网络的测试会在别人的网络环境里
   随机变红，那时没人分得清是代码坏了还是网坏了。
2. **不启界面**：`ui` 子命令只测「`interface/app.py` 未就绪」这条降级路径。
3. **坏数据用 `tmp_path` 现场造**：不往 `tests/fixtures/` 里塞非法图，
   那个目录是 A2 的验收样例，必须全部合法。

### 文件分工

| 文件 | 钉住什么 |
|---|---|
| `test_cli.py` | 七个子命令能跑 + 返回码契约（0 成功 / 1 业务失败 / 2 图读不进来） |
| `test_contracts.py` | `AppService` 签名逐参数冻结、**门面不许再出现 `NotImplementedError`**（AST 判定）、`ir` 惰性重导出 |
| `test_service_matrix.py` | **A9 联调矩阵**：每张样例图过四关（诊断/执行/代码生成/测试生成）+ 生成代码与解释器对撞 + 存档 roundtrip |
| `test_context.py` | 初始化优先级、类型转换、快照深拷贝（回放错乱就是这里漏的） |
| `test_tool_adapters.py` | echo / delay / http 边界与 `AdapterError` 统一包装 |
| `test_logic_validator.py` | A8 五类编码 + 合法图零误报 + 诊断不执行表达式 |
| `test_config.py` | 环境变量非法值回落、布尔词表、逗号列表 |

> `test_contracts.py` 里的 `PENDING` 表到 A9 已经**清空并上了锁**：非空会直接红。
> 反向守卫是 `test_no_public_method_still_raises_not_implemented`（AST 查 `raise
> NotImplementedError` / `_todo(...)`），谁再往公开方法里塞"未实现"都躲不过。
> 历史原因：这张表本来靠"人工登记到期"来防"静默返回 None"，但登记本身也可能漏。

## 三条铁律

1. **接口不改名、不改字段**：`FlowGraph / Node / Edge / StepEvent` 已冻结，新增字段走 PR + 群公告。
2. **每个文件只有一个负责人**（见契约文档第 10 节）。
3. **跨模块只通过 `services.AppService` 调用**，不 import 别人的内部实现。

## 约定速查

- 序列化：`graph.to_dict()`（= `model_dump(by_alias=True, mode="json")`），文件后缀 `.flow.json`。
- 校验：`load_graph` 严格 / `parse_graph_soft`、`diagnose_payload` 宽松；schema 只管结构，逻辑归 A8。
- 执行结果：界面只消费 `ExecutionResult.events`（按 `step` 回放）。
- 后端模块 import 时不得有副作用（不建连接、不读文件、不建目录）。
- 公共函数必须有类型注解 + 一句 docstring。
