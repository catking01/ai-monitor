#!/usr/bin/env bash
set -euo pipefail

LABEL="com.catking.behavior-risk-monitor-v2"
SAFE_BASE="$HOME/behavior_risk_monitor_v2"
UID_VAL="$(id -u)"

if [ -L "$SAFE_BASE" ]; then
  echo "symlink: $SAFE_BASE -> $(readlink "$SAFE_BASE")"
else
  echo "symlink missing: $SAFE_BASE"
fi

launchctl print "gui/${UID_VAL}/${LABEL}" | sed -n '1,60p'
python3 "$SAFE_BASE/monitor.py" status --config "$SAFE_BASE/config.json" 2>/dev/null || true
