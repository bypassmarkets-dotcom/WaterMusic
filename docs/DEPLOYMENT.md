# Deployment — SING TOGETHER 2027

1. `git clone` the repo to `/opt/sing-together`, run `scripts/install.sh` (creates `.venv`, copies `.env.example` → `.env`).
2. Edit `.env`: set `WATERMUSIC_HOST=127.0.0.1`, `WATERMUSIC_PORT=8080`, `WATERMUSIC_PUBLIC_URL=https://your.domain` (optional `WATERMUSIC_YOUTUBE_API_KEY`).
3. Reverse proxy with HTTPS (required for Secure cookies): copy `deploy/Caddyfile` (Caddy auto-TLS) or `deploy/nginx.conf` + certbot. The proxy must set `X-Forwarded-For` (per-visitor limits). SSE needs buffering off / `flush_interval -1`.
4. Process supervision: `deploy/sing-together.service` → `systemctl enable --now sing-together`.
5. Health check: `GET /wm/health` → `{"ok": true}`.
6. Keys: Fernet keys live in `$XDG_STATE_HOME/watermusic/` (default `~/.local/state/watermusic/`), file mode 0600, tied to the install path. Keep them with backups.
7. Backup/restore: `scripts/backup.sh [dest]` copies `rooms.json`, `lyrics.json` and keys; `scripts/restore.sh <backup-dir>` restores (same install path).
8. Logs: stdout/stderr → journald (`journalctl -u sing-together -f`). Errors print tracebacks.
9. Upgrade: pull, `pip install -r requirements.txt`, restart. `rooms.json` is migrated on load (new item fields defaulted); rollback = restore the previous backup + old code.
10. Local dev: `WATERMUSIC_HOST=0.0.0.0 WATERMUSIC_PORT=3000 python3 server.py` (or PM2 `ecosystem.config.cjs`). HTTP on localhost works for dev; production must be HTTPS.
