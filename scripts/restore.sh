#!/usr/bin/env bash
# SING TOGETHER 2027 — restore a backup produced by backup.sh
# Usage: scripts/restore.sh backups/20261231-235900
set -euo pipefail
cd "$(dirname "$0")/.."
SRC="${1:?usage: restore.sh <backup-dir>}"
STATE_DIR="${XDG_STATE_HOME:-$HOME/.local/state}/watermusic"
mkdir -p "$STATE_DIR"; chmod 700 "$STATE_DIR"
[ -f "$SRC/rooms.json" ] && cp -p "$SRC/rooms.json" rooms.json
[ -f "$SRC/lyrics.json" ] && cp -p "$SRC/lyrics.json" lyrics.json
if [ -d "$SRC/state" ]; then cp -rp "$SRC/state/." "$STATE_DIR/"; chmod -R go-rwx "$STATE_DIR"; fi
echo "Restored. Restart the server. Use the same install path as the original keys were generated for."
