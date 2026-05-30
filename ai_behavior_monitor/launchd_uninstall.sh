#!/usr/bin/env bash
set -euo pipefail

LABEL="com.catking.behavior-risk-monitor-v2"
PLIST_PATH="$HOME/Library/LaunchAgents/$LABEL.plist"
SAFE_BASE="$HOME/behavior_risk_monitor_v2"
UID_VAL="$(id -u)"

launchctl bootout "gui/${UID_VAL}" "$PLIST_PATH" >/dev/null 2>&1 || true
launchctl disable "gui/${UID_VAL}/${LABEL}" >/dev/null 2>&1 || true
rm -f "$PLIST_PATH"
rm -f "$SAFE_BASE"

echo "autostart removed: $LABEL"
