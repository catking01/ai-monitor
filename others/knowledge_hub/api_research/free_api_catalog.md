# 免费 API 清单

> 已验证可直接使用（2026-05-24 测试通过）。来源：`public-apis/` 仓库 + 实际调用验证。

## 天气

### Open-Meteo
- **URL**: `https://api.open-meteo.com/v1/forecast?latitude=39.9&longitude=116.4&current_weather=true`
- **认证**: 无需 Key
- **代理**: 中国大陆可直连，无需代理
- **限流**: 无硬限制（非商业使用友好）
- **示例响应**: 北京当前温度、风速
- **用途**: 天气数据获取，无幻觉风险

## 加密货币

### CoinGecko — 简单价格
- **URL**: `https://api.coingecko.com/api/v3/simple/price?ids=bitcoin,ethereum&vs_currencies=usd,cny`
- **认证**: 免费无需 Key
- **代理**: 需要代理（ikuuu/v2rayN → `http://127.0.0.1:10808`）
- **限流**: ~10-30 calls/min（免费版）
- **响应大小**: ~79 bytes / 33 tokens
- **用途**: BTC/ETH 实时价格

### CoinGecko — 热搜趋势
- **URL**: `https://api.coingecko.com/api/v3/search/trending`
- **认证**: 免费无需 Key
- **代理**: 需要代理
- **响应大小**: ~55KB / 21,042 tokens（数据量大）
- **用途**: 加密市场热度追踪
- **成本洞察**: LLM 生成等量数据需 ¥0.126，API 只花 ¥0.011（便宜 11.6x）

## AI 服务状态

### TensorFeed
- **URL**: `https://tensorfeed.ai/api/status`
- **认证**: 无需 Key
- **代理**: 需要代理
- **用途**: 各 AI 服务运行状态监控（ChatGPT / Claude / Gemini 等）
- **说明**: 相当于 AI 服务的 status page

## 国家/地理信息

### REST Countries
- **URL**: `https://restcountries.com/v3.1/alpha/CN`
- **认证**: 无需 Key
- **代理**: 中国大陆可直连
- **用途**: 国家基础信息（首都、人口、货币、语言、时区等）

## 测试/开发用

### JSONPlaceholder
- **URL**: `https://jsonplaceholder.typicode.com/posts/1`
- **认证**: 无需 Key
- **代理**: 中国大陆可直连
- **用途**: 假数据，API 开发测试

## 使用方式

```bash
# 直连（天气、国家信息、假数据）
bash try_apis.sh

# 走代理（加密、AI 状态）
bash try_apis.sh proxy
```

代理配置：`http://127.0.0.1:10808`（ikuuu/v2rayN 默认端口）
