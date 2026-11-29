# Sketch2World

用户用手绘、文字或可视化工作流表达逻辑 → 统一 `FlowGraph` IR → 生成可运行 Python 程序 → 逐步执行 → 自动诊断与测试。

> 本仓当前状态：**D14 最终验收已过**（门面整合 A9、真实服务切换 D9 均已接通）。
> 引擎（A4/A6/A7）、逻辑诊断（A8）、AI 通道（B1~B12）、界面七页（含设置）与存档（C1~C8）均已连通，
> 默认服务是「真实门面 + 失败降级」，降级会在侧边栏计数显示。
> 全量测试 1584 passed / 3 skipped；26 例畸变矩阵已进 CI。演示彩排：`python main.py demo --check`。
> 分工与接口契约见 [`docs/team/成员B.md`](docs/team/成员B.md)、[`docs/team/成员C.md`](docs/team/成员C.md)，
> 以及本 README 的「IR v1.0 冻结契约」一节（原《Sketch2World_三人分工与接口契约.md》未入库，已不再引用）。
> **这套系统现在做不到什么、为什么刻意不做**：见 [`docs/已知边界.md`](docs/已知边界.md)
> （117 条：17 条已修留档 + 98 条刻意不做 + 2 条等 IR v2，每条都给验证命令 —— 别信文档，去跑一遍）。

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

> **2026-11-29：这个环境已从本工作区删除（省 237MB）**，因为手绘链路近期不再改动。
> 下面是从零重建的完整步骤——要用之前照着建一遍即可（约 3 分钟）。
> 删除后 `tests/test_sketch_robustness.py` 等 cv2 相关用例会 skip，主链路不受影响。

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

### 读出来的字不对？先看"读图策略"

手写标签读错，根因不在后处理，在**一开始用哪条通道读字**。两条路的实测差距：

| 通道 | 做法 | 耗时 | 同一张手稿的文字结果 |
|---|---|---|---|
| `fast` | 本地 PaddleOCR 按框认字 | 5~15 秒 | 「登录」→「登院」、「注册」→「注题」、「是否安装校验」→「星否安装控验」 |
| `accurate` | 整张图交给视觉模型读结构 + 文字 | 20~60 秒 | 标签基本逐字正确，结构 29 节点 / 38 边 |

关键教训是**OCR 的置信度不能用来筛可疑格子**：上表里读错的「星否安装校验」自评 0.94，
读对的「登录」只有 0.91 —— 分数高低与对错无关。所以没有"只复核低分节点"这条中间路，
只能整体选通道。

现在的默认是 `accurate`（`SKETCH_READ_MODE`，也可在「设置 → 读图模型」里切换）：

- 没配 `VLM_API_KEY` 时**自动回落** `fast`，离线 / CI 行为不变；
- 送图分辨率默认 1800（原 1400 会把 20px 的手写字压糊），`VLM_MAX_SIDE=0` 表示原图直送；
- 识别完在结果面板列「建议核对这几格」：模型自评低的、以及**模型与本地 OCR 读法差得远**的
  —— 后者说明两条路至少错了一条，正是值得人看一眼的地方。

```bash
# 命令行上看同一张图两条通道的差别
SKETCH_READ_MODE=fast     python main.py ...
SKETCH_READ_MODE=accurate python main.py ...
```

诊断摘要存在 `AppService.last_read_report` 上（不是写进 `FlowGraph`）：它是"这一次识别"
的过程信息，跟图一起存档会让下次打开时指着已经改好的格子说"这格有问题"。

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

### 往返一致性：图 → 码 → 图，必须回到同一张图

"两条链路各自有测试"不等于"它们互为逆运算"。生成器少抄一条边、读入器多补一个分支、
C 目标把 `<=` 写成 `<`——任何一处都不会被现有测试抓到，因为**两边都没错，错的是往返**。

门禁把它做成一条可断言的不动点性质：

```text
skeleton(parse(emit(G))) == skeleton(G)
```

**骨架是什么**：不是源码文本，也不是节点 id 序列，而是控制流与语句序列的**语言中立渲染**：

```text
S total = 0
S i = 1
WHILE i <= n
    S total = total + i
    S i = i + 1
}
OUT total
```

骨架由 `engines/code_generator.py` 的 `_FlowchartEmitter` **自己产出**——遍历逻辑不重写
第二遍，只换一个 `Target`（`_SkeletonTarget`）把"长什么样"换成"是什么"。`<=` 两侧的括号、
C 的 `(total + i)`、布尔字面量的写法，全在这一层被 `ast.unparse` 抹平。加一门语言、改一次
汇合点判定，骨架与真代码永远同步。

**比什么、不比什么**（不比的部分都有理由，不是漏做）：

| 维度 | 比 | 理由 |
|---|---|---|
| 分支方向（True/False 各走哪边）、循环嵌套 | **比** | 写反了图能跑、语义反了，是最危险的一类 |
| 条件 / 循环 / 赋值表达式（归一化后） | **比** | `(i <= n)` 与 `i <= n` 是同一件事 |
| 入参契约（`entry_inputs`） | **比** | 输入由函数签名承载，不进算法段 |
| 文件头 / 命令行解析 / 变量声明 | 不比 | 那是**包装**，图上没有"解析 argv"这个节点 |
| 节点 id / 坐标 / 变量类型 | 不比 | 与语义无关；类型 IR 本来就不承载（#30） |

```bash
python main.py roundtrip                 # 全部内置图 × 五门语言：26 通过 / 14 跳过 / 0 不一致
python main.py roundtrip 图.flow.json --lang c,java
```

**跳过不是通过。** 14 格读不回来，全部有据可查且逐格写进白名单：12 格是目标语言发不出
动态容器（C/Java/JS 的列表，边界 #35），2 格是 C 打印布尔要用 `?:`、而读入子集不认三目。
`tests/test_roundtrip.py` 把白名单钉成"多一格少一格都红"——**静默跳过等于没有门禁**。

