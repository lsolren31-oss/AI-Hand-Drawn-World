# 两周排期（D1–D14）

> 与《Sketch2World 三人分工与接口契约》第 5、6 节一致，编号可直接对应。
> 用法：勾选即完成；每天 21:00 前同步一次，顺手核对这份清单就是全部进度。

## 关键里程碑

- [x] **D1** IR 冻结（A2 已交付，`0fa3319`）
- [x] **D4** 执行引擎能逐步跑出事件流 → C 的可视化页可真实联调（A4 已交付）
- [x] **D7** 诊断 + 代码生成可用 → 比赛案例可演示（A8 诊断 + B5/B6 代码生成均交付，A9 用 5 张样例图交叉验证：生成代码与解释器结果一致）
- [x] **D9** Mock 全部切真实服务 → 端到端打通（默认服务已是真实门面 + 兜底，降级在侧边栏可见）
- [x] **D14** 最终验收（2026-11-22 复跑：`demo --check` 三案全过 / `pytest` 853 passed、覆盖 87.69% / 26 例畸变矩阵 26/26）
- [ ] **D14** 录制 Demo（待录，需本机录屏）

---

## 成员 A · 核心引擎

- [x] D1 · A1 项目骨架、依赖、目录（`requirements*.txt`、`config.py`、目录树）
- [x] D1 · A2 冻结 IR schema（`ir/flow_ir.py`、`ir/validation.py`、两个示例图、JSON Schema）
- [x] D2 · A3 节点注册表（`ir/registry.py`，按 kind 取 handler，未注册报错清晰）
- [x] D3 · A4 flowchart 解释器（顺序 / 判断）
- [x] D4 · A4+ A4 循环 + 事件流跑通（**里程碑**）
- [x] D5 · A6 DAG 调度器（拓扑 / 并行 / 汇合）
- [x] D6 · A7 工具适配器 + 重试（http / delay / subflow）
- [x] D7 · A8 逻辑诊断 + 单测（5 类错误全中，`engines/logic_validator.py`）
- [x] D8 · A9 门面整合 + 与 B 联调代码生成（8 个方法全部接线，`tests/test_service_matrix.py` 五图四关全通）
- [x] D9 · 与 C 联调真实执行可视化（默认服务换成真实门面 + 失败兜底；`test_interface_pages.py` 用真实服务跑通执行回放与 3 万步长循环）
- [x] D10 · 边界修复 + 性能（步数配额 1000→10 万、事件流截断 2 万、`tools/bench_core.py` 压测）
- [x] D11 · 演示支持、异常处理（三案清单 + `main.py demo` 四关彩排 + 演示手册与应急话术）
- [x] D12 · A10 回归测试（覆盖率 ≥ 70%：实测 93%，369 条）
- [x] D13 · 修 bug（边界收敛成 `docs/已知边界.md` 共 29 条：11 条已修留档 + 17 条刻意不做 + 1 条等 IR v2；顺手修掉骨架代码里的 `TODO` 误导文案、页眉编号 `02b`、以及 `界面说明.md` 里重复的已知限制表）
- [x] D14 · 最终验收（`main.py demo --check` 三案全过；`pytest` 853 passed / 2 skipped、覆盖 87.69%；`tools/bench_core.py --check` 退出 0，9 万步 1.04s / 8.3MB）

## 成员 B · AI 与生成

- [x] D1 · 环境 + B1 LLM 客户端封装（`llm/client.py`）
- [x] D2 · B2 输出 schema + few-shot（`llm/schema.py`、`llm/prompts/`）
- [x] D3 · B3 文字 → IR（flowchart）
- [x] D4 · B3 单测 + 10 条中文样本
- [x] D5 · B5 代码生成（flowchart）
- [x] D6 · B6 代码生成（workflow）
- [x] D7 · B7 测试生成 + 验证（`TestReport`，含 A4 真实引擎交叉验证）
- [x] D8 · B8/B9 图像预处理 + 形状检测
- [x] D9 · B10 OCR 接入
- [x] D10 · B11/B12 边检测 + 手绘 → IR 整合
- [x] D11 · 识别准确率调优（规范样本 ≥ 80%）
- [x] D12 · few-shot 扩充（8 条，覆盖全部 15 种节点类型）
- [x] D13 · 修 bug（手绘识别"读懂"这一层：并联分支不再被硬串成一条链——孤岛与"缺出口"的节点就近配对、判断节点优先，配不上的按分支末端收尾；多路分叉先删冗余边、其余铺成二叉判断链 `_converge_fanout`；无 OCR 时用文字块聚类落位；读图默认关思考链 90~130 秒 → 12~17 秒。回归锁 `tests/test_sketch_structure.py`）
- [x] D14 · 最终验收（26 例畸变矩阵 26/26；`test_sketch_robustness.py` 真跑不 skip；OCR 模型 / 活体模型 2 例按设计跳过，不算缺口）

