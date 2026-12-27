"""Unit tests for the New Year countdown helpers (backend.countdown).

All calculations use real system timestamps and the fixed Asia/Bangkok offset
(UTC+7, no DST) -- nothing is hardcoded per room.
"""

from datetime import datetime, timedelta, timezone

import pytest

from backend import countdown as cd

BKK = timezone(timedelta(hours=7))


def bkk_ts(year, month, day, hour=0, minute=0, second=0):
    return datetime(year, month, day, hour, minute, second, tzinfo=BKK).timestamp()


def test_bangkok_offset_is_utc_plus_7():
    assert cd.BANGKOK_UTC_OFFSET_SECONDS == 7 * 3600
    # 2026-12-31 17:00 UTC == 2027-01-01 00:00 Bangkok
    assert cd.bangkok_now(1798732800) == 1798732800 + 7 * 3600


def test_new_year_target_is_bangkok_midnight():
    target = cd.new_year_target(2027)
    assert target == bkk_ts(2027, 1, 1)
    assert datetime.fromtimestamp(target, BKK).strftime("%Y-%m-%d %H:%M:%S") == "2027-01-01 00:00:00"


def test_next_target_returns_upcoming_new_year():
    # 2026-12-27 12:00 Bangkok -> target is 2027
    now = bkk_ts(2026, 12, 27, 12)
    assert cd.next_target(now) == cd.new_year_target(2027)
    # 2026-01-15 -> target is 2027
    assert cd.next_target(bkk_ts(2026, 1, 15)) == cd.new_year_target(2027)
    # Just after 2027 New Year -> target is 2028
    assert cd.next_target(cd.new_year_target(2027) + 1) == cd.new_year_target(2028)


def test_parts_decompose_remaining_time():
    parts = cd.parts(3 * 86400 + 4 * 3600 + 5 * 60 + 6)
    assert parts == {"days": 3, "hours": 4, "minutes": 5, "seconds": 6}
    assert cd.parts(0) == {"days": 0, "hours": 0, "minutes": 0, "seconds": 0}
    assert cd.parts(-5) == {"days": 0, "hours": 0, "minutes": 0, "seconds": 0}


def test_payload_before_midnight():
    now = bkk_ts(2026, 12, 31, 23, 59, 0)
    p = cd.payload(now, year=2027)
    assert p["phase"] == "before"
    assert p["secondsLeft"] == 60
    assert p["parts"] == {"days": 0, "hours": 0, "minutes": 1, "seconds": 0}
    assert p["timezone"] == "Asia/Bangkok"
    assert p["target"] == bkk_ts(2027, 1, 1)
    assert p["targetLabel"] == "2027-01-01 00:00"
    assert p["now"] == now


def test_payload_at_midnight_is_celebration():
    p = cd.payload(bkk_ts(2027, 1, 1), year=2027)
    assert p["phase"] == "celebration"
    assert p["secondsLeft"] == 0


def test_payload_after_celebration_window():
    p = cd.payload(bkk_ts(2027, 1, 1, 12), year=2027)
    assert p["phase"] == "after"
    p2 = cd.payload(bkk_ts(2027, 1, 1, 12), year=2027, celebration_seconds=24 * 3600)
    assert p2["phase"] == "celebration"


def test_payload_defaults_to_next_new_year():
    now = bkk_ts(2026, 12, 27, 12)
    p = cd.payload(now)
    assert p["target"] == cd.new_year_target(2027)
    assert p["year"] == 2027
    assert p["phase"] == "before"


def test_payload_survives_reconnect_same_result():
    now = bkk_ts(2026, 12, 31, 23, 0, 0)
    assert cd.payload(now, 2027) == cd.payload(now, 2027)


def test_bangkok_datetime_formatting():
    assert cd.format_bangkok(bkk_ts(2026, 12, 31, 23, 59, 5)) == "2026-12-31 23:59:05"
    assert cd.format_bangkok(0) == "1970-01-01 07:00:00"


def test_payload_rejects_bad_types():
    with pytest.raises(cd.CountdownError):
        cd.payload("now")
    with pytest.raises(cd.CountdownError):
        cd.payload(1.0, year="2027")
    with pytest.raises(cd.CountdownError):
        cd.payload(1.0, year=1999)