界面上的入口是「诊断与报告 → 代码生成」：选好语言生成代码，**紧跟着**就是这张证明卡
（绿 = 通过 / 灰 = 没验成并给出原因 / 红 = 逐行列出不一致）。卡放在代码下面而不是单开一页，
因为它证明的对象就是上面那段代码。

**门禁自己会红吗？** 会。四个负向用例用"篡改生成物"模拟真实故障：`i <= n` 改成 `i < n`、
两个分支的内容互换、少一条赋值、条件里的 `n` 换成常量——每一种都必须被抓到，且报出第几行：

```text
python: 不一致（1 处）
  · 第 3 行：图里是 `WHILE i <= n`，读回来是 `WHILE i < n`
```

少一条 `total = 0` 时最先报的反而是入参契约（`total` 变成"得从外面传"）——比"第 1 行不一样"
更根本的说法，所以契约差异固定排在最前。

### 最小复现：把"30 个框里有一处错"缩成"这 4 个框里有一处错"

诊断能告诉你 `E004 从 START 出发到不了任何 END`，但不会告诉你**是哪个环出不去**。
用户面对 9 个框的图，看到的是一句结论加一堆框——所以让它自己找最小反例：

```bash
python main.py minimize 坏图.flow.json --out 最小复现.flow.json
```

```text
累加 1 到 n：最小复现只剩 4 个节点（原 9 个，省掉 5 个）仍能复现「E004 从 START 出发到不了任何 END」
剩下的框：start、body、inc、end
省掉的框：in_n、init_total、init_i、loop、out_total
试删次数：15（每次都要重新解析 + 重新诊断）
```

这就是图版 **delta debugging**：反复"删掉一点东西，看问题还在不在"，直到**再删一个就不复现**
（1-minimal）。两个动作，都在**边上**动手，一个表达式都不改：

| 动作 | 干什么 | 出现场景 |
|---|---|---|
| `bypass` | 把节点绕过去：所有入边接到所有出边 | 用户多画了一个"算中间值"的框 |
| `drop` | 直删节点与边 | `bypass` 之后变成孤立的残枝 |

判据（oracle）**不新造**：静态问题用 `logic_validator` 的错误编码集合，运行期问题用
`execution_engine` 的错误文本。每次试删后都重新 `parse_graph`，所以给用户的子图**一定是合法图**
——比不给建议更糟的，是给一张结构非法的图。上限 240 次试删（边界 #55），
防止病态图烧掉整个页面。

界面入口：「诊断与报告 → 逻辑诊断」底部的「缩到最小复现」（有错误时才出现）。
默认关着——缩图要反复试删，几十个节点就是几百次校验。

### 自动出题：题从用户的图里长出来，答案由引擎跑出来

大多数教学产品的题库是**人工编好、答案写死**的。这里反过来：
出题对象就是用户自己刚画的那张图，答案由执行引擎算，所以**图一改题就跟着变**，
不存在"题库过期"；答案也不可能写错——它是跑出来的。

```bash
python main.py quiz 图.flow.json              # 默认不给答案（发题给学生时别把答案一起发）
python main.py quiz 图.flow.json --show-answers
```

```text
1. 〔读结果〕当 n = 2 时，这张图最后输出什么？（填值即可）          答案：3
2. 〔数次数〕当 n = 5 时，条件为 `i <= n` 的那个循环，循环体执行了几次？  答案：5
3. 〔补条件〕把图里那个循环（节点 `loop`）的条件补回来：在 n = 5 时要让它仍然输出 `15`  答案：i <= n
```

三类题都由**同一次执行**派生，口径一致：输出取 `ExecutionResult.outputs`，
循环次数取事件流里循环头的访问次数减一（最后一次判断是"不成立、往出口走"，不算执行）。

**填空题是重点，也是唯一需要判分的题型**：把它换成一个"填空题"，学生交上来一个条件，
**塞回图里真跑一遍**，比输出。

| 学生写 | 判定 | 依据 |
|---|---|---|
| `i <= n` | 对 | 原条件 |
| `n >= i` | 对 | 等价写法 |
| `i <= n - 1` / `i < n` | 错 | 输出 10，图给的是 15 |
| `1 / 0` | 错 | 跑不通（原话给原因，不甩栈） |

字符串比做不到这件事，而"能执行"正是这个项目免费提供的能力。判分**永不抛**：
答错、写崩、空着，都返回 `ok=False` 加一句人话依据（"你的条件输出 10，图给的是 15"）。

两个坑都踩过并修掉了：① 边界值集合的第一个是 `0`，在 `n = 0` 上问"循环跑几次"答案恒为 0，
补条件也能靠一个恒假条件蒙对——所以出题**按步数挑输入**（`8 <= steps <= 80` 取最大者），
让循环真的转起来；② 循环节点的 `label` 常常直接写着条件本身（`i <= n ?`），
照抄 label 就等于把答案印在题干上——检测到条件出现在 label 里就改显示节点 id。
（残留盲区见边界 #58，属于"只在一个输入上判"的通病，已如实登记。）

界面入口：「诊断与报告 → 出题自测」。

### 灵感 → 能跑的程序：把"人话功能"展开成流程

用户画了一张图，框里写着「注册」「登录」——他要的不是一张图，是**这件事到底做不做得成**。

以前这里会判 `E005 PROCESS 只认赋值`：它把"人话功能"当成了错误。现在的态度反过来：
**把「人话功能」当成待补全的功能，展开成能跑的流程，当场跑一遍**。

**这条链路只走命令行**（`prove` 子命令）—— 界面上不再为它单独开一页。

```bash
python main.py prove 我的想法.flow.json --out 展开后.flow.json
```

