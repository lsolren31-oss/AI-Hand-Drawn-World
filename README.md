# Sketch2World

**画完就能跑。** 手绘草图、一句话描述、拖框连线、已有代码，统一成一张流程图 IR，产出可运行程序，并支持执行回放、逻辑诊断与自动测试。

## 快速开始

需要 **Python 3.12**（PaddleOCR 暂无 3.13 官方 wheel）。

```bash
git clone https://github.com/lsolren31-oss/AI-Hand-Drawn-World.git
cd AI-Hand-Drawn-World

py -3.12 -m venv .venv
.venv\Scripts\activate            # macOS / Linux: source .venv/bin/activate
pip install -r requirements.txt
pip install -r requirements-dev.txt   # 跑测试才需要

python main.py check              # 环境自检
python main.py demo               # 三案例四关演示（断网可跑）
python main.py ui                 # 启动界面
```

文字通道想用模型把任意描述转成流程图，复制 `.env.example` 为 `.env` 并填 `LLM_API_KEY`；不填则使用内置模板，覆盖面有限。

## 常用命令

| 命令 | 用途 |
|---|---|
| `python main.py run <file.flow.json> -i n=9` | 命令行执行并输出事件流 |
| `python main.py validate <file>` | 只诊断，不执行 |
| `python main.py roundtrip` | 图 → 码 → 图 一致性门禁 |
| `python main.py minimize <file>` | 最小复现 |
| `python main.py quiz <file>` | 出题自测 |
| `pytest -q` | 全量测试 |

## 文档

- [技术手册](docs/技术手册.md) — IR 契约、执行引擎、诊断与测试口径
- [已知边界](docs/已知边界.md) — 做不到的事、原因与验证命令
- [界面说明](docs/界面说明.md) — 各页面用法
- [演示手册](docs/演示手册.md) — 演示脚本与应急方案

## 许可

All Rights Reserved，详见 [LICENSE](LICENSE)。