> D8~D11 的验收口径：在 `.venv-cv`（3.12 + `opencv-python-headless` + `numpy<2`）里跑
> `pytest tests/test_parser.py tests/test_sketch_robustness.py`，手绘用例不得 skip；
> 主 venv 缺 cv2 时会自动跳过，跳过状态不算验收通过。形状分类当前 15/15
> （5 类 × 3 种缩放，合成规范样本）。

> 畸变压测（2026-11 补）：`tools/stress_sketch.py` 的 26 例畸变矩阵（缩放 / 旋转 /
> 笔宽 / 手抖 / 噪声 / 模糊 / 低对比 / 透视 / 虚线 / 弧线 / 箭头大小 / 实心 / 组合）
> 曾只有 73% 通过，且存在**整条链路卡死**。修完后 26/26 全通，回归锁在
> `tests/test_sketch_robustness.py`。复跑入口：
>
> ```bash
> .venv-cv\Scripts\python.exe tools\run_matrix.py        # 逐例子进程 + 超时，出结果表
> .venv-cv\Scripts\python.exe tools\stress_sketch.py     # 单进程版本 + --save 存失败图
> ```
>
> ✅ 矩阵已进 CI（2026-11-22）：`ci.yml` 的 `sketch-chain` 作业在 pytest 之后多跑一步
> `python tools/run_matrix.py`，任一例 FAIL 即非零退出。**仍然不放进 pytest**——单例卡死
> 要能归因到具体变体，进程内跑只会整体超时、看不出是哪一例。
>
> 历史教训：D14 前复跑发现"实心"一例已跌到失败（填充块通道 ≥3 个就接管，涂黑的框只被
> 它认出 3 个）。已修成"两条通道谁认得多用谁"，并把这一例钉进
> `test_sketch_robustness.py`。这正是矩阵必须自动跑的原因：靠人记得"验收前重跑"不可靠。
>
> 进 CI 前先修掉一个必然踩的坑：`run_matrix` 结尾无条件写 `logs/matrix_result.json`，
> 而 `logs/` 不入库，干净检出里没有该目录 → 26 例全过也以 `FileNotFoundError` 退出 1。
> 已改为写前 `mkdir(parents=True, exist_ok=True)`，并在"移走 logs/"的条件下实测 exit 0。

## 成员 C · 界面与交付

- [x] D1 · C1 页面骨架与路由 + C2 Mock 服务（`interface/app.py` 六页路由；`mock_service.py` 已是"真实门面 + 兜底"）
- [x] D2 · C3 上传页（`upload_page.py`：图片 / 文字 / 手动建图三条入口；实时拍照入口已按需求移除）
- [x] D3 · C4 人工校正页（`editor_page.py`：节点 / 边 / 变量三表 + 实时预览 + 结构体检）
- [x] D4 · C6 执行可视化页（`execution_page.py`：单步 / 自动播放 / 失败事件定位）
- [x] D5 · C5 表单式工作流搭建器（~~`workflow_builder.py`~~；2026-11-29 该功能已整体移除，仅留历史记录）
- [x] D6 · C7 诊断报告页 + 测试报告页（`report_page.py` 四页签）
- [x] D7 · C9 三个案例素材收集（`assets/examples/cases.json` + `tests/fixtures/ir/`）
- [x] D8 · C8 项目保存 / 加载（`storage/project_store.py`，修掉"刚存的排第二"）
- [x] D9 · Mock 切换真实门面（真实门面 + 兜底，降级记账并在侧边栏显示）
- [x] D10 · 全页面串联 + 联调（`test_interface_pages.py` 六页冒烟 + `main.py demo --check` 一键四关）
- [x] D11 · C10 演示脚本 + PPT（`docs/演示手册.md`：12 分钟脚本、三种故障应急、8 页提纲）
- [x] D12 · UI 打磨（时间轴窗口化、SVG 自然尺寸 + 横向滚动、页眉编号统一、状态卡降级提示）
- [ ] D13 · 演示彩排（命令四关已过：`demo --check` / `pytest` / 矩阵 / `check`；手册 §1 的界面三处手点待人工确认）
- [x] D14 · 最终验收（六页路由与保存/加载随全量测试通过；`test_interface_pages.py` 六页冒烟全绿）
- [ ] D14 · 录制 Demo（待录）