```text
用户中心：部分可实现
  骨架跑通了（17 步），但有 1 个功能还是占位：下单。
  展开：展开 3 个功能：2 个有真逻辑，1 个是占位（下单）
    · 注册        规则    10 框  输入：user、pwd
    · 登录        规则    6 框  输入：复用已有输入
    · 下单        占位    2 框  输入：复用已有输入
  试跑输入：user='demo123'、pwd='demo123'
  输出：注册成功、登录成功、下单：占位
```

**五段结论。** 因为"跑通了"、"想法实现了"、"跑出了我要的结果"是三件事：

| 结论 | 什么情况 | 为什么必须单独存在 |
|---|---|---|
| **可实现** | 每个功能都有真逻辑，诊断干净，跑到底 | — |
| **部分可实现** | 跑到底了，但有功能是占位，或描述里的条件没被采纳 | 骨架通了是真进展，算成"不可实现"会埋没它；算成"可实现"就是骗人 |
| **不可实现** | 诊断有 error 或执行抛错 | 要指到那个框，而不是一句"失败" |
| **已验证** | 每条用例都跑出了它的期望输出 | 这是"能跑"和"跑对"的分界。不给期望值，系统只能证明骨架通（边界 #62） |
| **部分验证通过** | 有的用例通过、有的不符或跑不通 | 一条过一条不过时，说"已验证"是骗人、说"不可实现"是埋没——必须能把两件事同时说出来 |

**给一句话描述：`注册：密码至少 8 位`**（用全角或半角冒号切分功能名与描述）。
描述只认两类，认不出的**直接报错、不猜**：

| 写法 | 翻译成 | 说明 |
|---|---|---|
| `密码至少 8 位` / `密码不少于 6 位` | `len(pwd) >= 8` | 固定句式白名单 |
| `用户名不能为空` / `密码非空` | `len(user) >= 1` | 光杆句式 |
| `len(pwd) >= 8` | 原样使用 | 直接写表达式，要过引擎白名单 |
| `先校验再存库` | ❌「描述里这段我读不懂：『先校验再存库』」 | 散文不收。`先校验再存库` 在语法上是个合法变量名——放过去它就是个恒真的布尔条件，静默失效 |

多条用 `，` / `、` / `and` 串起来。描述里的条件是**追加**在默认规则上（加严），
不是整条替换——替换会让某个问过的输入变成"从未使用"，往返门禁立刻红（见下）。

**给一条期望输出，就升级成"可验证"**：

```bash
python main.py prove 想法.flow.json -i user=alice -i pwd=abcdefgh --expect 登录成功
# 用户中心：已验证
#   跑出「登录成功」，与你给的期望一致（命中的是 f_login_show 那条输出）（15 步）
```

**给多条用例，就逐条对照**（`-c "输入|期望"`，可重复）：

```bash
python main.py prove 想法.flow.json \
  -c "user=alice,pwd=abcdefgh|注册成功" \
  -c "user=alice,pwd=abc|密码太短"
# 用户中心：已验证
#   2 条用例：2 条通过。每一组输入都跑出了你要的结果。
#   验收用例（2 条用例全部通过）：
#     1. 〔通过〕user=alice、pwd=abcdefgh → 注册成功
#        输入 user='alice'、pwd='abcdefgh' → 输出 注册成功
#        跑出「注册成功」，与你给的期望一致（命中的是 f_n0_show 那条输出）（15 步）
```

为什么值得多写几行：**一条用例只证明一条路径**。注册的两个分支是相反的结论
（密码够长 → 注册成功；太短 → 密码太短），只验一条等于只验了一半 —— 而且恰好是
最容易通过的那一半。用例状态有四种，只有第一种算"验过"：

| 用例状态 | 含义 | 算通过吗 |
|---|---|---|
| `通过` | 给了期望，且跑出的某条输出与它相等 | ✅ |
| `不符` | 跑到底了，但没有一条输出等于期望 | ❌ 会把"期望什么、实际什么"一起写出来 |
| `跑通` | 这条用例**没给**期望 | ➖ 只证明这组输入跑得下去，**不算验过结果** |
| `跑不通` | 这组输入把程序跑挂了 | ❌ 那一条自己背锅，不连累别的用例的结论 |

口径写清楚：**命中任意一条输出就算过**（一张图可能输出"注册成功""登录成功"两行，
用户常常只想验其中一句）；期望不符时把"你期望什么"和"实际跑出什么"一起摆出来。
给了 `-i` 就按你给的跑，**没给的变量仍然补试跑值**——早期只给 `pwd` 时 `user` 退回空串，
分支莫名其妙全走失败侧，这个坑有测试守着。`-c` 与 `-i / --expect` 混用会直接拦下来
（返回码 2），不去猜调用方想用哪个。

**还会告诉你哪条路没走过。** 跑完顺手做一次分支覆盖：把**图里的分支**和**用例走过的路径**
对齐，直接点名没走到的那些 —— 不是给一个百分比了事。

```text
  覆盖：分支 2/4 走到
    来源：自己写的 1 条 / 靠补的 1 条 / 只有试跑 0 条 / 没人走过 2 条
    ✅ 判断 pwd_len >= 6 and name_len >= 1 的 True 分支 → msg = '注册成功'（第 1 条）
    ❌ 判断 pwd_len >= 6 and name_len >= 1 的 False 分支 → msg = '密码太短'（没人走过）
    ✅ 判断 login_ok 的 True 分支 → msg = '登录成功'（第 2 条 · 补的）
    ❌ 判断 login_ok 的 False 分支 → msg = '请先注册'（没人走过）
    这几条路一条用例都没走过：… 给它们各写一条用例，才算真的验过。
```

"走过哪条边"是**执行器自己记的**（每个事件都带 `next_node`），不需要二次执行、
也不用在表达式里埋点。**覆盖不改变结论**：走漏一条分支不会把"已验证"改成别的 ——
一旦覆盖率能左右结论，用户就会为了刷绿去凑用例，而它的用处恰恰是告诉你"还有哪儿没验"。
没写用例时那一次试跑也算一条路径（标成「试跑」），所以第一次点开就能看到
"你就这么一条输入，一半的分支都没走过"。

