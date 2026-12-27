"""Unit tests for the karaoke lyrics engine (backend.lyrics).

TDD order: these tests were written before the implementation (RED -> GREEN).
"""

import pytest

from backend import lyrics


# ---------------------------------------------------------------- parse_lrc

def test_parse_lrc_basic_timestamps():
    text = "[00:10.00]First line\n[00:15.50]Second line\n[01:02.25]Third line"
    out = lyrics.parse_lrc(text)
    assert [l["time"] for l in out["lines"]] == [10000, 15500, 62250]
    assert [l["text"] for l in out["lines"]] == ["First line", "Second line", "Third line"]


def test_parse_lrc_centisecond_and_millisecond_precision():
    text = "[00:01.5]a\n[00:01.50]b\n[00:01.500]c"
    out = lyrics.parse_lrc(text)
    assert [l["time"] for l in out["lines"]] == [1500, 1500, 1500]


def test_parse_lrc_metadata_and_offset():
    text = "[ti:Test Song]\n[ar:Test Artist]\n[offset:+500]\n[00:10.00]Hello"
    out = lyrics.parse_lrc(text)
    assert out["title"] == "Test Song"
    assert out["artist"] == "Test Artist"
    assert out["offsetMs"] == 500
    # Positive LRC offset shifts lyric timestamps later.
    assert out["lines"][0]["time"] == 10500


def test_parse_lrc_negative_offset_clamps_at_zero():
    text = "[offset:-5000]\n[00:01.00]Early"
    out = lyrics.parse_lrc(text)
    assert out["lines"][0]["time"] == 0


def test_parse_lrc_multiple_tags_on_one_line():
    text = "[00:10.00][00:20.00]Chorus line"
    out = lyrics.parse_lrc(text)
    assert [l["time"] for l in out["lines"]] == [10000, 20000]
    assert all(l["text"] == "Chorus line" for l in out["lines"])


def test_parse_lrc_strips_word_level_tags():
    text = "[00:10.00]<00:10.00>Hel<00:10.50>lo <00:11.00>world"
    out = lyrics.parse_lrc(text)
    assert out["lines"][0]["text"] == "Hello world"


def test_parse_lrc_sorts_out_of_order_lines():
    text = "[00:20.00]Later\n[00:05.00]Earlier"
    out = lyrics.parse_lrc(text)
    assert [l["time"] for l in out["lines"]] == [5000, 20000]


def test_parse_lrc_drops_blank_lyric_lines():
    text = "[00:01.00]One\n[00:02.00]\n[00:03.00]   \n[00:04.00]Two"
    out = lyrics.parse_lrc(text)
    assert [l["text"] for l in out["lines"]] == ["One", "Two"]


def test_parse_lrc_empty_input():
    out = lyrics.parse_lrc("")
    assert out["lines"] == []
    assert out["offsetMs"] == 0


def test_parse_lrc_rejects_too_many_lines():
    text = "\n".join(f"[00:{i // 60:02d}.{i % 60:02d}]x" for i in range(lyrics.MAX_LINES + 5))
    with pytest.raises(lyrics.LyricsError):
        lyrics.parse_lrc(text)


def test_parse_lrc_rejects_oversize_text():
    with pytest.raises(lyrics.LyricsError):
        lyrics.parse_lrc("[00:01.00]" + "ก" * (lyrics.MAX_LINE_CHARS + 5))


def test_parse_lrc_rejects_non_string():
    with pytest.raises(lyrics.LyricsError):
        lyrics.parse_lrc(None)


def test_parse_lrc_accepts_crlf_and_bom():
    text = "\ufeff[00:01.00]Line\r\n[00:02.00]Line two\r\n"
    out = lyrics.parse_lrc(text)
    assert [l["text"] for l in out["lines"]] == ["Line", "Line two"]


# ---------------------------------------------------------------- normalize_lines

def test_normalize_lines_manual_timed():
    lines = lyrics.normalize_lines([
        {"time": 5000, "text": "Second"},
        {"time": 1000, "text": "First"},
    ])
    assert [(l["time"], l["text"]) for l in lines] == [(1000, "First"), (5000, "Second")]


def test_normalize_lines_allows_untimed_draft_lines():
    lines = lyrics.normalize_lines([{"time": None, "text": "Draft A"}, {"time": 1000, "text": "Timed"}])
    assert lines[0]["time"] == 1000
    assert lines[1] == {"time": None, "text": "Draft A"}


def test_normalize_lines_rejects_bad_time_type():
    with pytest.raises(lyrics.LyricsError):
        lyrics.normalize_lines([{"time": "abc", "text": "x"}])


def test_normalize_lines_rejects_negative_or_huge_time():
    with pytest.raises(lyrics.LyricsError):
        lyrics.normalize_lines([{"time": -1, "text": "x"}])
    with pytest.raises(lyrics.LyricsError):
        lyrics.normalize_lines([{"time": lyrics.MAX_TIME_MS + 1, "text": "x"}])