---

## 验收后追加（D14 之后，2026-11-22）

> 原排期已收口。这一节记"验收之后加的东西"，不混进 D1–D14，免得翻清单的人
> 以为当初就排了这些。

- [x] **B14 · 代码 → 流程图**（`inputs/code_reader.py`，`ast` 解析，零新依赖）
      教学子集：赋值 / `if-elif-else` / `while` / `for range` / `input` / `print` / `return`；
      `break` / `continue` / `try` / 类 / 属性访问 / f-string / 推导式 一律 `CodeReadError` 带行号。
      验收：`tests/test_code_reader.py` 35 条，含 **round-trip 语义等价**（图 → 代码 → 子进程跑，
      结果与原代码一致）；门面新增 `create_from_code`，签名冻结在 `test_contracts.py`；
      边界记在 `docs/已知边界.md` §2.3 #23（只支持子集）与 #24（来源标成 manual）
- [x] **C · 上传页第 4 个页签「粘贴代码」**（`upload_page.py`）
      转不动时原话展示行号 + 三条绕法，且**不放任何图进会话**；
      `MockAppService.create_from_code` 明确**不降级**（编一张假图比报错危险）
- [x] **C · 执行回放页「数据结构」视图**（`interface/ds_view.py` + `execution_page.py`）
      栈 / 队列 / 堆 / 链表四种，放在图下面整行（右栏 1/3 宽会挤成一团）。
      识别顺序：显式 `variables[name]["structure"]` → 形状（节点表）→ 变量名；认不出一律不画。
      高亮来自**与上一步快照的差值**（新元素绿、值变了黄、出栈在 caption 里说），
      不猜"刚才 push 了谁"——引擎事件里没这个语义，猜出来的高亮等于造假。
      内置三个示例：`stack_bracket`（栈）/ `heap_insert`（堆）/ `linked_max`（链表），
      侧边栏「载入样例」一键载入；三张图都是用 `code_reader` 从源码转出来再标 `structure` 的。
      边界记在 `docs/已知边界.md` §2.3 #25（只画认得出的四种）与 #26（无下标赋值）
- [x] 顺带修 **`inputs/code_reader.py` 的 `default: None`**：引擎会把声明里的 `default`
      当初始值再按类型转，`int(None)` 直接 `InputError`（`heap` 示例就是这么暴露的）。
      没有默认值就不写这个键；同时补了"图能被引擎直接执行"的测试，之前只验了生成代码那条路
- [x] 文档同步：README（目录树 / 测试数字 / 入口描述）、`docs/界面说明.md`、`docs/已知边界.md`
- [x] **B · 代码转图扩到十门语言**（C / C++ / Java / Go / 仓颉 / JS / C# / Rust / Kotlin / Swift）
      新增 `inputs/code_stmt.py`（语言无关的中间语句）、`code_build.py`（**唯一**的发射器）、
      `code_python.py`（ast → 中间语句）、`code_brace.py`（词法 + 递归下降子集解析）、
      `code_dialects.py`（方言表：加语言 = 加一行数据）。`to_graph(source, domain, language)`
      多一个语言参数，自动识别 + 手动指定；上传页代码页签加「语言」下拉。
      **同一段算法十门语言画出同一张图、跑出同一结果**（`tests/test_code_brace.py` 71 条，
      逐语言验拓扑 + 真跑一遍）。边界记在 `docs/已知边界.md` §2.3 #23 / #29~32
      （只认教学子集、表达式只做语法翻译、输入只认每种语言最常见那一两种、入口只找 main）
- [x] **B · 转不了的时候先划清责任，再一次报全**（`inputs/code_brace.py::scan_blockers`）
      缘起：一段能编能跑的 C 冒泡排序被拒，报的是「赋值语句 `arr = { 5, 3, 8, 1, 9`
      超出支持范围」——用户回了一句"这个代码没有问题啊"。**他是对的**：那是解析器
      没吃下花括号初始化，跟"代码有问题"毫无关系。
      1. 补齐两处本来就在子集里的合法写法：`int a = 1, b = 2;`（逗号分隔的声明，
         之前会被并成一个怪物表达式）、`int a[3] = {1, 2, 3};`（花括号 → 列表字面量
         `a = [1, 2, 3]`，读下标本来就支持）。顺带修 `arr [0]` 的多余空格。
      2. 新增 `scan_blockers` + `Blocker`：把**所有**挡路的写法一次扫出来，拼成一条
         「这段代码本身没有语法问题 —— 是流程图表达不了下面这 N 处」，每处给行号、
         原文、为什么画不出、怎么改；同类合并（`arr[j]=x` 出现两行只讲一遍）。
         扫描只算会被读的部分（入口 / 被调用的函数 / 顶层语句），没被调用的函数不添乱。
      3. 界面：无行号的报错视为"本身就是完整说明"，不再追加「常见的三条绕法」。
      边界记在 `docs/已知边界.md` §2.3 #33（一次报全）与 #34（函数体不搬进图）。