**看板要分账：分支是谁走到的。** `4/4 走到` 有两种来历 —— 4 条用例都是你自己想的，
或者其中 2 条是系统按没走到的分支补出来的。后者不是坏事，但**是两回事**：补出来的输入
是机器为了"踩到那条边"挑的，业务上还有没有别的等价输入（空值、超长、重复提交）它不知道。
混在一个 4/4 里，用户会以为"我自己想全了"。所以每条路径都记着 `origin`：

| origin | 谁挑的输入 | 看板上算 |
|---|---|---|
| `user`（默认） | 你自己写的用例 | 你写的用例走到的 |
| `witness` | 系统按没走到的分支补的 | 靠补出来的走到的 |
| `trial` | 系统试跑（还没写用例） | 只有试跑走到 |

一条分支只要被你自己的用例走过就算你的；只在补出来的用例里出现过，就明说"靠补的"
（`第 2 条 · 补的`）。**这不是扣分**，是把话说全 —— 它照样证明那条边被走到了。

**"靠补的"那一栏还能变成一个动作：这几条换成我来挑输入。** 看板说"这几条是机器挑的"，
可下一步得用户自己想到"那我该换一组"；想到了他也不一定知道往哪儿填（补出来的行看着挺完整）。
点一下，那几行的输入被清空、只留**目标分支**：

```text
第 2 条 · 输入（你来挑）
  目标：走到「判断 pwd_len >= 6 and name_len >= 1 的 False 分支 → msg = '密码太短'」
  —— 填一组输入再跑，它来核对
```

填完再跑，它当场核对：走到目标分支 → `✅ 走到了目标分支`；走到别的路 →
`❌ 这组输入走的是另一条路（判断 … 的 True 分支）`。**从"机器给答案"变成"机器出题"**：
机器替你选过一次输入了，第二次该你来；核对仍然交给真执行，不是"看起来像"。

清空之后那几行连用例都不算（两格都空），覆盖会掉下去 —— 这很诚实：**你自己还没走**。
不想填、只想留着原来的建议，直接重新点「给这几条分支补用例」就回来了。

**"没人走过"之后还有半步。** 覆盖把话说到了"这条分支没人走过"就停了，用户下一步仍得
自己想该写什么输入 —— 而且多半猜错：决定走哪条边的是 `pwd_len`，由 `len(pwd)` 算出来，
中间隔着两个框。所以还能再点一下：**替你试**。每条建议都对应一次真实执行，
那条边确实被踩到了（不是按类型瞎给一个值）。

```text
  补出 1 条
    · 覆盖 判断 pwd_len >= 6 and name_len >= 1 的 False 分支 → msg = '密码太短'
      输入 user='demo123'、pwd='a' → 现在跑出来：密码太短
      对得上就把它抄进期望；不对，那正是它要帮你找出来的 bug。
```

```bash
python main.py suggest 想法.flow.json -c "user=alice,pwd=abcdefgh"   # 只给没走过去的那条找输入
python main.py suggest 想法.flow.json --save  skeletons.cases.json   # 每条分支一行，写成骨架
```

三条自我约束，一条比一条重要：

1. **期望永远留空**（状态是「跑通」不是「通过」）。按现在的程序把输出抄成期望，
   那条用例永远会绿 —— 等于自己给自己盖章；
2. **不改变任何已有结论**，它只多给几条待改的用例；补出来的用例带着 `origin=witness`，
   跑完在看板上单独一栏（"靠补出来的走到的"），不会混进"你写的用例走到的"；
3. **试不出来就说试不出来**：`x >= 10` 之后再问 `x < 5`，那个 True 分支任何输入都到不了，
   这时该改的是图，不是用例 —— 工具能证明"走得到"，不能证明"走不到"，所以措辞是
   "我试了 N 组没走到"，而不是"这条分支是死的"。

**用例攒多了就存成文件**（`.cases.json`，纯文本、能进版本库、能手改）：

```json
{
  "version": 1,
  "graph": "用户中心",
  "cases": [
    {"label": "密码够长", "inputs": {"user": "alice", "pwd": "abcdefgh"}, "expect": "注册成功"},
    {"label": "密码太短", "inputs": {"user": "alice", "pwd": "abc"}, "expect": "密码太短"},
    {"label": "覆盖 …False 分支", "inputs": {"pwd": "a"}, "expect": "", "origin": "witness"}
  ]
}
```

`origin` 可选，**只在不是 `user` 时写出来**（文件干净，人改的时候不会被一堆 `user` 呛到）。
它不影响任何判定，只影响看板分账；缺省当 `user` —— 宁可少标一条，也不把你想出来的用例
说成机器补的。写成别的值（`"robot"`）不会被悄悄当默认：那是"以为标上了"，看板的账会假。

```bash
python main.py cases 我的用例.cases.json          # 只校验文件，不跑图（出错时一秒分清是谁的问题）
python main.py prove 想法.flow.json --cases-file 我的用例.cases.json
python main.py prove 想法.flow.json -c "…|…" --save-cases 我的用例.cases.json   # 把这次的用例存下来
```

顶层也接受**裸数组**（`[{…}, {…}]`，脚本生成的多半是这种）。`label` 是给人看的备注。
**读不懂就报错**：坏 JSON 报行列、错在第几条就报第几条、字段名打错、`expect: true`
（布尔在界面上显示为「真」，写 `true` 永远不可能命中）、空文件、0 条用例 —— 一律拒收。
悄悄跳过一条的后果是"导入了 30 条、跑了 29 条"，而用户以为验全了。

