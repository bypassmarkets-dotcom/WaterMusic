"""Karaoke lyric engine.

Parses LRC lyric files, normalises manually entered lines, and provides
timestamp lookups used by the Host big screen for the synchronized lyric
display.  All timestamps are **milliseconds** (integers) as required by the
project data model::

    {
      "videoId": "dQw4w9WgXcQ",
      "title": "...", "artist": "...",
      "lines": [{"time": 0, "text": "First lyric line"}, ...],
      "source": "lrc" | "manual",
      "offsetMs": 0
    }

IMPORTANT: the engine never invents lyrics or timestamps.  Lyrics only ever
come from a crowd-sourced LRC text or from lines an operator typed in.
"""

from __future__ import annotations

import re
import time

MAX_LINES = 500
MAX_LINE_CHARS = 300
MAX_TEXT_BYTES = 64 * 1024
MAX_TIME_MS = 24 * 60 * 60 * 1000      # 24 h
MAX_OFFSET_MS = 10_000                 # +/- 10 s offset adjustment

SOURCES = ("lrc", "manual")

# [mm:ss.xx] / [mm:ss.xxx] / [mm:ss] / [mm:ss:xx] (rare) ; a line may carry several
_TIME_TAG_RE = re.compile(r"\[(\d{1,3}):(\d{1,2})(?:[.:](\d{1,3}))?\]")
_META_TAG_RE = re.compile(r"^\[(ti|ar|al|by|offset)\s*:\s*(.*?)\]\s*$", re.IGNORECASE)
# Enhanced-LRC word tags such as <00:12.34> -- stripped for plain line display
_WORD_TAG_RE = re.compile(r"<\d{1,3}:\d{1,2}(?:[.:]\d{1,3})?>")


class LyricsError(ValueError):
    """Invalid lyric payload (message is safe to show to the user, Thai)."""

    def __init__(self, message: str = "ข้อมูลเนื้อเพลงไม่ถูกต้อง", code: str = "lyrics_invalid"):
        super().__init__(message)
        self.code = code


def _frac_to_ms(frac: str | None) -> int:
    if not frac:
        return 0
    # LRC fractions are centiseconds in practice (".50" = 500 ms);
    # accept 1, 2 or 3 digits and treat them as fractional seconds.
    digits = (frac + "000")[:3]
    return int(digits)


def _clean_text(value: str) -> str:
    # Drop control characters except newlines handled by the caller.
    return "".join(ch for ch in value if ch >= " " or ch == "\t").strip()


def parse_lrc(text: str) -> dict:
    """Parse an LRC lyric text into ``{"lines", "offsetMs", "title", "artist"}``.

    ``lines`` only contains *timed* lines, sorted by time.  Blank lines are
    dropped.  The ``[offset:]`` tag (milliseconds, positive = lyrics later)
    is applied to every line, clamped with ``[offset:]`` shifted to >= 0.
    """
    if not isinstance(text, str):
        raise LyricsError("เนื้อเพลงต้องเป็นข้อความ")
    if len(text.encode("utf-8", "ignore")) > MAX_TEXT_BYTES:
        raise LyricsError("เนื้อเพลงยาวเกินไป (สูงสุด 64 KB)")
    text = text.lstrip("\ufeff").replace("\r\n", "\n").replace("\r", "\n")

    offset_ms = 0
    title = ""
    artist = ""
    raw_lines: list[tuple[int, str]] = []

    for raw in text.split("\n"):
        line = raw.strip()
        if not line:
            continue
        meta = _META_TAG_RE.match(line)
        if meta:
            key, value = meta.group(1).lower(), meta.group(2).strip()
            if key == "offset":
                try:
                    offset_ms = int(float(value))
                except ValueError:
                    offset_ms = 0
            elif key == "ti":
                title = _clean_text(value)[:200]
            elif key == "ar":
                artist = _clean_text(value)[:200]
            continue

        tags = list(_TIME_TAG_RE.finditer(line))
        if not tags:
            continue  # untagged text is ignored in an LRC file
        body = _clean_text(_WORD_TAG_RE.sub("", _TIME_TAG_RE.sub("", line)))
        if not body:
            continue
        if len(body) > MAX_LINE_CHARS:
            raise LyricsError("บรรทัดเนื้อเพลงยาวเกินไป")
        for tag in tags:
            minutes, seconds, frac = tag.group(1), tag.group(2), tag.group(3)
            ms = (int(minutes) * 60 + int(seconds)) * 1000 + _frac_to_ms(frac)
            if ms < 0 or ms > MAX_TIME_MS:
                continue
            raw_lines.append((ms, body))
        if len(raw_lines) > MAX_LINES * 4:
            raise LyricsError("เนื้อเพลงมีจำนวนบรรทัดมากเกินไป")

    if len(raw_lines) > MAX_LINES:
        raise LyricsError(f"เนื้อเพลงมีได้สูงสุด {MAX_LINES} บรรทัด")

    # Apply the LRC offset: positive offset means lyrics appear later.
    lines = [{"time": max(0, min(MAX_TIME_MS, t + offset_ms)), "text": body} for t, body in raw_lines]
    lines.sort(key=lambda l: l["time"])  # stable: same-timestamp lines keep order
    return {"lines": lines, "offsetMs": offset_ms, "title": title, "artist": artist}


