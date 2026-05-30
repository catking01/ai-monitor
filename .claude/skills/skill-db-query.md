---
name: db-query
description: 查询 token 用量数据库（SQLite），预设常用查询，也支持自定义 SQL
---

# DB Query Skill

查询 `ai_token_usage/database/runtime_telemetry.db`。

## 数据库位置

```
/Users/catking/Desktop/Ai 监测/ai_token_usage/database/runtime_telemetry.db
```

## 表结构

| 表 | 用途 |
|---|---|
| `token_usage_agg` | 聚合 token 用量（按 agent/model/request_hash） |
| `daily_usage_summary` | 每日用量汇总（按 agent/model） |
| `token_usage` | 原始 token 事件 |
| `events` | 原始采集事件 |
| `claude_sessions` | Claude Code 会话记录 |
| `chatgpt_bridge_usage` | ChatGPT 桥接用量 |
| `cursor_bridge_usage` | Cursor 桥接用量 |
| `anomaly_events` | 异常事件 |

## 核心字段

- `token_usage_agg`: agent, model, input_tokens, output_tokens, total_tokens, cached_tokens, source_strategy, event_time
- `daily_usage_summary`: date, agent, model, request_count, input_tokens, output_tokens, total_tokens, cached_tokens, cached_ratio
- `claude_sessions`: session_id, project, message_count, user_input_tokens, assistant_text_tokens, thinking_tokens, total_tokens, first_ts, last_ts

## 预设查询

### 1. 总用量概览
```bash
sqlite3 "/Users/catking/Desktop/Ai 监测/ai_token_usage/database/runtime_telemetry.db" \
"SELECT COUNT(*) as total_events, SUM(input_tokens) as inp, SUM(output_tokens) as outp, SUM(total_tokens) as tot, SUM(cached_tokens) as cached FROM token_usage_agg"
```

### 2. 按 agent 分组用量
```bash
sqlite3 -column -header "/Users/catking/Desktop/Ai 监测/ai_token_usage/database/runtime_telemetry.db" \
"SELECT agent, COUNT(*) as requests, SUM(total_tokens) as tokens, SUM(cached_tokens) as cached, ROUND(100.0*SUM(cached_tokens)/SUM(total_tokens),1) || '%' as hit_rate FROM token_usage_agg GROUP BY agent ORDER BY tokens DESC"
```

### 3. 按 source_strategy 分布
```bash
sqlite3 -column -header "/Users/catking/Desktop/Ai 监测/ai_token_usage/database/runtime_telemetry.db" \
"SELECT source_strategy, COUNT(*) as n, SUM(total_tokens) as tokens FROM token_usage_agg GROUP BY source_strategy ORDER BY tokens DESC"
```

### 4. 每日用量趋势
```bash
sqlite3 -column -header "/Users/catking/Desktop/Ai 监测/ai_token_usage/database/runtime_telemetry.db" \
"SELECT date, SUM(total_tokens) as tokens, SUM(cached_tokens) as cached, ROUND(100.0*SUM(cached_tokens)/SUM(total_tokens),1) || '%' as hit_rate FROM daily_usage_summary GROUP BY date ORDER BY date DESC LIMIT 14"
```

### 5. Claude Code 会话统计
```bash
sqlite3 -column -header "/Users/catking/Desktop/Ai 监测/ai_token_usage/database/runtime_telemetry.db" \
"SELECT project, COUNT(*) as sessions, SUM(message_count) as msgs, SUM(total_tokens) as tokens FROM claude_sessions GROUP BY project ORDER BY tokens DESC"
```

### 6. 近 N 天异常事件
```bash
sqlite3 -column -header "/Users/catking/Desktop/Ai 监测/ai_token_usage/database/runtime_telemetry.db" \
"SELECT date, agent, anomaly_type, severity, metric_value, threshold_value, message FROM anomaly_events ORDER BY date DESC LIMIT 20"
```

### 7. 自定义 SQL
直接传入 SQL 语句执行。

## 执行方式

所有查询用 `bash` 执行 sqlite3 命令，加 `-column -header` 获得对齐输出。自定义 SQL 时注意加引号防止 shell 展开。