**怎么展开**：每个功能块按功能名匹配规则，生成一段流程（问输入 → 计算 → 分支 → 输出），
再**内联**拼进主图。

| 认识的功能 | 展开成什么 |
|---|---|
| 注册 / 登记 | 问 user、pwd → 判密码长度与用户名非空 → 分支给"注册成功/密码太短"，并记下 `registered` |
| 登录 / 认证 | 复用已给的账号密码 → 查 `registered` → 给"登录成功/请先注册" |
| 校验 / 检查 | 取一个值 → 判长度 → 给"校验通过/不通过" |
| 计算 / 汇总 | 读 n → 循环累加 → 输出和 |
| **其他** | **占位**：输出「XX：占位」，跑得通但功能没实现 |

**为什么内联而不是引用子图**：IR v1.0 已冻结，而 `SUBFLOW` 被 S007 挡在 flowchart 之外。
内联的代价是图变大（每个功能多 6~10 个框），好处是展开后是一张**普通合法流程图**——
能诊断、能执行、能回放、能出码、能过往返门禁，既有链路一个都不用改，用户也能接着改。

**三条不许糊弄的规矩**（各有测试守着）：

1. **认不出就点名占位**，不能编一段看着像那么回事的代码 —— 否则用户以为验证过了，实际只跑了个空壳；
2. **混用写法直接拒绝**：既有功能框又有判断框时，展开必然丢掉那些判断框。
   悄悄丢掉用户画的东西是最坏的失败，所以宁可拒绝并说"先统一成一种写法"；
3. **同一个输入不问第二次**：注册问过 `user`/`pwd`，登录就复用；用户自己画的「输入 n」也保留在链首。

**试跑值不用声明里的 `default`**：默认值常常是 0，而 0 让循环一次都不进，跑通了也证明不了什么。
按类型给"看得出东西"的值（int→5、str→`'demo123'`、bool→真）。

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

### 论文插图：技术路线图交给渲染器，不交给画图软件

论文里的"技术路线图"和程序流程图是两种东西：流程图是**一条路径**，路线图是**阶段 × 通道
的矩阵**（谁在第几步做了什么）。这类图用 Visio 画一次，改一个病例就要重画一遍；用
matplotlib 画，嵌套卡片和中文折行全靠手算坐标。所以这里做成**数据 → 图**：

```bash
python main.py roadmap data/examples/sketch2world.roadmap.json
# ✓ 已生成 data\examples\sketch2world.svg
#   5 张表头 · 3 列 × 4 行 · 画布 1680×2245
#   外观 sunset-band-pill-bar（阶段带式）
#   按 17.0cm 宽印刷 → 17.0×22.7cm，正文约 6.3pt

python main.py roadmap 我的图.roadmap.json --cm 24 --width 2400 -o 图3_技术路线.svg
```

#### 界面里也有一页：左侧「技术路线图」

不想敲命令就用它。这一页和流程图那几页**不在同一条链路上**（路线图讲"这件事分几步"，
流程图讲"程序怎么跑"），所以是独立入口，不是「诊断与报告」里的一个标签页。

四个控件、两个出口：

| 控件 | 作用 | 注意 |
|---|---|---|
| 内容 | 选 `data/examples/` 里的示例，或上传自己的 `.roadmap.json` | 上传稿的贴图路径按**项目根目录**解析（上传文件没有"所在目录"） |
| 外观 | `auto` / 主题名 / 全名（18 套） | `auto` 就是按内容指纹挑，改一个字的标题才会换样 |
| 印刷宽度 | 5~60cm，决定印出来多大 | **不影响**画布坐标，也不是"字号旋钮"（见下一节） |
| 预览 | iframe 里等比铺满的 SVG | 走 iframe 是为了保住内联的胶图，markdown 的清洗器会把它摘掉 |

出口是「下载 SVG」（进 Word / LaTeX）和「下载 spec」（机器改文字 / 复现用）。
**人改字不用绕出去**：预览上方有「✏️ 改文字（逐格编辑，结构不变）」，图题、行标题、
每格正文 / 要点、参数框都能直接改，改完预览和导出立刻跟着变，不用下载 JSON 再上传。
能改的只有文字 —— 列数、行数、外观、贴图由模板钉死，要换结构就重新生成或换模板。
（这条链路的图不进「人工校正」页：那页只操作程序执行语义的 FlowGraph，管不到论文插图。）

页面会在两种情况下当面报警，而不是等你导出后才发现：正文 `< 6pt`、整图 `> 24cm`（A4 一页放不下）。

页顶还有一条「贴一段想法 / 传一张草稿 → 生成路线图」的通道。默认模板下拉是
**「AI 自动做新模板（推荐）」**：模型先按这份内容**设计一套新骨架**（几列、几行、表头卡、
参数框、结论带），骨架落盘到 `data/templates/generated/` 并登记 catalog，然后由
`roadmap_writer` 往骨架里填内容，最后交给渲染器出 SVG。库里现成的模板退为参考样例和
手动备选；模型不可用或给的骨架不合法时，会退回现成模板并在横幅里写明原因。
模型若给出超过 4 列 / 9 行的骨架，会收敛到上限（占位文字不丢用户内容），而不是整张作废。

内容全在 JSON 里，改文字不用碰 Python：

```jsonc
{
  "title": "…", "subtitle": "…", "print_cm": 17,   // print_cm 决定印出来多大
  "panels":  [{ "kind": "agent", "accent": "blue", "title": "影像科", "chips": ["CT"] }],
  "columns": [{ "title": "手绘通道", "accent": "blue" }, …],   // 1~4 列
  "rows":    [{ "number": 1, "title": "感知解析",
                "cells": [{ "header": "手绘：", "paragraphs": ["…"], "chips": ["…"] }] }],
  "footer":  { "left_title": "…", "center": "FlowGraph IR", "right_title": "…" }
}
```

