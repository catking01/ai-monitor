# behavior_risk_monitor_v2

科研严格版 AI 使用监控模板（本地）。

## 快速开始

```bash
./run.sh
./evaluate.sh
./dashboard.sh
./backup.sh
./stop.sh
```

## 事件写入

```bash
python3 log_event.py --config ./config.json \
  --session-id lab-001 \
  --request-type codex \
  --tokens-used 860 \
  --context-length 12000 \
  --prompt "calibrate model with full scan"
```

## 说明

- `monitor.py`: 守护进程，周期采样并写入 metrics/risk。
- `evaluate_risk.py`: 风险公式与动态阈值实现。
- `slack_notifier.py`: macOS/Slack/Telegram 分级通知。
- `backup.py`: 备份、归档、完整性校验。
- `dashboard/dashboard.py`: 生成本地 HTML 可视化。
