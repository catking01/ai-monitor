#!/usr/bin/env bash
set -euo pipefail
cd "/Users/catking/Desktop/Ai 监测/ai_token_usage"
source .venv/bin/activate
streamlit run dashboard/app.py