- [x] **B · 出代码扩到五门语言，每一种都编译运行过**（`engines/code_targets.py`）
      缘起：用户要「所有的功能我都希望是多语言实现」——读进来支持十门，写出去只有 Python。
      1. 新增 `Target` 基类 + 五个子类（Python / C / C++ / Java / JavaScript）。
         **控制流展开只写一遍**（`code_generator._FlowchartEmitter`），各语言差异
         （占位符、布尔字面量、`Math.` 前缀、`public class Main`）收进子类：
         **加一门语言 = 加一个子类**。刻意没做"每门语言各一份生成器"——抄错一份
         就是看着能画、跑出来是错的。
      2. 判据不是"好不好写"，是**交付前能不能自己跑一遍**。本机有 gcc/g++/javac/node
         的五种才敢生成；Go / C# / Rust / Kotlin / Swift / 仓颉只进不出。
         `tests/test_code_targets.py` 五门语言 × 五张图**真编译真运行**、和 Python 版
         逐字对答案；C/C++ 还要过 `-Wall -Wextra -Werror`，Java 过 `-Xlint:all`。
      3. 三个"长得像对的"坑都是编译器抓出来的：`%d` 打浮点（`1546188226`）、
         中间变量没声明（`'acc' undeclared`）、布尔没翻（`'False' undeclared`）。
      4. 拒绝矩阵：列表 / 字典 / 下标 / 切片 / f-string / `sum` `sorted` `any` `all`
         `str` `bool` / `//` / 连续比较 / 属性调用 / 三参数 `max` / `range` 带步长 /
         非 Python 的 workflow —— 全部当场拒绝并说明理由（`test_untranslatable_expression_is_refused`）。
      5. 界面：代码面板加「目标语言」下拉，下载文件名 / mime 跟着变；
         `AppService.generate_code(graph, language="python")` 是**后加的可选参数**，
         老调用一字不改（`test_contracts` 的冻结表同步放行）。
      边界记在 `docs/已知边界.md` #35（动态容器只能 Python）/ #36（只给有运行时的语言生成）
      / #37（workflow 只能 Python）/ #38（workflow 产物须在仓库内运行）。
- [x] **B/C · 连线不再压框，也没有斜线**（`ir/layout.py::layered_routes`）
      缘起：用户截图「这个图片的线条有点交叉，挡住了」。根因有两层：
      ① 两点直连——A 跨层连 C 时线从 B 的框上横穿；
      ② 更要命的是"位置正常就不重排"那条分支：`position` 只表达"True 往上、False 往下"，
         同层两框 y 不同，直连即是斜线（`prime` 一张图 5 条）。
      1. 位置一律由分层布局算；每层节点顺序按邻居**重心均值**排（Sugiyama 重心法，6 轮）。
      2. 错层边走 Z 字（出右 → 缝里竖直 → 进左），拐点落在层间空隙；同层上下相邻直接竖线
         （早先给它绕"缝里走线"，画出来是个多余的小方框）。
      3. 回边走**图外右侧专用通道**再从左下进循环头；多条回边各占一条 12px 车道，
         多条错层边在缝里按 16px 错开——否则重合成一条看着像边框的粗线。
      4. 标签挂在**靠近目标框的水平段**上：挂中点撞框、挂最长段被竖线穿过、
         挂共用起始小尾巴让 True/False 叠成一坨（三种都真踩过）。
      两条回归锁：`test_no_edge_passes_through_an_unrelated_box`（每段采样 24 点）、
      `test_no_edge_is_drawn_as_a_diagonal`（七张图逐边查）。顺带删掉因此变死的
      `_has_sentinel_coord` / `_edges_through_boxes` / `_same_level_route`。
      边界改写 `docs/已知边界.md` #28，新增 #39（`position` 不再决定排布）。


## 卡住时的兜底（对应契约文档第 9 节）

- 手绘识别不稳 → 案例改用「文字生成 + 手绘演示」，保留人工校正页
- A 的引擎延期 → C 继续用 Mock，B 先做文字通道
- C 进度落后 → A/B 最后两天补页面（C 只依赖 `AppService`，替换成本低）
- LLM 现场不可用 → 预生成 IR 缓存 + 手动建图演示