`cells[i]` 永远落在第 i 列（少给就补 `None`，不必硬塞占位文本）。**输出是矢量 SVG**：
放大不糊、正文可选中可替换、Word / LaTeX / PPT 直接插，不需要 300dpi 位图那套。

#### 最容易想反的一条：字多大，只跟"印多宽"有关

版式内部所有尺寸都按画布宽度等比缩放，所以：

```
正文磅数 = 11 × 印刷宽度(pt) / 840        ← 跟 spec 里的 width 无关
```

实测：同一份 spec，`width` 从 800 改到 2400，**正文磅数一个都不变**——`width` 只是坐标精度。
想让字变大只有两条路：`--cm` 调大，或者减一列 / 减一行（内容少了，同样的宽度才容得下更大的字）。

| 印刷宽度 | 整图尺寸 | 正文 | 判断 |
|---|---|---|---|
| 8.4cm（单栏） | 8.4 × 9.8cm | 3.1pt | 不可用，会打出预警 |
| 17cm（双栏） | 17.0 × 19.9cm | 6.3pt | 整页插图，本仓默认 |
| 24cm | 24.0 × 28.1cm | 8.9pt | 舒服，适合答辩海报 |

上表的整图尺寸按**矩阵式**算。同一份内容换个版式，宽度不变但高度会变：阶段带式每行多一行
标签，同样 17cm 宽下是 22.5cm 高（示例图那套 sunset 阶段带式是 22.7cm），比矩阵式高 13~14%。
排版时留位置要按实际版式量，别照抄这张表。正文磅数只跟印刷宽度有关，换版式不影响字号。

`body_pt < 6` 时命令会直接告警——不是"建议"，是印出来真的看不清。

#### 放不下时的退让顺序是固定的

自动缩字号会让同一条表头上出现三种字号，一眼就看出"排版坏了"。所以退让按固定次序走，
每一级都有回归用例（`tests/test_diagram.py`）：

1. 表头副标题：药丸内右对齐 → 落到药丸下面 → 标题折行（药丸跟着长高）；
2. 卡片标签（chips）：**换行，绝不丢**（早先版本超宽直接 `break`，标签会安静消失）；
3. 行首标题：折两行，不压到第一张卡片上；
4. 内容放不下：图变高，不缩字。

配色在 `diagram/palette.py` 一个文件里，改色不用碰渲染器。四主色是**按灰度印刷挑的**：
转成黑白后明度必须拉开（紫 0.40 < 蓝 0.42 < 绿 0.55 < 橙 0.62），只靠色相区分的配色
（红/绿同明度）一印成黑白就糊成一片。

#### 外观不雷同，但不是随机的

"每个人的图长得不一样"最省事的做法是渲染时随机挑一套配色。这里**没有**这么做，因为那样
同一份 spec 每出一次图就换一个样：改完正文重出一张，前后两张图像两个人画的，论文里图号
对不上、答辩时被问"这张和上文那张是一套吗"。

风格由**内容指纹**决定，`sha256(标题 + 列名 + 行名 + 副标题)` 在人工筛过的 18 套组合里挑一套：

- 同一份内容 → 永远同一个外观（可复现，重出不跳变）；
- 不同内容 → 落到不同组合（实测 10 份不同标题散到 7 套；18 套渲染结果两两不同）；
- 想强制某个外观 → spec 里写 `"style": "forest"`，指纹不再参与。

```bash
python main.py roadmap --list-styles                      # 18 套组合 + 从哪来
python main.py roadmap 我的图.roadmap.json --style ocean   # 只写主题名：取该主题第一套
python main.py roadmap 我的图.roadmap.json --style sunset-band-pill-bar
```

`--style` 还接受 `{"theme": "ocean", "rail": "bar"}` 这种筛选写法（在主题内挑第一个匹配的组合）。
出图时会打印选中的是哪一套（`--json` 里是 `style` / `layout` 两个字段）。

**变化的是模板，不只是颜色。** 只换色相的话，两张图布局一模一样，一眼还是一套模板。所以
18 套 = 6 主题 × 3 版式，每个组合还带四个形状维度（表头 / 行首 / 卡片 / 箭头）：

| 版式 | 长什么样 | 什么时候选它 |
|---|---|---|
| `matrix` 矩阵式 | 左侧编号行首，右侧列，行间画箭头 | 阶段多、通道少（最像"表格"的一种） |
| `swimlane` 泳道式 | 每列一条通栏泳道，行间虚线分隔 | 通道之间要"顺着看下来"的对比 |
| `band` 阶段带式 | 每行一条通栏色带，阶段名在带内左上 | 阶段少、每阶段内容多 |

**组合是清单，不是排列。** 不是所有搭配都好看（"无边框卡片 + tint 底"会糊成一片），
所以候选是 `LOOKS` 这张**人工筛过的 18 条**，指纹只在清单里挑，代码不自由组合。全部 18 套
都有回归用例（能出合法 SVG、两两不同、颜色过 WCAG AA、四槽色相相差 ≥25°）。

#### 从"矩阵图"到"实验方法流程图"：五个零件

上面那套是"阶段 × 通道"的矩阵图。实验方法流程图（protocol / graphical abstract）要的是
另一种东西：**每一步画几个装置、旁边标参数、遇到判断分叉、贴一张真实的电泳胶图**。
这靠换配色做不出来，得加零件：

| 零件 | 写法 | 画出来是什么 |
|---|---|---|
| 装置链 | `cells[i].steps: [{icon, label, sub}]` | 一排小图标 + 说明，图标之间自动加小箭头；放不下就换行，**不丢环** |
| 参数框 | `rows[i].note: {title, items}` | 行右侧的淡色注解框（浓度 / 转速 / 时长这种"查得到的条件"） |
| 行内分叉 | `cells[i].branch: {question, yes, no}` | 菱形 + 问句 + "是/否"两条去路 |
| 真实影像 | `cells[i].image: {path, caption, width}` | 等比贴图 + 细边框 + 图注，base64 内联进 SVG |
| 装置图标库 | 48 个名字，`python main.py roadmap --list-icons` | 试管 / 摇床 / 离心机 / 电泳槽 / 色谱柱 / 96 孔板 / 小鼠 / 显微镜… |

