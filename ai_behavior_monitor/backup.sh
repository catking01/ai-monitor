#!/usr/bin/env bash
set -euo pipefail
BASE_DIR="$(cd "$(dirname "$0")" && pwd)"
cd "$BASE_DIR"
python3 backup.py save --config ./config.json
python3 backup.py verify --config ./config.json > ./reports/backup_verify.json
