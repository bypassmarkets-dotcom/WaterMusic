"""WaterMusic backend package.

Modular pieces extracted from the original single-file ``server.py``:

* ``lyrics``    -- karaoke lyric engine (LRC parsing, timing, offset, serialising)
* ``queue``     -- singer-oriented queue model
* ``party``     -- reactions, voting, random modes, lucky draw, leaderboard
* ``countdown`` -- New Year countdown helpers (Asia/Bangkok timezone)

The modules are pure functions over plain dicts/lists so they can be unit
tested without a running server.  ``server.py`` wires them to HTTP, SSE and
encrypted storage.
"""

__all__ = ["lyrics", "queue", "party", "countdown"]
