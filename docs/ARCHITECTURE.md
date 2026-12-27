# Architecture — SING TOGETHER 2027

```
Browser (Landing / Guest mobile / Host big screen / Admin panel)
   │  fetch JSON (same-origin)        │  EventSource /wm/events (SSE)
   ▼                                 ▼
server.py  (stdlib ThreadingHTTPServer, Handler)
   ├── rooms: ROOMS dict + Condition → bump(room) → SSE state push
   ├── auth: Host cookie+hostSession, Admin cookie, Guest cookie (HttpOnly/Secure/Strict)
   ├── persistence: rooms.json, lyrics.json (Fernet-encrypted, atomic temp+replace)
   ├── YouTube: yt_search, link_item, oembed/watch probes, age ratings
   └── calls pure modules:
        backend/queue.py     singer queue state machine
        backend/lyrics.py    LRC parse/validate/serialize, active line lookup
        backend/party.py     reactions, votes, random, lucky draw, leaderboard
        backend/countdown.py Asia/Bangkok New Year math
Client:
   public/karaoke.js  lyric engine (active line highlight, equal-timestamp groups)
   public/party.js    countdown (real clock), canvas FX, chime
   public/host.js guest.js admin.js landing.js
```

Data flow: POST → validate → mutate room under `room["cond"]` → `bump(room)` (seq++) → all SSE loops emit `public_state(room, guest)`. State is full snapshots, so reconnect = immediate recovery. Countdown is computed from `Date.now()` on each client; the server also returns `countdown` in state (payload from `backend.countdown`).

Room dict additions (v2): `history`, `votes`, `reactions`, `reactionTimes`, `reactionTotals`, `luckyWinners`, `party` settings, `draw`, `lyrics_rev`. Queue items: `avatar`, `mode`, `members`, `singers`, `status`, `requestedAt`, `startedAt`, `endedAt`. Guest session: `avatar`.

Lyrics belong to one room: `lyrics.json` maps `lyrics_id` (scrypt of room name + password) to that room's songs, so reopening a room with the same password finds its lyrics and no other room can read or change them. They are forgotten 14 days after the room was last open. A v1 (shared) store is copied into each open room on first start and kept as `lyrics.json.v1`.

Public limits (`.env.example`): open rooms in total, new rooms and searches per visitor address, searches per participant. Search results are cached for 10 minutes. The visitor address is the last `X-Forwarded-For` entry, trusted only from a local or private peer.

Security invariants: staff-only routes call `_require_staff` (role host + hostSession + cookie, or admin cookie); guests only touch their own items; JSON body capped 16 KiB; same-origin/`Sec-Fetch-Site` check; CSP without inline scripts; all user strings rendered via `esc()`/textContent.