def _coerce_time(value) -> int | None:
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise LyricsError("เวลาเนื้อเพลงต้องเป็นตัวเลข (มิลลิวินาที)")
    if value != value or value in (float("inf"), float("-inf")):  # NaN / inf
        raise LyricsError("เวลาเนื้อเพลงไม่ถูกต้อง")
    ms = int(round(value))
    if ms < 0 or ms > MAX_TIME_MS:
        raise LyricsError("เวลาเนื้อเพลงอยู่นอกช่วงที่รองรับ")
    return ms


def normalize_lines(lines) -> list[dict]:
    """Validate and normalise manually entered lyric lines.

    Each item: ``{"time": int|None, "text": str}``.  Timed lines are sorted by
    time (same-time lines keep their given order, e.g. TH/EN pairs).  Untimed
    lines (``time is None``) are kept as draft lines after the timed ones.
    """
    if not isinstance(lines, list):
        raise LyricsError("รายการเนื้อเพลงต้องเป็นลิสต์")
    if len(lines) > MAX_LINES:
        raise LyricsError(f"เนื้อเพลงมีได้สูงสุด {MAX_LINES} บรรทัด")
    timed: list[dict] = []
    untimed: list[dict] = []
    for item in lines:
        if not isinstance(item, dict):
            raise LyricsError("แต่ละบรรทัดต้องเป็นออบเจกต์ {time, text}")
        text = _clean_text(str(item.get("text") or ""))
        if not text:
            continue
        if len(text) > MAX_LINE_CHARS:
            raise LyricsError("บรรทัดเนื้อเพลงยาวเกินไป")
        t = _coerce_time(item.get("time"))
        if t is None:
            untimed.append({"time": None, "text": text})
        else:
            timed.append({"time": t, "text": text})
    timed.sort(key=lambda l: l["time"])
    return timed + untimed


def active_group(lines: list[dict], pos_ms: int) -> tuple[int, int] | None:
    """Return ``(start_index, end_index)`` of the lyric line(s) active at
    ``pos_ms``.

    Lines sharing the same timestamp are grouped (e.g. a Thai line and its
    English translation shown together).  Returns ``None`` before the first
    timed line or when there are no timed lines.
    """
    timed = [i for i, l in enumerate(lines) if l.get("time") is not None]
    if not timed:
        return None
    active = None
    for i in timed:
        if lines[i]["time"] <= pos_ms:
            active = i
        else:
            break
    if active is None:
        return None
    start = active
    t = lines[active]["time"]
    while start > 0 and lines[start - 1].get("time") == t:
        start -= 1
    end = active + 1
    while end < len(lines) and lines[end].get("time") == t:
        end += 1
    return start, end