```jsonc
{
  "columns": [{ "title": "操作流程" }],           // protocol 图用 1 列，一行一步
  "rows": [{
    "number": 1, "title": "诱导表达", "subtitle": "Induction",
    "cells": [{ "steps": [
      { "icon": "tube_rack", "label": "过夜菌 1:100 转接" },
      { "icon": "shaker",    "label": "37℃ 摇培至 OD600 0.6" }
    ]}],
    "note": { "title": "培养条件", "items": ["LB（含 50 μg/mL 卡那霉素）", "IPTG 0.5 mM"] }
  }]
}
```

完整可跑的示例：`data/examples/protocol.roadmap.json`（9 步、含分叉与胶图）。

两件必须知道的事：

1. **图标是手写矢量，不是生成的图。** 48 个图标在 `diagram/glyphs.py`，每个是十来个
   (形状, 语义角色) 的组合，颜色由主题决定。写错名字**不报错**，会画成一个小圆点——
   所以先 `--list-icons` 看一眼，别靠猜。
2. **贴图只认 PNG / JPEG，且只贴你自己的图。** 编出来的"胶图"审稿人一眼看穿；
   而"把实验照片贴进来"正是这类图存在的意义。图会 base64 内联，SVG 自包含 ——
   发给导师、传投稿系统都不会少一张。

**密度是要付代价的。** protocol 图的信息量是矩阵图的 3~5 倍，9 步 + 参数框在 17cm 宽下
正文只有 6.3pt，整图 29.5cm 高、A4 竖排一页放不下（命令会直接告警）。要么拆成两张，
要么按 A4 横排/单页大图整幅缩印——那样字会跟着变小，是同一件事的两面。

## 目录结构


```text
.
├── main.py                     # 启动入口：check / ui / roadmap / version
├── config.py                   # 全局配置（懒加载，import 无副作用）
├── services.py                 # 服务门面 AppService（A9 已整合完毕，界面唯一接缝）
├── docs/                       # 文档：已知边界 / 演示手册 / 界面说明 / team 归档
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
│   ├── roundtrip.py            # ★ 往返门禁 B15：骨架由发射器本身产出（换 Target 不重写遍历）
│   ├── minimize.py             # ★ 最小复现 B16：bypass / drop + 1-minimal（判据复用诊断与执行）
│   ├── quiz.py                 # ★ 自动出题判分 B17：题由图派生，填空按"塞回去真跑"判
│   ├── blueprint.py            # ★ 功能图 → 可运行程序 B18：人话功能展开成流程并试跑
│   ├── coverage.py             # ★ 分支覆盖 B18：用例走过的路 vs 图里的分支，点名没走到的
│   ├── witness.py              # ★ 补用例骨架 B18：给没走到的分支试一组真能走到它的输入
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
│   ├── app.py                  # ★ 入口：页面路由 + 侧边栏 + 一行切真实服务（C1）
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
│   ├── execution_page.py       # 执行回放：单步 / 自动播放 / 图上高亮（C6）
│   ├── ds_view.py              # ★ 运行期结构视图：栈 / 队列 / 堆 / 链表（跟随当前步）
│   ├── settings_page.py        # 设置：模型接口 / 密钥 / 运行参数，保存即生效（C10）
│   ├── report_page.py          # 诊断 / 测试 / 代码 / 导出（C7）
│   └── roadmap_page.py         # ★ 技术路线图页：选内容 → 选外观 → 预览 → 下载 SVG / spec
├── diagram/                    # ★ 论文插图：技术路线图 spec → 矢量 SVG（不依赖 matplotlib / 浏览器）
│   ├── palette.py              # ★ 颜色基元：Tone（main/line/tint/deep）+ 对比度 / 色相 / 压暗
│   ├── theme.py                # ★ 外观：内容指纹 + 18 套筛过的组合（6 主题 × 3 版式）
│   ├── spec.py                 # ★ 数据模型与校验：Panel / Column / Row / Cell / Step / Branch / Note / Figure
│   ├── glyphs.py               # ★ 48 个手写装置图标（100×100 坐标，颜色跟主题走）
│   └── svg.py                  # ★ 排版引擎：三种版式、CJK 折行、两级高度预算、箭头与图标
├── storage/
│   ├── project_store.py        # ★ 项目存档 save / load / list / delete（C8）
│   └── case_store.py           # ★ 验收用例文件 .cases.json 的读写与严格校验
├── tests/                      # 单测
│   ├── test_ir_schema.py       # IR 契约测试（42 条，含 S001~S011）
│   ├── test_registry.py        # 节点注册表契约（A3）
│   ├── test_expression.py      # 表达式白名单：正向子集 + 必须拒绝的语法
│   ├── test_execution_engine.py # 解释器：事件流 / 快照隔离 / 死循环 / 边界
│   ├── test_workflow_scheduler.py # 调度器：并行 / 汇合 / 重试 / 补偿 / 审批
│   ├── test_logic_validator.py  # ★ A8 验收：5 类错误全中 + 合法图零误报
│   ├── test_cli.py             # ★ main.py 子命令与返回码（0/1/2）
│   ├── test_context.py         # 变量环境：初始化优先级 / 类型转换 / 快照隔离
│   ├── test_tool_adapters.py   # ★ 适配器：echo / delay / http 三道闸门（不碰网络）
│   ├── test_contracts.py       # ★ 门面签名冻结 + ir 惰性重导出
│   ├── test_config.py          # 环境变量解析与非法值兜底
│   ├── test_interface_mock.py  # ★ 门面签名逐方法一致 + 降级记账 + 骨架代码诚实性
│   ├── test_interface_components.py # ★ SVG 布局 / NaN 清洗 / 文件名 ASCII 化
│   ├── test_interface_pages.py # ★ 页面冒烟：AppTest 真跑各页 + 关键交互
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
│   ├── test_case_store.py      # ★ 用例文件：往返一致 / 三种写法 / 读不懂就报错
│   ├── test_skeleton.py        # 骨架冒烟测试
│   ├── test_diagram.py         # ★ 技术路线图：spec 校验 / 不越界 / chip 不丢 / 印刷字号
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
│   ├── 界面说明.md             # 七页使用说明 + 设计取舍（C）
│   ├── 已知边界.md             # ★ 系统做不到什么 / 为什么不做 / 怎么验证（D13，权威口径）
│   └── 演示手册.md             # ★ 12 分钟脚本 / 三种故障应急 / PPT 提纲（D11）
└── logs/
```

