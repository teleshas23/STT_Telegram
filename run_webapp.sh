#!/usr/bin/env bash
# Запуск веб-дашборда Streamlit.
set -euo pipefail
cd "$(dirname "$0")"
exec ./venv/bin/streamlit run webapp.py --server.address 0.0.0.0 --server.port 8501
