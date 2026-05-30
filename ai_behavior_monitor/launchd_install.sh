#!/usr/bin/env bash
set -euo pipefail

LABEL="com.catking.behavior-risk-monitor-v2"
REAL_BASE="/Users/catking/Desktop/Ai 监测/behavior_risk_monitor_v2"
SAFE_BASE="$HOME/behavior_risk_monitor_v2"
PLIST_DIR="$HOME/Library/LaunchAgents"
PLIST_PATH="$PLIST_DIR/$LABEL.plist"
UID_VAL="$(id -u)"

mkdir -p "$PLIST_DIR"
ln -sfn "$REAL_BASE" "$SAFE_BASE"

cat > "$PLIST_PATH" <<PLIST
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key>
  <string>${LABEL}</string>
  <key>ProgramArguments</key>
  <array>
    <string>/bin/zsh</string>
    <string>${SAFE_BASE}/run.sh</string>
  </array>
  <key>WorkingDirectory</key>
  <string>${SAFE_BASE}</string>
  <key>RunAtLoad</key>
  <true/>
  <key>KeepAlive</key>
  <true/>
  <key>StandardOutPath</key>
  <string>${SAFE_BASE}/logs/launchd_stdout.log</string>
  <key>StandardErrorPath</key>
  <string>${SAFE_BASE}/logs/launchd_stderr.log</string>
</dict>
</plist>
PLIST

plutil -lint "$PLIST_PATH"
chmod 644 "$PLIST_PATH"
chown "$(id -un)":staff "$PLIST_PATH" || true

launchctl bootout "gui/${UID_VAL}" "$PLIST_PATH" >/dev/null 2>&1 || true
launchctl bootstrap "gui/${UID_VAL}" "$PLIST_PATH"
launchctl kickstart -k "gui/${UID_VAL}/${LABEL}"

sleep 2
python3 "${SAFE_BASE}/monitor.py" status --config "${SAFE_BASE}/config.json"
launchctl print "gui/${UID_VAL}/${LABEL}" | sed -n '1,40p'
