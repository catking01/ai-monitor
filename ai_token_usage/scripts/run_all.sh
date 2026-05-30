#!/usr/bin/env bash
set -euo pipefail

cd "/Users/catking/Desktop/Ai 监测/ai_token_usage"
source .venv/bin/activate

python collectors/process_collector.py
python collectors/log_collector.py
python collectors/event_normalizer.py

python scripts/ingest_events.py
python scripts/extract_token_usage.py
python scripts/aggregate_token_usage.py

python scripts/parse_lingma_history.py
python scripts/parse_chatgpt_bridge.py
python scripts/parse_cursor_usage.py
python scripts/parse_claude_code.py
python scripts/import_deepseek_usage.py

python scripts/generate_daily_summary.py
python scripts/audit_agent_coverage.py
python scripts/report.py
