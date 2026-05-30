---
name: service
description: 管理 3 个 macOS LaunchAgent 守护进程（行为监测/Token监控/对话备份）——状态/启停/日志
---

# Service Management Skill

管理 `/Users/catking/Library/LaunchAgents/` 下的 3 个守护进程。

## 三个服务

| Label | 目录 | 功能 | 轮询间隔 |
|---|---|---|---|
| `com.catking.behavior-risk-monitor-v2` | `ai_behavior_risk_monitor` | 行为监测预警 | 2s |
| `com.catking.token-lab-monitor` | `token_lab` | Token 浪费趋势 | 7min |
| `com.catking.ai-conversation-backup` | `ai_backups` | 对话自动备份 | 60s |

## 命令映射

### 查看所有服务状态
```bash
for svc in com.catking.behavior-risk-monitor-v2 com.catking.token-lab-monitor com.catking.ai-conversation-backup; do
  echo "=== $svc ==="
  launchctl list "$svc" 2>&1 | head -3
  echo
done
```

### 查看单个服务状态
```bash
launchctl list <label>
```

### 启动服务
```bash
launchctl load ~/Library/LaunchAgents/<label>.plist
```

### 停止服务
```bash
launchctl unload ~/Library/LaunchAgents/<label>.plist
```

### 重启服务
```bash
launchctl unload ~/Library/LaunchAgents/<label>.plist && sleep 2 && launchctl load ~/Library/LaunchAgents/<label>.plist
```

### 查看服务日志（最近 50 行）
```bash
# behavior-risk-monitor
tail -50 "/Users/catking/Desktop/Ai 监测/ai_behavior_risk_monitor/logs/launchd_stdout.log"

# token-lab-monitor
tail -50 "/Users/catking/Desktop/Ai 监测/token_lab/experiments/monitor/daemon_stdout.log"

# ai-conversation-backup
tail -50 "/Users/catking/Desktop/Ai 监测/ai_backups_files/watcher.log"
```

### 查看服务错误日志
```bash
# behavior-risk-monitor
tail -50 "/Users/catking/Desktop/Ai 监测/ai_behavior_risk_monitor/logs/launchd_stderr.log"

# token-lab-monitor
tail -50 "/Users/catking/Desktop/Ai 监测/token_lab/experiments/monitor/daemon_stderr.log"

# ai-conversation-backup
tail -50 "/Users/catking/Desktop/Ai 监测/ai_backups_files/watcher_err.log"
```

## 使用规则

- 用户说"查服务状态"/"services status" → 执行全部状态查询
- 用户说"重启 XX" → 先 unload 再 load
- 用户说"看 XX 日志" → tail -50 对应日志文件
- 操作前后告知用户结果，不要擅自操作
