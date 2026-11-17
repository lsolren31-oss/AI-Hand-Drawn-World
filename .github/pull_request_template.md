# 提交前自检（PR 模板）

## 这个 PR 做了什么

<!-- 一句话说清，并注明对应任务编号，如 A4 / B3 / C6 -->

- 任务编号：
- 变更范围：

## 是否触碰接口契约

- [ ] **不涉及**接口变更
- [ ] 涉及 `FlowGraph / Node / Edge / StepEvent / AppService` 的字段或签名变更
      → 已在群里发「接口变更公告」，并同步更新 `ir/flow_graph.schema.json`

## 自检清单

- [ ] `python main.py check` 输出「全部通过」
- [ ] `pytest -q` 全绿
- [ ] `ruff check .` 无告警
- [ ] 未提交 `.env`、密钥、大型二进制（单个文件 < 10MB）
- [ ] 改动只落在自己负责的文件里（见 `.github/CODEOWNERS`）

## 需要对方注意的地方

<!-- 例如：B 请注意 INPUT 节点 params 用 var，不是 Node.inputs -->
