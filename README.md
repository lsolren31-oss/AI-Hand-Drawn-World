# Sketch2World

用户用手绘、文字或可视化工作流表达逻辑 → 统一 `FlowGraph` IR → 生成可运行 Python 程序 → 逐步执行 → 自动诊断与测试。

> 本仓当前状态：**A1 骨架已就绪 + IR v1.0 冻结（A2）+ 门面骨架（A9 前置）**。
> 分工与接口契约见《Sketch2World_三人分工与接口契约.md》。

## 快速开始

```bash
# 1) 建虚拟环境（推荐 3.11 / 3.12；3.13 也能跑核心与界面）
python -m venv .venv
.venv\Scripts\activate          # Windows
# source .venv/bin/activate     # macOS / Linux

# 2) 装依赖
pip install -r requirements.txt
pip install -r requirements-dev.txt     # 跑测试才需要

# 3) 自检（应输出"全部通过"）
python main.py check

# 4) 跑骨架测试
pytest -q

# 5) 启动界面（需 interface/app.py 就绪，C1 之后可用）
python main.py ui
```

复制 `.env.example` 为 `.env` 并填 `LLM_API_KEY`（仅文字通道需要；不填不影响其它功能）。

## 目录结构

```text
.
├── main.py                     # 启动入口：check / ui / version
├── config.py                   # 全局配置（懒加载，import 无副作用）
├── services.py                 # 服务门面 AppService（A9，当前为骨架）
├── requirements.txt            # 核心依赖
├── requirements-dev.txt        # 测试 / lint
├── requirements-optional.txt   # LLM 客户端
├── requirements-cv.txt         # 手绘链路（需 3.11/3.12，paddle 无 3.13 wheel）
├── pyproject.toml              # pytest / ruff 配置
├── ir/                         # 统一 IR（A）
│   ├── flow_ir.py              # ★ v1.0 冻结，只增不改
│   └── registry.py             # 节点注册表（A3，待建）
├── engines/                    # 引擎（A/B）
│   ├── types.py                # ★ StepEvent / ExecutionResult / Issue / TestCase / TestReport
│   ├── execution_engine.py     # flowchart 解释器（A4，待建）
│   ├── workflow_scheduler.py   # DAG 调度（A6，待建）
│   ├── logic_validator.py      # 逻辑诊断（A8，待建）
│   ├── code_generator.py       # 代码生成（B5，待建）
│   ├── test_generator.py       # 测试生成（B7，待建）
│   └── tool_adapters/          # http / delay / subflow（A7）
├── inputs/                     # 输入通道（B）
│   ├── text_adapter.py         # 文字 → IR（B3，待建）
│   └── sketch_adapter.py 等    # 手绘链路（B8~B12，待建）
├── llm/                        # LLM 封装（B）
│   ├── client.py               # 统一超时 / 重试 / 日志（B1，待建）
│   ├── schema.py               # JSON Schema 约束（B2，待建）
│   └── prompts/                # few-shot 样例
├── interface/                  # 界面（C）
│   ├── app.py                  # 页面骨架与路由（C1，待建）
│   ├── mock_service.py         # 与 AppService 同签名（C2，待建）
│   └── *_page.py               # 上传 / 校正 / 执行 / 报告
├── storage/                    # 项目存储（C8，待建）
├── tests/                      # 单测
│   └── test_skeleton.py        # 骨架冒烟测试（已就绪）
├── assets/examples/            # 案例素材（C9）
├── data/projects/              # 运行时项目存档（*.flow.json，不入库）
├── docs/                       # 演示文档（C10）
└── logs/
```

## 三条铁律

1. **接口不改名、不改字段**：`FlowGraph / Node / Edge / StepEvent` 已冻结，新增字段走 PR + 群公告。
2. **每个文件只有一个负责人**（见契约文档第 10 节）。
3. **跨模块只通过 `services.AppService` 调用**，不 import 别人的内部实现。

## 约定速查

- 序列化：`graph.model_dump(by_alias=True, mode="json")`，文件后缀 `.flow.json`。
- 执行结果：界面只消费 `ExecutionResult.events`（按 `step` 回放）。
- 后端模块 import 时不得有副作用（不建连接、不读文件、不建目录）。
- 公共函数必须有类型注解 + 一句 docstring。
