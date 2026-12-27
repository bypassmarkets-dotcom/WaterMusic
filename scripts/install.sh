#!/usr/bin/env bash
# SING TOGETHER 2027 — install dependencies (Linux / macOS)
set -euo pipefail
cd "$(dirname "$0")/.."
python3 -m venv .venv
# shellcheck disable=SC1091
source .venv/bin/activate
pip install --upgrade pip
pip install -r requirements.txt
[ -f .env ] || cp .env.example .env
echo "Installed. Edit .env (set WATERMUSIC_PUBLIC_URL), then run scripts/start.sh"
