#!/usr/bin/env bash
set -euo pipefail
BASE_DIR="$(cd "$(dirname "$0")" && pwd)"
cd "$BASE_DIR"
python3 monitor.py check --config ./config.json
python3 monitor.py summary --config ./config.json | tee ./reports/latest_summary.json
