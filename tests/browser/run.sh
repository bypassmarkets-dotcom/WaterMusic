#!/usr/bin/env bash
# Browser smoke test through the shipped Caddyfile. Needs caddy, node and playwright.
#   PYTHON=.venv/bin/python tests/browser/run.sh [screenshot-dir]
set -euo pipefail
cd "$(dirname "$0")/../.."
tmp="$(mktemp -d)"
trap 'kill $(jobs -p) 2>/dev/null; rm -rf "$tmp"' EXIT
{ printf '{\n local_certs\n skip_install_trust\n admin off\n http_port 18480\n https_port 18443\n}\n'
  sed 's/music\.example\.com/localhost/; s/127\.0\.0\.1:8080/127.0.0.1:18081/' deploy/Caddyfile; } > "$tmp/Caddyfile"
WATERMUSIC_PORT=18081 WATERMUSIC_PUBLIC_URL=https://localhost:18443 "${PYTHON:-python3}" tests/browser/stub_server.py > "$tmp/app.log" 2>&1 &
caddy run --config "$tmp/Caddyfile" --adapter caddyfile > "$tmp/caddy.log" 2>&1 &
for _ in $(seq 40); do curl -skf --noproxy '*' https://localhost:18443/wm/health >/dev/null && break; sleep .25; done
WM_URL=https://localhost:18443 WM_SHOTS="${1:-}" node tests/browser/smoke.js || { tail -n 5 "$tmp"/*.log; exit 1; }
