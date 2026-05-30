---
name: health
description: 一键系统健康检查——守护进程状态、备份、Token 用量、风险评分
---

# Health Check Skill

一键输出 Ai 监测系统的完整健康状态。

## 检查项目

### 1. LaunchAgent 守护进程状态
```bash
for svc in com.catking.behavior-risk-monitor-v2 com.catking.token-lab-monitor com.catking.ai-conversation-backup; do
  pid=$(launchctl list "$svc" 2>/dev/null | awk 'NR>1{print $1}')
  if [ -n "$pid" ] && [ "$pid" != "-" ] && [ "$pid" != "0" ]; then
    echo "  ✅ $svc (PID: $pid)"
  else
    echo "  ❌ $svc NOT RUNNING"
  fi
done
```

### 2. 最新 token 用量摘要（今日）
```bash
sqlite3 -column -header "/Users/catking/Desktop/Ai 监测/ai_token_usage/database/runtime_telemetry.db" \
"SELECT agent, COUNT(*) as requests, SUM(total_tokens) as tokens, ROUND(100.0*SUM(cached_tokens)/NULLIF(SUM(total_tokens),0),1) || '%' as cache_hit FROM daily_usage_summary WHERE date = date('now') GROUP BY agent ORDER BY tokens DESC"
```

### 3. 最新备份时间
```bash
ls -lt "/Users/catking/Desktop/Ai 监测/ai_backups_files/"*.json 2>/dev/null | head -5
```

### 4. 风险评分（最近一次）
```bash
cd "/Users/catking/Desktop/Ai 监测/ai_behavior_risk_monitor" && python3 evaluate_risk.py 2>/dev/null | tail -20
```

### 5. 异常事件（近 7 天）
```bash
sqlite3 -column -header "/Users/catking/Desktop/Ai 监测/ai_token_usage/database/runtime_telemetry.db" \
"SELECT date, agent, anomaly_type, severity FROM anomaly_events WHERE date >= date('now', '-7 days') ORDER BY date DESC"
```

### 6. Claude Code 近期会话数
```bash
sqlite3 "/Users/catking/Desktop/Ai 监测/ai_token_usage/database/runtime_telemetry.db" \
"SELECT COUNT(*) as recent_sessions, SUM(total_tokens) as tokens FROM claude_sessions WHERE last_ts >= datetime('now', '-7 days')"
```

## 一键全检
以上 6 项全部执行，输出格式：

```
━━━━━━ Ai 监测 系统健康检查 ━━━━━━
时间: <当前时间>

[1/6] 守护进程状态
  ✅ / ❌ ...

[2/6] Token 用量（今日）
  ...

[3/6] 最新备份
  ...

[4/6] 风险评分
  ...

[5/6] 异常事件（7天）
  ...

[6/6] Claude Code 会话（7天）
  ...

━━━━━━━━━━━━━━━━━━━━━━━━━━━━
```

## 使用规则

- 用户说"健康检查"/"health check"/"状态" → 执行全部 6 项
- 用户说具体某项（如"看备份"）→ 只执行对应项
- 某项执行失败时标注 ⚠️ 并继续下一项
- 全部完成后汇总：几个正常、几个异常、几个警告
