# CHANGELOG — v2.0.0 "SING TOGETHER 2027"

Modifications to WaterMusic (GPL-3.0-or-later). Original license and notices kept in `LICENSE`.

## Added
- `backend/lyrics.py` — LRC parser (ms precision, offset, multiline tags, word-tag stripping), manual line normalisation, active-line grouping, serialise, record builder.
- `backend/queue.py` — singer queue model: statuses waiting/preparing/singing/completed/skipped/cancelled, modes solo/duet/group, members, duplicate/limit/full checks, cancel, reorder, move-to-front, change-singer, clear, history (capped 60), stats.
- `backend/party.py` — reactions (👏 ❤️ 🔥 🎆 🎉, rate-limited, bounded log), voting (max 3 per guest, not on the now-playing song), random song, random singer, lucky draw (no repeats per round), leaderboard.
- `backend/countdown.py` — Asia/Bangkok New Year countdown computed from real epoch time (before/celebration/after phases).
- Encrypted shared lyric store `lyrics.json` (Fernet, same keys/format as rooms.json), `/wm/lyrics*` API.
- Admin panel `/admin/<room>` (+`admin.js`); participants list & kick; event export JSON.
- New UI layer `public/party.css`, `public/party.js` (countdown, canvas fireworks/confetti, chime), `public/karaoke.js` (browser lyric engine).
- Landing page, host stage mode, singer card, lyric size control, midnight overlay, guest avatar picker + mode picker + reaction bar + vote pills + countdown chip.
- Tests: `tests/unit` (91) and `tests/integration` (43) = 134.
- Deployment: `.env.example`, `scripts/install|start|backup|restore.sh`, `deploy/Caddyfile`, `deploy/nginx.conf`, `deploy/sing-together.service`, `requirements-dev.txt`, `docs/DEPLOYMENT.md`, `docs/ARCHITECTURE.md`.

## Changed
- `server.py`: queue operations delegate to `backend.queue`; `public_state` includes `avatar`, `mode`, `members`, `singers`, `status`, `queueVotes`, `voted`, `party`, `draw`, `lyricsRev`, `countdown`; CSP allows Google Fonts; `/wm/lyrics`, `/wm/countdown`, `/wm/avatars`, `/wm/participants`, `/wm/host/change-singer`.
- `/wm/add`: accepts `mode`, `members`; duplicate / limit / full checks return proper codes (409/413).
- `/wm/remove`: only waiting requests (409 `playing` for the current song); admin/full-queue cancel archives to history.
- Saved rooms migrate on load (legacy items receive status/avatar/mode defaults).
- Host/guest pages restyled to the navy / electric-blue / purple-neon / champagne-gold design system; Noto Sans Thai + Inter.

## Preserved (not regressed)
- YouTube search & link add, age-restriction probes, encrypted rooms.json with atomic writes and Fernet keys in `$XDG_STATE_HOME/watermusic/`, QR invite (`#invite=`), 6-digit PIN, salted scrypt room password, Host/Admin/Guest HttpOnly Secure SameSite=Strict cookies, same-origin POST enforcement, SSE state stream, song limit per listener, accept-lock, clear/close room, host takeover and timeout close.

## Ready for public use

- Lyrics belong to one room; other rooms can no longer read, change or delete them. Reopening a room with the same password brings its lyrics back.
- Limits on open rooms, new rooms per address, and searches; repeated searches are answered from a 10-minute cache.
- Larger listen backlog so many phones can connect at the same moment.
- `deploy/nginx.conf` sends `X-Forwarded-For`; `sing-together.service` raises the open-file and task limits. Copy both again when upgrading.
- `scripts/setup-server.sh` sets up or upgrades a whole server with one command.

## Fixed
- Big screen froze behind Caddy: live updates were compressed and held back.
- Guest page stopped with `store.get is not a function` before anyone could join.