def test_normalize_lines_rejects_non_list():
    with pytest.raises(lyrics.LyricsError):
        lyrics.normalize_lines("nope")


def test_normalize_lines_keeps_same_timestamp_duplicates_in_order():
    lines = lyrics.normalize_lines([
        {"time": 1000, "text": "EN line"},
        {"time": 1000, "text": "TH line"},
    ])
    assert [l["text"] for l in lines] == ["EN line", "TH line"]


# ---------------------------------------------------------------- active group

def test_active_group_no_lines():
    assert lyrics.active_group([], 0) is None


def test_active_group_before_first_line():
    lines = [{"time": 5000, "text": "a"}, {"time": 9000, "text": "b"}]
    assert lyrics.active_group(lines, 0) is None
    assert lyrics.active_group(lines, 4999) is None


def test_active_group_finds_current_line():
    lines = [{"time": 5000, "text": "a"}, {"time": 9000, "text": "b"}, {"time": 12000, "text": "c"}]
    assert lyrics.active_group(lines, 5000) == (0, 1)
    assert lyrics.active_group(lines, 8999) == (0, 1)
    assert lyrics.active_group(lines, 9000) == (1, 2)
    assert lyrics.active_group(lines, 999999) == (2, 3)


def test_active_group_groups_equal_timestamps():
    lines = [
        {"time": 1000, "text": "TH"},
        {"time": 1000, "text": "EN"},
        {"time": 5000, "text": "next"},
    ]
    assert lyrics.active_group(lines, 1500) == (0, 2)
    assert lyrics.active_group(lines, 5000) == (2, 3)


def test_active_group_ignores_untimed_lines():
    lines = [{"time": None, "text": "draft"}, {"time": 1000, "text": "timed"}]
    assert lyrics.active_group(lines, 0) is None
    assert lyrics.active_group(lines, 2000) == (1, 2)


# ---------------------------------------------------------------- offset / shift

def test_shift_lines_moves_times_and_clamps():
    lines = [{"time": 1000, "text": "a"}, {"time": 5000, "text": "b"}, {"time": None, "text": "d"}]
    shifted = lyrics.shift_lines(lines, -2000)
    assert [l["time"] for l in shifted] == [0, 3000, None]
    # original list untouched
    assert lines[0]["time"] == 1000


def test_normalize_offset_clamps_and_rejects_bad_values():
    assert lyrics.normalize_offset(0) == 0
    assert lyrics.normalize_offset(1234.9) == 1234
    assert lyrics.normalize_offset(-999999) == -lyrics.MAX_OFFSET_MS
    assert lyrics.normalize_offset(999999) == lyrics.MAX_OFFSET_MS
    with pytest.raises(lyrics.LyricsError):
        lyrics.normalize_offset("abc")
    with pytest.raises(lyrics.LyricsError):
        lyrics.normalize_offset(True)


# ---------------------------------------------------------------- serialize

def test_serialize_lrc_round_trip():
    lines = [
        {"time": 1000, "text": "First"},
        {"time": 61234, "text": "Second"},
        {"time": None, "text": "draft"},
    ]
    out = lyrics.serialize_lrc(lines)
    assert "[00:01.000] First" in out
    assert "[01:01.234] Second" in out
    reparsed = lyrics.parse_lrc(out)
    assert [l["time"] for l in reparsed["lines"]] == [1000, 61234]


# ---------------------------------------------------------------- lyrics record

def test_build_lyrics_record_from_lrc():
    rec = lyrics.build_record("dQw4w9WgXcQ", lrc="[00:01.00]Hi")
    assert rec["videoId"] == "dQw4w9WgXcQ"
    assert rec["source"] == "lrc"
    assert rec["lines"] == [{"time": 1000, "text": "Hi"}]
    assert rec["offsetMs"] == 0
    assert rec["updatedAt"] > 0


def test_build_record_rejects_unknown_source():
    with pytest.raises(lyrics.LyricsError):
        lyrics.build_record("dQw4w9WgXcQ", lines=[], source="youtube-auto")


def test_build_record_manual_lines():
    rec = lyrics.build_record("abcdefghijk", lines=[{"time": 2000, "text": "Manual"}], source="manual")
    assert rec["source"] == "manual"
    assert rec["lines"] == [{"time": 2000, "text": "Manual"}]


def test_build_record_requires_lines_or_lrc():
    with pytest.raises(lyrics.LyricsError):
        lyrics.build_record("abcdefghijk")


def test_record_for_song_payload_shape():
    rec = lyrics.build_record("abcdefghijk", lrc="[00:01.00]Hi", title="T", artist="A")
    payload = lyrics.public_lyrics(rec)
    assert payload["videoId"] == "abcdefghijk"
    assert payload["lines"] == [{"time": 1000, "text": "Hi"}]
    assert payload["title"] == "T"
    assert payload["artist"] == "A"
    assert "updatedAt" in payload
