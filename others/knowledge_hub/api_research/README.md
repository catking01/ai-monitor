# API 调研

## 调研背景

在构建个人 AI Agent 系统时，需要回答两个问题：
1. 哪些免费 API 可以直接用，减少 LLM 幻觉风险？
2. 外部 API 调用 vs LLM 生成等量数据，哪个更划算？

## 文件

| 文件 | 内容 |
|------|------|
| [free_api_catalog.md](free_api_catalog.md) | 已验证的免费公开 API 清单 |
| [llm_vs_api_cost.md](llm_vs_api_cost.md) | Benchmark 数据：外部 API 成本 vs LLM 处理成本 |

## 核心结论

- **大数据量 API（如 CoinGecko trending）**：外部 API 比 LLM 生成便宜 11.6x，且无幻觉风险
- **小数据量 API（如 CoinGecko 价格）**：成本差异不大，但 API 数据更权威
- **工具输出 token 多为缓存命中（97.7%）**：几乎免费，无需优化
- **在中国大陆**：CoinGecko、TensorFeed 等需代理访问；Open-Meteo（天气）、REST Countries 可直连

## 相关代码

| 文件 | 用途 |
|------|------|
| `../public-apis/try_apis.sh` | 免费 API 快速试用脚本 |
| `../token_lab/api_benchmark.py` | LLM vs API 成本 benchmark |
| `../token_lab/experiments/results/api_benchmark_*.json` | Benchmark 原始数据 |