def active_index(lines: list[dict], pos_ms: int) -> int:
    """Index of the current timed line (for highlight), or -1 before lyrics."""
    group = active_group(lines, pos_ms)
    return -1 if group is None else group[0]


def shift_lines(lines: list[dict], delta_ms: int) -> list[dict]:
    """Return a copy of ``lines`` with every timed line shifted by delta_ms
    (negative values clamp at 0).  Untimed lines are untouched."""
    out = []
    for line in lines:
        t = line.get("time")
        if t is None:
            out.append({"time": None, "text": line.get("text", "")})
        else:
            out.append({"time": max(0, min(MAX_TIME_MS, int(t) + int(delta_ms))), "text": line.get("text", "")})
    out.sort(key=lambda l: (l["time"] is None, l["time"] if l["time"] is not None else 0))
    return out


def normalize_offset(value) -> int:
    """Validate an operator lyric offset adjustment (milliseconds)."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise LyricsError("ค่า offset ต้องเป็นตัวเลข (มิลลิวินาที)")
    if value != value or value in (float("inf"), float("-inf")):
        raise LyricsError("ค่า offset ไม่ถูกต้อง")
    ms = int(value)  # truncate fractional milliseconds
    return max(-MAX_OFFSET_MS, min(MAX_OFFSET_MS, ms))


def serialize_lrc(lines: list[dict], *, title: str = "", artist: str = "") -> str:
    """Serialise timed lines back to an LRC text (for export / editing)."""
    meta = []
    if title:
        meta.append(f"[ti:{title}]")
    if artist:
        meta.append(f"[ar:{artist}]")
    body = []
    for line in lines:
        t = line.get("time")
        if t is None:
            continue
        t = int(t)
        minutes, rem = divmod(t, 60000)
        seconds, ms = divmod(rem, 1000)
        body.append(f"[{minutes:02d}:{seconds:02d}.{ms:03d}] {line.get('text', '')}")
    return "\n".join(meta + body)


def build_record(video_id: str, *, lrc: str | None = None, lines=None,
                 source: str = "lrc", title: str = "", artist: str = "") -> dict:
    """Build a stored lyric record for a song.

    Exactly one of ``lrc`` (LRC text) or ``lines`` (manual lines) is required.
    """
    if source not in SOURCES:
        raise LyricsError("แหล่งที่มาของเนื้อเพลงไม่รองรับ (ใช้ lrc หรือ manual)")
    if lrc is not None:
        parsed = parse_lrc(lrc)
        if not parsed["lines"]:
            raise LyricsError("ไม่พบบรรทัดเนื้อเพลงที่มีเวลา [mm:ss.xx] ในไฟล์ LRC")
        norm = parsed["lines"]
        # The parsed offset is already baked into the line times; keep 0.
        rec_title = title or parsed["title"]
        rec_artist = artist or parsed["artist"]
    elif lines is not None:
        norm = [l for l in normalize_lines(lines) if l["time"] is not None]
        rec_title, rec_artist = title, artist
    else:
        raise LyricsError("ต้องเลือกไฟล์ LRC หรือกรอกเนื้อเพลงเอง")
    saved = [l for l in norm if l["time"] is not None]
    return {
        "videoId": video_id,
        "title": rec_title[:200],
        "artist": rec_artist[:200],
        "lines": saved,
        "source": source,
        "offsetMs": 0,
        "updatedAt": time.time(),
    }


def public_lyrics(record: dict | None) -> dict | None:
    """Shape sent to clients (only what the browser needs)."""
    if not record:
        return None
    return {
        "videoId": record.get("videoId", ""),
        "title": record.get("title", ""),
        "artist": record.get("artist", ""),
        "lines": [{"time": l.get("time"), "text": l.get("text", "")} for l in record.get("lines", [])],
        "source": record.get("source", "manual"),
        "offsetMs": record.get("offsetMs", 0),
        "updatedAt": record.get("updatedAt", 0),
    }