## 角色说明书

三个人各一份，**独立可读**：只拿到自己那份也能开工，也是交给 AI 助手的完整上下文。

| 角色 | 文件 | 内容 |
|---|---|---|
| 成员 A（核心引擎） | 契约文档第 5.1 节 + 本 README「IR v1.0 冻结契约」 | IR、解释器、DAG 调度、诊断、门面 |
| 成员 B（AI 与生成） | [`docs/team/成员B.md`](docs/team/成员B.md) | 文字/手绘 → IR、代码生成、测试生成、LLM 封装 |
| 成员 C（界面与交付） | [`docs/team/成员C.md`](docs/team/成员C.md) | 四个页面、存储、素材与演示 |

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

## 后台执行：切页不打断、进度看得到

**问题**：Streamlit 的脚本是单线程、一次交互跑一整遍。执行 / 读图若在脚本线程里阻塞，
用户一按侧边栏就触发新 rerun，当前脚本被打断 —— 表现成"我刚跑的东西不见了"，
十几秒的读图尤其明显。

**做法**（`interface/runner.py`）：把阻塞调用丢进工作线程，页面只做"提交"和"轮询"。

- 引擎侧：`ProgramInterpreter.run(..., on_event=cb)` 每步推一次事件，**按 50ms 节流**，
  失败步不节流；收尾必推一次（整张图跑得比 50ms 还快时，界面才不会停在"第 1 步"）。
- 门面侧：`AppService.execute(..., on_event=...)` 是 keyword-only 的可选参数，不传即老行为
  （CLI / 测试里大量这种调用）。
- 界面侧：侧栏常驻一张任务卡（fragment 每秒轮询），**任何页面都看得见**"执行「xx」· 第 42 步 · 3.1s"，
  点一下跳回对应页面；执行页 / 上传页在任务未完成时只画进度卡，跑完自动把结果收进会话。

线程边界只有一条，但必须守住：**工作线程里不许碰 `st.*`（含 `st.session_state`）**。
线程只写 `Job`（自带锁），页面读 `job.snapshot()` 拿快照，结果由页面取走放进会话。

```python
# 提交
runner.submit("exec", runner.KIND_EXECUTE, graph.name,
              lambda job: svc.execute(graph, values, on_event=job.progress))
# 轮询（页面每次渲染）
if job := runner.take("exec"):        # 已完成 → 摘下来取结果
    st.session_state["result"] = job.peek()
```

回归锁在 `tests/test_runner.py`（提交不阻塞 / 结果只取一次 / 失败带原始异常 / 取消落在下个节点前 /
连点不重复跑）与 `tests/test_interface_pages.py` 的「后台任务」三条。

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

**当前**（2026-11-25，分支覆盖 + 补用例骨架 + 看板分账 + 换成我来挑之后）：收集 **1477 条（1474 passed / 3 skipped）**，
`ruff` 全绿，覆盖率阈值 70%（写在 `pyproject.toml`）。
上一次完整 `--cov` 统计是 2026-11-24 的 **88.49%**（1162 条时）；这两轮新增的
`coverage.py` / `witness.py` / `case_store.py` 自带 63 条用例，但没有重跑覆盖率——
这台机器上 `--cov` 会写 `.coverage.*` 临时文件，被环境的删除保护拦下来了。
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
| `test_cli.py` | 子命令能跑 + 返回码契约（0 成功 / 1 业务失败 / 2 图读不进来） |
| `test_contracts.py` | `AppService` 签名逐参数冻结、**门面不许再出现 `NotImplementedError`**（AST 判定）、`ir` 惰性重导出 |
| `test_service_matrix.py` | **A9 联调矩阵**：每张样例图过四关（诊断/执行/代码生成/测试生成）+ 生成代码与解释器对撞 + 存档 roundtrip |
| `test_roundtrip.py` | **往返一致性门禁**：全部样例 × 五门语言逐格验（跳过白名单多一格少一格都红）+ 四个篡改用例证明门禁会红 |
| `test_minimize.py` | **最小复现**：真的缩了、缩完还是同一个错误码、子图仍然合法（能 `parse_graph`）+ 坏输入不缩 |
| `test_quiz.py` | **出题判分**：题目确定性、题干不泄答案、等价写法算对 / 边界差一位判错、判分永不抛 |
| `test_blueprint.py` | **功能图 → 程序**：人话功能被识别、占位必须点名、同一输入不问两次、混用写法拒绝而非丢框、展开后图能过往返、覆盖不改变结论 |
| `test_coverage.py` | **分支覆盖 + 看板分账**：边从 `next_node` 还原、没走到的分支被点名、无数据不算齐全、截断要跟着报、补出来的单独一栏 |
| `test_witness.py` | **补用例骨架**：建议里的输入再跑一次必须真踩到那条边、期望永远是空、被挡住的分支如实报"试不到"、跑挂的输入不当建议、补的带 `origin=witness` |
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
