#!/usr/bin/env bash
set -euo pipefail
BASE_DIR="$(cd "$(dirname "$0")" && pwd)"
cd "$BASE_DIR"
export MPLCONFIGDIR="$BASE_DIR/logs/.mplconfig"
mkdir -p "$MPLCONFIGDIR"
python3 dashboard/dashboard.py --config ./config.json --output ./dashboard/dashboard_output.html
