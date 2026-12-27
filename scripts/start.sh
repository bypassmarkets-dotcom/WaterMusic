#!/usr/bin/env bash
# SING TOGETHER 2027 — start the server (foreground; use systemd for production)
set -euo pipefail
cd "$(dirname "$0")/.."
if [ -f .env ]; then set -a; . ./.env; set +a; fi
PY=python3; [ -x .venv/bin/python ] && PY=.venv/bin/python
exec "$PY" server.py
