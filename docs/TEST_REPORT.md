# Test report

Run: `python3 -m pytest tests/ -q -p no:cacheprovider`

Result: **152 passed** (0 failed) — unit 91, integration 61.

| Suite | Covers |
| --- | --- |
| tests/unit/test_lyrics.py | LRC parsing (ms/centisecond/ms precision, metadata, offset, multiple tags, word tags, sort, blanks, limits, BOM/CRLF), manual lines, active group, shift, offset clamp, serialize round-trip, record build, empty-LRC rejection |
| tests/unit/test_queue.py | modes/members, add/duplicate/limit/full, cancel ownership, advance/skip/history cap, preparing status, reorder, change-singer, re-request after finish |
| tests/unit/test_party.py | reactions (kinds, disable, rate limit, log cap), voting (toggle, not-votable, disabled, limit, prune), random song/singer, lucky draw, leaderboard, settings |
| tests/unit/test_countdown.py | Bangkok UTC+7, targets, parts, phases, defaults, reconnect determinism |
| tests/integration/test_rooms.py | room create/claim, invite PIN+QR, join/avatar, invalid PIN + rate limit, invite enforcement, duplicate claim, reconnect, close→410, 404, health, rename, leave, XSS string handling, bad JSON/content-type, cross-origin POST |
| tests/integration/test_queue_api.py | add/dup/limit, cancel own vs others, admin reorder/clear, skip+history, staff-route authorization (11 routes), accepting lock, search, lyrics set/read/offset/delete/validation, reactions broadcast, voting, settings toggles, random song/singer, lucky draw, change-singer, export, countdown |
| tests/integration/test_public_limits.py | per-room lyrics, lyrics return only with the same password, lyric cap/expiry/restart/v1 migration, room limits, visitor address, search cache and limit |

Browser smoke test: `tests/browser/run.sh` (needs caddy, node, playwright) creates a room, joins from a phone-sized page, searches, adds, plays, skips and opens the admin page through `deploy/Caddyfile`. YouTube is a stand-in. Result: ok.

Load check (2026-12-27, loopback, 50 rooms x 20 guests, no YouTube): all 1,000 live connections open in 1.5 s; before the larger listen backlog, 651 were open after 12 s.

Not executed / not automated: real YouTube playback (needs network + browser), full QR scan by a physical phone camera, multi-device SSE timing under load. Browser check: landing loaded with no page JS errors (one CSP block from the sandbox's injected Cloudflare beacon, unrelated to the app).
