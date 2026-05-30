#!/usr/bin/env bash
set -euo pipefail
BASE_DIR="$(cd "$(dirname "$0")" && pwd)"
cd "$BASE_DIR"
python3 monitor.py stop --config ./config.json
sleep 1
python3 monitor.py status --config ./config.json
