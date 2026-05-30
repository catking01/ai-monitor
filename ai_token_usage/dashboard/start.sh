#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."
exec /opt/anaconda3/envs/test/bin/python3 dashboard/tui_app.py "$@"
