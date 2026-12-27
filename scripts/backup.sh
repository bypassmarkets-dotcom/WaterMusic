#!/usr/bin/env bash
# SING TOGETHER 2027 — backup encrypted room data + encryption keys
# Usage: scripts/backup.sh [backup-dir]   (default: ./backups)
set -euo pipefail
cd "$(dirname "$0")/.."
DEST="${1:-backups}"
STAMP="$(date +%Y%m%d-%H%M%S)"
STATE_DIR="${XDG_STATE_HOME:-$HOME/.local/state}/watermusic"
mkdir -p "$DEST/$STAMP"
for f in rooms.json lyrics.json; do [ -f "$f" ] && cp -p "$f" "$DEST/$STAMP/$f"; done
if [ -d "$STATE_DIR" ]; then
  cp -rp "$STATE_DIR" "$DEST/$STAMP/state"
  chmod -R go-rwx "$DEST/$STAMP/state"
fi
echo "Backup written to $DEST/$STAMP (keep it private: it contains encryption keys)"
