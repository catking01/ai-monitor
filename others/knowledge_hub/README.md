# Knowledge Hub

整理日期：2026-05-25

## 目录

### 自进化 AI Agent 系列 (`self_evolving_agent/`)

个人 Agent 如何从"执行器"进化成"过滤器 + 吸收器 + 转化器"。

| 文件 | 内容 |
|------|------|
| [系列导航](self_evolving_agent/README.md) | 系列概览与阅读顺序 |
| [01 装自己的系统](self_evolving_agent/01_装自己的系统.md) | Memory + Skill + Eval + 入口，最小闭环 |
| [02 自进化五步闭环](self_evolving_agent/02_自进化五步闭环.md) | Taste Filter → 蒸馏 → Memory → Skill → Eval |
| [03 实操手册](self_evolving_agent/03_实操手册.md) | 可复用的打分表、蒸馏模板、验证流程 |

### API 调研 (`api_research/`)

免费 API 选型 + LLM vs 外部 API 成本对比。

| 文件 | 内容 |
|------|------|
| [API 调研导航](api_research/README.md) | 调研概览 |
| [免费 API 清单](api_research/free_api_catalog.md) | 已验证的免费 API 目录 |
| [LLM vs 外部 API 成本](api_research/llm_vs_api_cost.md) | Benchmark 数据与结论 |

## 与现有系统的关系

```
knowledge_hub/         ← 知识整理层（新增）
    ↓ 指导
ai_runtime/            ← ABI 规范 + 编译 + 校验
ai_behavior_risk_monitor/  ← 行为监测预警
token_lab/             ← Token 浪费测量
ai_token_usage/        ← 多 Agent 用量采集
ai_backups/            ← 对话备份
```
