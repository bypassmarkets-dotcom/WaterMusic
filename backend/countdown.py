"""New Year countdown for the Asia/Bangkok timezone.

Everything here is computed from real epoch timestamps the client provides /
the server clock -- nothing is hardcoded per room, so reconnecting devices
simply recompute the same remaining time.
"""

from __future__ import annotations

import math
import time
from datetime import datetime, timedelta, timezone

BANGKOK_UTC_OFFSET_SECONDS = 7 * 3600
BANGKOK_TZ = timezone(timedelta(seconds=BANGKOK_UTC_OFFSET_SECONDS))
TIMEZONE_NAME = "Asia/Bangkok"
MIN_YEAR = 2000
MAX_YEAR = 2999
DEFAULT_CELEBRATION_SECONDS = 15 * 60


class CountdownError(ValueError):
    def __init__(self, message: str = "ข้อมูลนับถอยหลังไม่ถูกต้อง", code: str = "countdown_invalid"):
        super().__init__(message)
        self.code = code


def bangkok_now(now: float | None = None) -> float:
    """Shift a UTC epoch timestamp into Bangkok wall-clock seconds.

    The return value is an *offset-shifted epoch*: comparing it against
    ``new_year_target`` works with plain math because both are in Bangkok time.
    """
    return (time.time() if now is None else float(now)) + BANGKOK_UTC_OFFSET_SECONDS


def _bkk_datetime(shifted: float) -> datetime:
    return datetime.fromtimestamp(shifted, timezone.utc).replace(tzinfo=BANGKOK_TZ)


def bangkok_year(now: float | None = None) -> int:
    """Calendar year in Bangkok for a real UTC epoch timestamp."""
    return datetime.fromtimestamp(time.time() if now is None else float(now), BANGKOK_TZ).year


def new_year_target(year: int) -> float:
    """Real UTC epoch of Bangkok-local 00:00 on Jan 1 of ``year``."""
    return datetime(year, 1, 1, tzinfo=BANGKOK_TZ).timestamp()


def next_year(now: float | None = None) -> int:
    """Calendar year of the next upcoming Bangkok New Year."""
    now = time.time() if now is None else float(now)
    year = bangkok_year(now)
    if now >= new_year_target(year):
        return year + 1
    return year


def next_target(now: float | None = None) -> float:
    """Epoch (UTC) of the next upcoming Bangkok New Year midnight."""
    return new_year_target(next_year(now))


def parts(seconds_left: float) -> dict:
    total = max(0, int(math.floor(seconds_left)))
    days, rem = divmod(total, 86400)
    hours, rem = divmod(rem, 3600)
    minutes, seconds = divmod(rem, 60)
    return {"days": days, "hours": hours, "minutes": minutes, "seconds": seconds}


def format_bangkok(now: float) -> str:
    """``YYYY-MM-DD HH:MM:SS`` in Bangkok time for a real UTC timestamp."""
    return datetime.fromtimestamp(float(now), BANGKOK_TZ).strftime("%Y-%m-%d %H:%M:%S")


def payload(now: float | None = None, year: int | None = None,
            celebration_seconds: int = DEFAULT_CELEBRATION_SECONDS) -> dict:
    """Countdown snapshot for clients.

    ``phase``:
      - ``before``      -- counting down to ``target``
      - ``celebration`` -- from midnight until ``celebration_seconds`` later
      - ``after``       -- celebration window over
    """
    if now is None:
        now = time.time()
    if isinstance(now, bool) or not isinstance(now, (int, float)):
        raise CountdownError("เวลาไม่ถูกต้อง")
    if now != now or now in (float("inf"), float("-inf")):
        raise CountdownError("เวลาไม่ถูกต้อง")
    if year is not None:
        if isinstance(year, bool) or not isinstance(year, int) or not MIN_YEAR <= year <= MAX_YEAR:
            raise CountdownError("ปีไม่ถูกต้อง")
    if isinstance(celebration_seconds, bool) or not isinstance(celebration_seconds, (int, float)) \
            or celebration_seconds < 0 or celebration_seconds > 86400:
        raise CountdownError("ช่วงเวลาฉลองไม่ถูกต้อง")

    target_year = year if year is not None else next_year(now)
    target = new_year_target(target_year)
    diff = target - now

    if diff > 0:
        phase = "before"
        seconds_left = diff
    elif now - target <= celebration_seconds:
        phase = "celebration"
        seconds_left = 0
    else:
        phase = "after"
        seconds_left = 0

    target_label = f"{target_year:04d}-01-01 00:00"
    return {
        "now": now,
        "timezone": TIMEZONE_NAME,
        "year": target_year,
        "target": target,
        "targetUtc": datetime(target_year, 1, 1, tzinfo=BANGKOK_TZ).astimezone(timezone.utc).timestamp(),
        "targetLabel": target_label,
        "phase": phase,
        "secondsLeft": int(seconds_left),
        "parts": parts(seconds_left),
        "bangkokNow": format_bangkok(now),
    }
