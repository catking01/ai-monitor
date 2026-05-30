#!/usr/bin/env bash
set -euo pipefail
BASE_DIR="$(cd "$(dirname "$0")" && pwd)"
cd "$BASE_DIR"
mkdir -p logs reports backups

if python3 monitor.py status --config ./config.json | grep -q '"running": true'; then
  python3 monitor.py stop --config ./config.json || true
  sleep 1
fi

nohup python3 monitor.py run --config ./config.json > ./logs/monitor_stdout.log 2>&1 &
echo $! > ./logs/monitor.pid
sleep 1
python3 monitor.py status --config ./config.json
