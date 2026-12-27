#!/usr/bin/env python3
"""WaterMusic — "Music Shooter"-style party jukebox.

Guests join with a nickname and a room PIN or encrypted QR invitation. A YouTube
link adds a song; text searches YouTube. The big screen plays the previews
(youtube preview player, left) with the queue always live on the right.
An admin password gives remote control from any device.

Live updates over Server-Sent Events.
"""

import base64
import gzip
import hashlib
import ipaddress
import json
import math
import os
import re
import secrets
import signal
import tempfile
import threading
import time
import traceback
import urllib.parse
import urllib.request
from collections import OrderedDict
from concurrent.futures import Future, ThreadPoolExecutor, wait
from functools import lru_cache
from http.client import HTTPException
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from queue import Full, Queue

import qrcode
import qrcode.image.svg
from cryptography.fernet import Fernet, InvalidToken

from backend import countdown as countdown_engine
from backend import lyrics as lyric_engine
from backend import party as party_engine
from backend import queue as queue_engine

BASE_DIR = Path(__file__).resolve().parent
PUBLIC_DIR = BASE_DIR / "public"
ROOMS_FILE = BASE_DIR / "rooms.json"
LYRICS_FILE = BASE_DIR / "lyrics.json"
LYRICS_FORMAT_V1 = b"WaterMusic encrypted lyrics v1\n"  # one map shared by every room
LYRICS_FORMAT = b"WaterMusic encrypted lyrics v2\n"     # one map per room

# Selectable party avatars (emoji).  Guests pick one when joining.
AVATARS = ["🎤", "🎸", "🎧", "🌟", "🔥", "😎", "🦄", "🐱", "🐶", "🍀", "👑", "💫"]
DEFAULT_AVATAR = AVATARS[0]


def _watermusic_env(name: str, default: str = "") -> str:
    # Keep existing deployments working while their environment is migrated.
    return os.environ.get(f"WATERMUSIC_{name}", os.environ.get(f"WATERWEB_{name}", default))


HOST = _watermusic_env("HOST", "127.0.0.1")
PORT = int(_watermusic_env("PORT", "8080"))
PUBLIC_URL = _watermusic_env("PUBLIC_URL", f"http://localhost:{PORT}").rstrip("/")
_public_url = urllib.parse.urlsplit(PUBLIC_URL)
PUBLIC_ORIGIN = f"{_public_url.scheme}://{_public_url.netloc}"
BASE_PATH = _watermusic_env("BASE").rstrip("/")
YOUTUBE_API_KEY = _watermusic_env("YOUTUBE_API_KEY").strip()

UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/120.0 Safari/537.36"
)

VIDEO_ID_RE = re.compile(r"^[A-Za-z0-9_-]{11}$")
# อักขระที่ทำให้ลิงก์/QR พัง เวลาใส่ใน URL
NAME_BAD_RE = re.compile(r'[/\\?#%&=+:;@$^*"<>|{}\[\]`]')
MAX_QUEUE = 300
MAX_JSON_BYTES = 16 * 1024
GUEST_STALE = 75          # seconds until a guest is no longer counted online
HOST_TIMEOUT = 300        # close the room if the big screen is gone this long
ROOM_TTL_AFTER_CLOSE = 300
ROOMS_FORMAT = b"WaterMusic encrypted rooms v1\n"
HOST_COOKIE = "__Host-wmh"
ADMIN_COOKIE = "__Host-wma"
GUEST_COOKIE = "__Host-wmg"
LEGACY_GUEST_COOKIE = "wmg"
TOKEN_RE = re.compile(r"[A-Za-z0-9_-]{22,64}")
COOKIE_MAX_AGE = 14 * 86400
# Public-use limits. Mobile carriers put many people behind one address, so the
# per-address limits are deliberately generous.
MAX_ROOMS = int(_watermusic_env("MAX_ROOMS", "300"))                       # open rooms at once
ROOM_CREATE_LIMIT = int(_watermusic_env("ROOMS_PER_IP", "20"))             # new rooms per address
ROOM_CREATE_WINDOW = 600.0
SEARCH_LIMIT = 15                                                          # searches per participant
SEARCH_IP_LIMIT = int(_watermusic_env("SEARCHES_PER_IP", "120"))           # searches per address
SEARCH_WINDOW = 60.0
SEARCH_WAIT = 4.0         # seconds a search may wait for a free slot
SEARCH_CACHE_TTL = 600.0
SEARCH_CACHE_MAX = 500
MAX_ROOM_LYRICS = 100     # songs with lyrics per room

# ---------------- ความปลอดภัย: hash + กันเดาสุ่ม ----------------

def _hash_token(token: str) -> str:
    return hashlib.sha256(("wm.tok." + (token or "")).encode("utf-8")).hexdigest()


def _hash_password(password: str, salt: bytes | None = None) -> dict:
    salt = salt or secrets.token_bytes(16)
    key = hashlib.scrypt(password.encode("utf-8"), salt=salt, n=2 ** 14, r=8, p=1, maxmem=2 ** 25)
    return {"salt": salt.hex(), "hash": key.hex()}


def _verify_password(password: str, saved) -> bool:
    try:
        if isinstance(saved, dict) and saved.get("salt") and saved.get("hash"):
            return secrets.compare_digest(_hash_password(password, bytes.fromhex(saved["salt"]))["hash"], saved["hash"])
    except (TypeError, ValueError):
        return False
    return False


def _sync_directory(path: Path) -> None:
    if os.name == "posix":
        fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)


def _load_cipher(suffix: str, create: bool = True) -> Fernet:
    state_dir = Path(os.environ.get("XDG_STATE_HOME") or Path.home() / ".local" / "state") / "watermusic"
    key_file = state_dir / f"{_hash_token(str(BASE_DIR))[:16]}{suffix}"
    try:
        key = key_file.read_bytes()
    except FileNotFoundError:
        if not create:
            raise
        state_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
        # Publish a complete key atomically, without replacing another process's key.
        with tempfile.NamedTemporaryFile(dir=state_dir) as temp:
            temp.write(Fernet.generate_key())
            temp.flush()
            os.fsync(temp.fileno())
            try:
                os.link(temp.name, key_file)
            except FileExistsError:
                pass
        _sync_directory(state_dir)
        key = key_file.read_bytes()
    if key_file.stat().st_mode & 0o077:
        raise PermissionError(f"WaterMusic key permissions must be private: {key_file}")
    return Fernet(key)


@lru_cache(maxsize=1)
def invite_cipher() -> Fernet:
    return _load_cipher(".key")


@lru_cache(maxsize=1)
def rooms_cipher() -> Fernet:
    try:
        with ROOMS_FILE.open("rb") as file:
            encrypted = file.read(len(ROOMS_FORMAT)) == ROOMS_FORMAT
    except FileNotFoundError:
        encrypted = False
    return _load_cipher(".rooms.key", create=not encrypted)


def invite_pin(invite: str) -> str:
    if not invite:
        return ""
    try:
        return invite_cipher().decrypt(invite.encode("ascii")).decode("ascii")
    except (InvalidToken, UnicodeError):
        return ""


def guest_nickname(body: dict) -> str:
    raw = body.get("nickname")
    nickname = _clean_str(raw, 25) if isinstance(raw, str) else ""
    if not 1 <= len(nickname) <= 24:
        raise ValueError("ใส่ชื่อเล่น 1–24 ตัวอักษร")
    return nickname


def guest_avatar(value) -> str:
    """Pick one of the selectable party avatars (falls back to the default)."""
    if isinstance(value, str) and value in AVATARS:
        return value
    return DEFAULT_AVATAR


RATE_HITS: dict = {}
RATE_LOCK = threading.Lock()
RATE_WINDOW = 40.0
PASSWORD_WORK = threading.BoundedSemaphore(4)
SEARCH_WORK = threading.BoundedSemaphore(8)


def rate_limited(tag: str) -> bool:
    cutoff = time.monotonic() - RATE_WINDOW
    with RATE_LOCK:
        hits = [t for t in RATE_HITS.get(tag, []) if t > cutoff]
        if hits:
            RATE_HITS[tag] = hits
        else:
            RATE_HITS.pop(tag, None)
        return len(hits) >= 5


def rate_fail(tag: str) -> None:
    with RATE_LOCK:
        RATE_HITS.setdefault(tag, []).append(time.monotonic())


USAGE: dict = {}  # tag -> (window seconds, [monotonic timestamps])


def take_quota(tag: str, limit: int, window: float) -> bool:
    """Record one use of ``tag``; False when ``limit`` uses fall inside ``window``."""
    now = time.monotonic()
    with RATE_LOCK:
        hits = [t for t in USAGE.get(tag, (window, []))[1] if t > now - window]
        allowed = len(hits) < limit
        if allowed:
            hits.append(now)
        USAGE[tag] = (window, hits)
        return allowed


def prune_quotas() -> None:
    now = time.monotonic()
    with RATE_LOCK:
        for tag, (window, hits) in list(USAGE.items()):
            if not hits or hits[-1] <= now - window:
                del USAGE[tag]


def client_address_key(peer: str, forwarded: str) -> str:
    """Address used for per-visitor limits, or "" when it cannot be known.

    The last X-Forwarded-For entry is the one our own reverse proxy wrote. It is
    believed only when the connection comes from a local or private address. A
    local proxy that sends no header yields "", so visitors never share one limit.
    """
    try:
        address = ipaddress.ip_address(peer.split("%", 1)[0])
        if address.is_loopback or address.is_private:
            last = forwarded.rsplit(",", 1)[-1].strip()
            if last:
                address = ipaddress.ip_address(last)
            elif address.is_loopback:
                return ""
    except ValueError:
        return ""
    if address.version == 6:
        if address.ipv4_mapped:
            return str(address.ipv4_mapped)
        return str(ipaddress.ip_network((address, 64), strict=False))
    return str(address)


# --------------------------------------------------------------------------- #
# Rooms
# --------------------------------------------------------------------------- #

ROOMS = {}
LOCK = threading.Lock()


def room_key(name: str) -> str:
    # case-sensitive: เก็บชื่อตามที่พิมพ์ (ตัดเฉพาะช่องว่างหน้า-หลัง)
    return name.strip()[:40] if isinstance(name, str) else ""


def valid_name(name: str) -> bool:
    n = (name or "").strip()
    if not 1 <= len(n) <= 40:
        return False
    if NAME_BAD_RE.search(n):
        return False
    if any(ord(c) < 32 or ord(c) == 127 or 0xD800 <= ord(c) <= 0xDFFF for c in n):
        return False
    if n.strip(".") == "":   # ".", ".." ฯลฯ
        return False
    return True


def new_room(key: str, password: dict) -> dict:
    return {
        "key": key,
        "password": password,
        "host_token_hash": "",   # เก็บเฉพาะค่า hash — ตัวจริงออกให้ตอน claim เท่านั้น
        "host_session": "",     # public generation ID; never authorizes without the cookie
        "host_expires_at": 0.0,
        "host_seen": time.time(),
        "queue": [],
        "history": [],           # finished singer requests (completed / skipped / cancelled)
        "now": None,
        "votes": {},             # queue item id -> [guest id] (song voting)
        "reactions": [],         # recent party reactions (applause, hearts, fireworks…)
        "reactionTimes": {},     # guest id -> [timestamps] (rate limit)
        "reactionTotals": {},    # guest id -> total reactions (leaderboard)
        "luckyWinners": [],      # lucky-draw winners in the current round
        "party": party_engine.default_settings(),
        "draw": None,            # latest random-singer / lucky-draw announcement
        "lyrics_rev": 0,         # bumped whenever the room's lyrics change
        "lyrics_id": secrets.token_urlsafe(24),  # which lyrics store the room uses
        "playing": False,
        "pos": 0.0,
        "at": time.time(),
        "dur": 0.0,
        "admins": {},
        "guest_invite": "",
        "guest_sessions": {},
        "seen": {},          # clientId -> last seen
        "seq": 0,
        "cmd_seq": 0,
        "cmd": None,
        "play_guard_until": 0.0,
        "playback_revision": 0,
        "last_skip": None,
        "accepting": True,
        "song_limit": 0,
        "fullscreen": False,
        "cond": threading.Condition(),
        "created_at": time.time(),
        "closed": None,
        "closed_at": None,
    }


def get_room(key: str):
    with LOCK:
        return ROOMS.get(room_key(key))


def get_or_die(key: str):
    room = get_room(key)
    if not room:
        raise RoomNotFound
    if room["closed"]:
        raise RoomClosed(room["closed"])
    return room


class RoomClosed(Exception):
    pass


class RoomNotFound(Exception):
    pass


class GuestJoinRequired(Exception):
    pass


class StaffRequired(Exception):
    pass


SAVE_TIMER = None
SAVE_LK = threading.Lock()
SAVE_FILE_LOCK = threading.Lock()


def schedule_save() -> None:
    """หน่วงการเขียนไฟล์ (อย่างน้อย ~5 วิ/ครั้ง) — เร็วขึ้นทุกคำสั่ง ข้อมูลยังปลอดภัย"""
    global SAVE_TIMER
    with SAVE_LK:
        if SAVE_TIMER is None:
            SAVE_TIMER = threading.Timer(5.0, _flush_save)
            SAVE_TIMER.daemon = True
            SAVE_TIMER.start()


def _flush_save() -> None:
    global SAVE_TIMER
    with SAVE_LK:
        SAVE_TIMER = None
    save_rooms()


def bump(room: dict) -> None:
    with room["cond"]:
        room["seq"] += 1
        room["cond"].notify_all()
    schedule_save()


def touch_guest(room: dict, client_id: str) -> None:
    if client_id:
        room["seen"][client_id] = time.time()


def guests_online(room: dict) -> int:
    now = time.time()
    return sum(1 for ts in room["seen"].values() if now - ts < GUEST_STALE)


def host_session_valid(room: dict) -> bool:
    return bool(room["host_token_hash"]) and time.time() < room["host_expires_at"]


def host_active(room: dict) -> bool:
    return host_session_valid(room) and (time.time() - room["host_seen"]) < 45


def effective_playing(room: dict) -> bool:
    """The clock only runs while the big screen really is playing (and reporting)."""
    if not room["playing"] or not room["now"]:
        return False
    if not host_active(room):
        return False
    # the big screen reports every few seconds — if reports stop, freeze the clock
    return (time.time() - float(room.get("at") or 0)) < 14


def decorated(item: dict, viewer: str) -> dict:
    return {
        "id": item["id"],
        "videoId": item["videoId"],
        "title": item["title"],
        "author": item["author"],
        "thumb": item["thumb"],
        "art": item.get("art") or item["thumb"],
        "duration": item["duration"],
        "nickname": item.get("nickname", ""),
        "avatar": item.get("avatar") or DEFAULT_AVATAR,
        "mode": item.get("mode", "solo"),
        "members": list(item.get("members") or []),
        "singers": queue_engine.singers_of(item),
        "status": item.get("status", "waiting"),
        "requestedAt": item.get("requestedAt") or item.get("at"),
        "mine": bool(viewer) and item.get("by") == viewer,
    }


def queued_by(room: dict, viewer: str) -> int:
    return queue_engine.queued_by(room, viewer)


def public_state(room: dict, guest: dict | None = None) -> dict:
    viewer = guest["id"] if guest else ""
    queue = [decorated(i, viewer) for i in room["queue"]]
    votes = room.get("votes") or {}
    now = decorated(room["now"], viewer) if room["now"] else None
    queue_votes = {i["id"]: len(votes.get(i["id"]) or []) for i in queue if votes.get(i["id"])}
    voted = sorted(item_id for item_id, voters in votes.items() if viewer and viewer in (voters or []))
    return {
        "room": room["key"],
        "closed": room["closed"],
        "guests": guests_online(room),
        "hostActive": host_active(room),
        "nickname": guest["nickname"] if guest else "",
        "avatar": (guest.get("avatar") or DEFAULT_AVATAR) if guest else "",
        "now": now,
        "queue": queue,
        "mine": queued_by(room, viewer),
        "queueVotes": queue_votes,
        "voted": voted,
        "party": party_engine.public_party(room),
        "draw": room.get("draw"),
        "lyricsRev": room.get("lyrics_rev", 0),
        "countdown": countdown_engine.payload(),
        "playback": {
            "playing": effective_playing(room),
            "requestedPlaying": room["playing"],
            "revision": room["playback_revision"],
            "pos": room["pos"],
            "at": room["at"],
            "dur": room["dur"] or (room["now"] or {}).get("duration") or 0,
        },
        "cmd": {"action": room["cmd"], "seq": room["cmd_seq"]},
        "lastSkip": room.get("last_skip"),
        "accepting": room.get("accepting", True),
        "songLimit": room["song_limit"],
        "fullscreen": bool(room.get("fullscreen", False)),
        "seq": room["seq"],
    }


# ---- lyrics store, one map per room (encrypted, server-side) -------------- #

LYRICS: dict = {}  # lyrics id -> {"usedAt": epoch, "videos": {video id: record}}
LYRICS_LOCK = threading.Lock()


class LyricsFull(Exception):
    pass


def lyrics_id(key: str, password: str) -> str:
    """Stable id for a room name + password.

    Reopening a room with the same password finds its lyrics again; anyone else
    who takes the same name later gets an empty store.
    """
    salt = hashlib.sha256(b"lyrics|" + key.encode("utf-8")).digest()[:16]
    return _hash_password(password, salt)["hash"]


def lyrics_get(room: dict, video_id: str) -> dict | None:
    with LYRICS_LOCK:
        record = LYRICS.get(room["lyrics_id"], {}).get("videos", {}).get(video_id)
        return json.loads(json.dumps(record)) if record else None


def lyrics_put(room: dict, record: dict) -> None:
    with LYRICS_LOCK:
        bucket = LYRICS.setdefault(room["lyrics_id"], {"usedAt": 0.0, "videos": {}})
        if record["videoId"] not in bucket["videos"] and len(bucket["videos"]) >= MAX_ROOM_LYRICS:
            raise LyricsFull
        bucket["videos"][record["videoId"]] = record
        bucket["usedAt"] = time.time()
    save_lyrics()


def lyrics_delete(room: dict, video_id: str) -> bool:
    with LYRICS_LOCK:
        bucket = LYRICS.get(room["lyrics_id"], {"videos": {}})
        removed = bucket["videos"].pop(video_id, None) is not None
        if removed and not bucket["videos"]:
            LYRICS.pop(room["lyrics_id"], None)
    if removed:
        save_lyrics()
    return removed


def prune_lyrics() -> None:
    """Forget lyrics of rooms that have not been open for COOKIE_MAX_AGE."""
    now = time.time()
    with LOCK:
        live = {room["lyrics_id"] for room in ROOMS.values() if not room["closed"]}
    with LYRICS_LOCK:
        for bucket_id, bucket in LYRICS.items():
            if bucket_id in live:
                bucket["usedAt"] = now
        stale = [k for k, bucket in LYRICS.items() if now - bucket["usedAt"] > COOKIE_MAX_AGE]
        for bucket_id in stale:
            del LYRICS[bucket_id]
    if stale:
        save_lyrics()


def save_lyrics(*, required: bool = False) -> None:
    try:
        with SAVE_FILE_LOCK:
            with LYRICS_LOCK:
                snapshot = json.dumps(LYRICS, allow_nan=False).encode("utf-8")
            encrypted = rooms_cipher().encrypt(snapshot)
            temp = None
            try:
                with tempfile.NamedTemporaryFile(dir=LYRICS_FILE.parent, delete=False) as file:
                    temp = Path(file.name)
                    file.write(LYRICS_FORMAT + encrypted)
                    file.flush()
                    os.fsync(file.fileno())
                temp.replace(LYRICS_FILE)
                _sync_directory(LYRICS_FILE.parent)
            finally:
                if temp is not None:
                    temp.unlink(missing_ok=True)
    except Exception:  # noqa: BLE001
        if required:
            raise
        traceback.print_exc()


def load_lyrics() -> None:
    try:
        raw = LYRICS_FILE.read_bytes()
    except FileNotFoundError:
        return
    legacy = raw.startswith(LYRICS_FORMAT_V1)
    if not legacy and not raw.startswith(LYRICS_FORMAT):
        raise RuntimeError(f"Unable to read lyric store at {LYRICS_FILE}; the file was left untouched.")
    try:
        data = json.loads(rooms_cipher().decrypt(raw[len(LYRICS_FORMAT):]))
        if not isinstance(data, dict):
            raise ValueError("expected a lyric map")
    except (InvalidToken, OSError, ValueError):
        raise RuntimeError(f"Unable to read lyric store at {LYRICS_FILE}; the file was left untouched.") from None
    def records(videos) -> dict:
        if not isinstance(videos, dict):
            return {}
        return {
            video_id: {**record, "videoId": video_id}
            for video_id, record in videos.items()
            if isinstance(record, dict) and VIDEO_ID_RE.fullmatch(str(video_id))
        }

    now = time.time()
    with LYRICS_LOCK:
        LYRICS.clear()
        if legacy:
            # The old store was shared: every room that is still open keeps a copy.
            for room in ROOMS.values():
                if not room["closed"] and data:
                    LYRICS[room["lyrics_id"]] = {"usedAt": now, "videos": records(data)}
        else:
            for bucket_id, bucket in data.items():
                if isinstance(bucket, dict):
                    LYRICS[bucket_id] = {
                        "usedAt": float(bucket.get("usedAt") or now),
                        "videos": records(bucket.get("videos")),
                    }
    if legacy:
        backup = LYRICS_FILE.with_name(LYRICS_FILE.name + ".v1")
        if not backup.exists():
            fd = os.open(backup, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(fd, "wb") as file:
                file.write(raw)
        save_lyrics(required=True)


# ---- persistence (cheap: rooms survive a service restart) ------------------ #

def _dumpable():
    out = {}
    with LOCK:
        rooms = list(ROOMS.items())
    for key, room in rooms:
        with room["cond"]:
            snap = {k: v for k, v in room.items() if k != "cond"}
            snap["seen"] = {}
            snap["queue"] = [item.copy() for item in room["queue"]]
            snap["now"] = room["now"].copy() if room["now"] else None
            snap["admins"] = room["admins"].copy()
            snap["guest_sessions"] = {k: v.copy() for k, v in room["guest_sessions"].items()}
            out[key] = snap
    return out


def save_rooms(*, required: bool = False):
    try:
        with SAVE_FILE_LOCK:
            snapshot = json.dumps(_dumpable(), allow_nan=False).encode("utf-8")
            encrypted = rooms_cipher().encrypt(snapshot)
            temp = None
            try:
                with tempfile.NamedTemporaryFile(dir=ROOMS_FILE.parent, delete=False) as file:
                    temp = Path(file.name)
                    file.write(ROOMS_FORMAT + encrypted)
                    file.flush()
                    os.fsync(file.fileno())
                temp.replace(ROOMS_FILE)
                _sync_directory(ROOMS_FILE.parent)
            finally:
                if temp is not None:
                    temp.unlink(missing_ok=True)
    except Exception:  # noqa: BLE001
        if required:
            raise
        traceback.print_exc()


def load_rooms():
    try:
        raw = ROOMS_FILE.read_bytes()
    except FileNotFoundError:
        return
    encrypted = raw.startswith(ROOMS_FORMAT)
    try:
        data = json.loads(rooms_cipher().decrypt(raw[len(ROOMS_FORMAT):]) if encrypted else raw)
        if not isinstance(data, dict):
            raise ValueError("expected a room map")
    except (InvalidToken, OSError, ValueError):
        raise RuntimeError(f"Unable to read room state at {ROOMS_FILE}; the file was left untouched.") from None
    migrated_at = time.time()
    for key, snap in data.items():
        password = snap.get("password", "")
        if isinstance(password, str):
            password = _hash_password(password)
        room = new_room(snap["key"], password)
        room.update({k: v for k, v in snap.items() if k not in ("cond",)})
        room["password"] = password
        room["seen"] = {}
        room.pop("host_token", None)
        if not encrypted:
            # Staff sign in again. Keep guest ownership and give the Host time to return.
            room["host_token_hash"] = ""
            room["host_session"] = ""
            room["host_expires_at"] = 0.0
            room["host_seen"] = migrated_at
            room["admins"] = {}
            for guest in room["guest_sessions"].values():
                guest["expires_at"] = migrated_at + COOKIE_MAX_AGE
                guest["legacy_cookie"] = True
        for item in room["queue"] + ([room["now"]] if room["now"] else []):
            item["thumb"] = youtube_thumbnail(item.get("thumb"), item["videoId"])
            item["art"] = youtube_thumbnail(item.get("art") or item["thumb"], item["videoId"])
            # Singer-queue fields added in 2.0 — old saved items get safe defaults.
            item.setdefault("mode", "solo")
            item.setdefault("members", [])
            item.setdefault("avatar", DEFAULT_AVATAR)
            item.setdefault("requestedAt", item.get("at") or time.time())
            item.setdefault("startedAt", None)
            item.setdefault("endedAt", None)
            item["singers"] = queue_engine.singers_of(item)
        if room.get("now"):
            room["now"]["status"] = "singing"
        for obj in room.get("queue") or []:
            obj.setdefault("status", "waiting")
        for guest in room.get("guest_sessions", {}).values():
            guest.setdefault("avatar", DEFAULT_AVATAR)
        if room["closed"]:
            room["closed_at"] = room.get("closed_at") or time.time()
        ROOMS[key] = room
    if not encrypted:
        save_rooms(required=True)


# --------------------------------------------------------------------------- #
# YouTube helpers
# --------------------------------------------------------------------------- #

AGE_WORKERS = 14
AGE_POOL = ThreadPoolExecutor(max_workers=AGE_WORKERS, thread_name_prefix="youtube-age")
AGE_PENDING: dict[str, Future] = {}
AGE_CACHE: OrderedDict[str, tuple[bool | None, float]] = OrderedDict()
AGE_LOCK = threading.Lock()
AGE_API_WORK = threading.BoundedSemaphore(4)


def _text(node) -> str:
    if not node:
        return ""
    if isinstance(node, str):
        return node
    if "simpleText" in node:
        return node["simpleText"]
    if "runs" in node:
        return "".join(r.get("text", "") for r in node["runs"])
    return ""


def _dur_secs(text: str):
    text = (text or "").strip()
    if not text:
        return None
    parts = text.split(":")
    try:
        nums = [int(p) for p in parts]
    except ValueError:
        return None
    secs = 0
    for n in nums:
        secs = secs * 60 + n
    return secs or None


def yt_search(query: str, limit: int = 12) -> list:
    url = "https://www.youtube.com/results?search_query=" + urllib.parse.quote_plus(query)
    req = urllib.request.Request(
        url,
        headers={"User-Agent": UA, "Accept-Language": "en-US,en;q=0.9", "Cookie": "CONSENT=YES+1"},
    )
    with urllib.request.urlopen(req, timeout=12) as resp:
        html = resp.read().decode("utf-8", "replace")
    m = re.search(r"var ytInitialData = (\{.*?\});</script>", html)
    if not m:
        raise RuntimeError("could not parse YouTube results")
    data = json.loads(m.group(1))

    found, seen = [], set()

    def walk(node):
        if len(found) >= limit:
            return
        if isinstance(node, dict):
            vr = node.get("videoRenderer")
            if isinstance(vr, dict):
                vid = vr.get("videoId")
                if isinstance(vid, str) and VIDEO_ID_RE.fullmatch(vid) and vid not in seen:
                    seen.add(vid)
                    thumbs = (vr.get("thumbnail") or {}).get("thumbnails") or []
                    thumb = (
                        thumbs[-1]["url"]
                        if thumbs
                        else f"https://i.ytimg.com/vi/{vid}/hqdefault.jpg"
                    )
                    if thumb.startswith("//"):
                        thumb = "https:" + thumb
                    thumb = youtube_thumbnail(thumb, vid)
                    art = re.sub(r"/[^/]+$", "/hqdefault.jpg", thumb)
                    found.append(
                        {
                            "videoId": vid,
                            "title": _text(vr.get("title")),
                            "author": _text(vr.get("ownerText"))
                            or _text(vr.get("longBylineText")),
                            "album": "",
                            "duration": _dur_secs(_text(vr.get("lengthText"))),
                            "art": art,
                            "thumb": thumb,
                        }
                    )
            for value in node.values():
                walk(value)
        elif isinstance(node, list):
            for value in node:
                walk(value)

    walk(data)
    return found


SEARCH_CACHE: dict = {}  # normalized term -> (monotonic time, results)
SEARCH_CACHE_LOCK = threading.Lock()


def search_cache_get(term: str) -> list | None:
    with SEARCH_CACHE_LOCK:
        hit = SEARCH_CACHE.get(term.casefold())
        if hit and time.monotonic() - hit[0] < SEARCH_CACHE_TTL:
            return [item.copy() for item in hit[1]]
        return None


def search_cache_put(term: str, results: list) -> None:
    if not results:
        return
    with SEARCH_CACHE_LOCK:
        SEARCH_CACHE.pop(term.casefold(), None)
        while len(SEARCH_CACHE) >= SEARCH_CACHE_MAX:
            SEARCH_CACHE.pop(next(iter(SEARCH_CACHE)))
        SEARCH_CACHE[term.casefold()] = (time.monotonic(), [item.copy() for item in results])


def extract_video_id(url: str):
    url = (url or "").strip()
    if VIDEO_ID_RE.match(url):
        return url
    patterns = [
        r"(?:youtube\.com/watch\?(?:[^&\s]*&)*v=)([A-Za-z0-9_-]{11})",
        r"(?:youtu\.be/)([A-Za-z0-9_-]{11})",
        r"(?:youtube\.com/shorts/)([A-Za-z0-9_-]{11})",
        r"(?:youtube\.com/embed/)([A-Za-z0-9_-]{11})",
        r"(?:youtube\.com/live/)([A-Za-z0-9_-]{11})",
        r"(?:music\.youtube\.com/watch\?(?:[^&\s]*&)*v=)([A-Za-z0-9_-]{11})",
    ]
    for pat in patterns:
        m = re.search(pat, url)
        if m:
            return m.group(1)
    return None


def _watch_details(video_id: str, *, timeout: float = 12) -> dict:
    url = f"https://www.youtube.com/watch?v={video_id}&hl=en"
    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": UA,
            "Accept-Language": "en-US,en;q=0.9",
            "Accept-Encoding": "gzip",
            "Cookie": "CONSENT=YES+1",
        },
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        if resp.headers.get("Content-Encoding") == "gzip":
            with gzip.GzipFile(fileobj=resp) as stream:
                raw = stream.read(2 * 1024 * 1024)
        else:
            raw = resp.read(2 * 1024 * 1024)
    html = raw.decode("utf-8", "replace")
    head = html.partition("</head>")[0]
    if re.search(r"""<meta\s+property=["']og:restrictions:age["']\s+content=["']18\+?["']""", head):
        return {"ageRestricted": True}
    _, marker, payload = html.partition("var ytInitialPlayerResponse = ")
    if not marker:
        return {}
    data, _ = json.JSONDecoder().raw_decode(payload.lstrip())
    if not isinstance(data, dict):
        return {}
    details = data.get("videoDetails") or {}
    if details.get("videoId", video_id) != video_id:
        return {}
    playback = data.get("playabilityStatus") or {}
    status = playback.get("status")
    reason = _text(playback.get("reason")).casefold()
    if (
        status in ("AGE_CHECK_REQUIRED", "AGE_VERIFICATION_REQUIRED")
        or playback.get("desktopLegacyAgeGateReason")
        or any(phrase in reason for phrase in ("confirm your age", "verify your age", "age-restricted", "age restricted"))
    ):
        return {"ageRestricted": True}
    thumbs = (details.get("thumbnail") or {}).get("thumbnails") or []
    secs = int(details.get("lengthSeconds") or 0)
    return {
        "ageRestricted": False if status == "OK" else None,
        "title": details.get("title", ""),
        "author": details.get("author", ""),
        "duration": None if secs == 0 or secs > 108000 else secs,
        "thumb": thumbs[-1].get("url", "") if thumbs else "",
    }


def _cached_age_ratings(video_ids: list[str]) -> dict[str, bool | None]:
    now = time.monotonic()
    with AGE_LOCK:
        return {
            vid: entry[0]
            for vid in video_ids
            if (entry := AGE_CACHE.get(vid)) and entry[1] > now
        }


def _store_age_ratings(ratings: dict[str, bool | None]) -> None:
    now = time.monotonic()
    with AGE_LOCK:
        for vid, rating in ratings.items():
            previous = AGE_CACHE.get(vid)
            if previous and previous[1] > now and (rating is None or previous[0] is True):
                continue
            AGE_CACHE[vid] = (rating, now + (30 if rating is None else 1800))
            AGE_CACHE.move_to_end(vid)
        while len(AGE_CACHE) > 1024:
            AGE_CACHE.popitem(last=False)


def _api_age_ratings(video_ids: list[str]) -> dict[str, bool]:
    if not video_ids or not YOUTUBE_API_KEY or not AGE_API_WORK.acquire(blocking=False):
        return {}
    try:
        params = urllib.parse.urlencode({
            "part": "contentDetails",
            "id": ",".join(video_ids),
            "fields": "items(id,contentDetails(duration,contentRating(ytRating)))",
        })
        req = urllib.request.Request(f"https://youtube.googleapis.com/youtube/v3/videos?{params}")
        req.add_unredirected_header("X-Goog-Api-Key", YOUTUBE_API_KEY)
        with urllib.request.urlopen(req, timeout=1.5) as resp:
            data = json.loads(resp.read(64 * 1024))
        return {
            item["id"]: (item["contentDetails"].get("contentRating") or {}).get("ytRating") == "ytAgeRestricted"
            for item in data.get("items", [])
            if item.get("id") in video_ids and isinstance(item.get("contentDetails"), dict)
        }
    except (OSError, HTTPException, ValueError, AttributeError, TypeError):
        return {}
    finally:
        AGE_API_WORK.release()


def _probe_watch_age(video_id: str) -> None:
    try:
        details = _watch_details(video_id, timeout=2)
    except (OSError, HTTPException, EOFError, ValueError, AttributeError, TypeError):
        details = {}
    rating = details.pop("ageRestricted", None)
    _store_age_ratings({video_id: rating})
    if rating is False and details.get("title") and details.get("author") and not meta_cached(video_id):
        meta_store(video_id, {"videoId": video_id, **details})


def _forget_age_probe(video_id: str) -> None:
    with AGE_LOCK:
        AGE_PENDING.pop(video_id, None)


def _queue_age_probe(video_id: str, max_pending: int) -> Future | None:
    with AGE_LOCK:
        if video_id in AGE_PENDING:
            return AGE_PENDING[video_id]
        entry = AGE_CACHE.get(video_id)
        if (entry and entry[1] > time.monotonic()) or len(AGE_PENDING) >= max_pending:
            return None
        task = AGE_POOL.submit(_probe_watch_age, video_id)
        AGE_PENDING[video_id] = task
    task.add_done_callback(lambda _: _forget_age_probe(video_id))
    return task


def video_age_ratings(
    video_ids: list[str], *, watch_wait: float, reserved_slots: int = 0,
) -> dict[str, bool | None]:
    cached = _cached_age_ratings(video_ids)
    missing = [vid for vid in video_ids if vid not in cached]
    checked = _api_age_ratings(missing)
    _store_age_ratings(checked)
    # Public watch pages can confirm age gates when the API has no answer.
    max_pending = AGE_WORKERS - reserved_slots
    pending = [
        task for vid in missing
        if vid not in checked and (task := _queue_age_probe(vid, max_pending))
    ]
    if pending:
        wait(pending, timeout=watch_wait)
    return _cached_age_ratings(video_ids)


def link_item(video_id: str) -> dict:
    item = {
        "videoId": video_id,
        "title": "",
        "author": "",
        "duration": None,
        "thumb": f"https://i.ytimg.com/vi/{video_id}/hqdefault.jpg",
    }
    try:
        url = (
            "https://www.youtube.com/oembed?format=json&url="
            + urllib.parse.quote(f"https://www.youtube.com/watch?v={video_id}", safe="")
        )
        req = urllib.request.Request(url, headers={"User-Agent": UA})
        with urllib.request.urlopen(req, timeout=10) as resp:
            data = json.loads(resp.read().decode("utf-8", "replace"))
        item["title"] = data.get("title", "")
        item["author"] = data.get("author_name", "")
        if data.get("thumbnail_url"):
            item["thumb"] = data["thumbnail_url"]
    except Exception:  # noqa: BLE001
        pass

    if not item["title"] or not item["author"] or item["duration"] is None:
        try:
            details = _watch_details(video_id)
            rating = details.pop("ageRestricted", None)
            if rating is not None:
                _store_age_ratings({video_id: rating})
            for key, value in details.items():
                if value and not item.get(key):
                    item[key] = value
        except Exception:  # noqa: BLE001
            pass

    if not item["title"]:
        item["title"] = f"YouTube video {video_id}"
    item["thumb"] = youtube_thumbnail(item["thumb"], video_id)
    item["art"] = re.sub(
        r"/[^/]+$", "/hqdefault.jpg", item["thumb"].split("?")[0]
    )
    return item


# --------------------------------------------------------------------------- #
# Queue operations
# --------------------------------------------------------------------------- #


META_CACHE: dict = {}
META_LOCK = threading.Lock()
METADATA_JOBS = Queue(maxsize=MAX_QUEUE)


def meta_cached(vid: str):
    with META_LOCK:
        return META_CACHE.get(vid)


def meta_store(vid: str, info: dict) -> None:
    with META_LOCK:
        if len(META_CACHE) > 512:
            META_CACHE.clear()
        META_CACHE[vid] = info


def _clean_str(value, limit: int) -> str:
    s = "".join(ch for ch in str(value or "") if ch >= " " or ch == " ").strip()
    return s[:limit]


def _num_dur(value):
    try:
        n = int(float(value or 0))
    except (TypeError, ValueError, OverflowError):
        n = 0
    return n if 0 < n <= 86400 else None


def youtube_thumbnail(value, video_id: str) -> str:
    if isinstance(value, str) and len(value) <= 300:
        try:
            url = urllib.parse.urlsplit(value)
            host = url.hostname or ""
            if (
                url.scheme == "https"
                and url.username is None
                and url.port in (None, 443)
                and (host.endswith(".ytimg.com") or host == "img.youtube.com")
            ):
                return value
        except ValueError:
            pass
    return f"https://i.ytimg.com/vi/{video_id}/hqdefault.jpg"


def metadata_worker() -> None:
    while True:
        room, item = METADATA_JOBS.get()
        try:
            with room["cond"]:
                if room["now"] is not item and item not in room["queue"]:
                    continue
            vid = item["videoId"]
            info = meta_cached(vid) or link_item(vid)
            meta_store(vid, info)
            with room["cond"]:
                if room["now"] is not item and item not in room["queue"]:
                    continue
                item["title"] = info.get("title") or item["title"]
                item["author"] = info.get("author") or item["author"]
                item["thumb"] = info.get("thumb") or item["thumb"]
                item["art"] = info.get("art") or item["thumb"]
                if info.get("duration"):
                    item["duration"] = info["duration"]
                    if room["now"] is item:
                        room["dur"] = info["duration"]
                bump(room)
        except Exception:  # noqa: BLE001
            traceback.print_exc()
        finally:
            METADATA_JOBS.task_done()


def make_item(info: dict, guest: dict | None, mode: str = "solo", members=None) -> dict:
    """Build a singer request item (singer queue engine)."""
    thumb = youtube_thumbnail(info.get("thumb"), info["videoId"])
    safe_info = {
        **info,
        "thumb": thumb,
        "art": youtube_thumbnail(info.get("art") or thumb, info["videoId"]),
    }
    item = queue_engine.make_item(safe_info, guest, mode=mode, members=members)
    item["at"] = time.time()  # legacy field kept for old clients / saved rooms
    return item


def advance(room: dict, status: str | None = None) -> None:
    """Advance to the next singer request (completed or skipped)."""
    room["play_guard_until"] = time.time() + 8
    queue_engine.advance(room, status or queue_engine.STATUS_COMPLETED)
    if room["now"]:
        room["playing"] = True
        room["dur"] = room["now"].get("duration") or 0
    else:
        room["playing"] = False
        room["dur"] = 0
    room["pos"] = 0.0
    room["at"] = time.time()


def close_room(room: dict, reason: str) -> str:
    with room["cond"]:
        if room["closed"]:
            return room["closed"]
        if room.get("now"):
            queue_engine.finish_current(room, queue_engine.STATUS_CANCELLED)
        queue_engine.clear_queue(room)
        room["closed"] = reason
        room["closed_at"] = time.time()
        room["playing"] = False
        room["now"] = None
        room["queue"] = []
        room["votes"] = {}
        room["reactions"] = []
        room["draw"] = None
        room["guest_invite"] = ""
        room["guest_sessions"].clear()
        room["host_token_hash"] = ""
        room["host_session"] = ""
        room["host_expires_at"] = 0.0
        room["admins"].clear()
        room["seen"].clear()
        bump(room)
    return reason


def cleanup_worker():
    while True:
        time.sleep(20)
        now = time.time()
        cutoff = time.monotonic() - RATE_WINDOW
        with RATE_LOCK:
            for key, hits in list(RATE_HITS.items()):
                if hits[-1] <= cutoff:
                    del RATE_HITS[key]
        prune_quotas()
        prune_lyrics()
        with LOCK:
            rooms = list(ROOMS.items())
        for key, room in rooms:
            try:
                if room["closed"]:
                    if room["closed_at"] and now - room["closed_at"] > ROOM_TTL_AFTER_CLOSE:
                        with LOCK:
                            if ROOMS.get(key) is room:
                                ROOMS.pop(key)
                        save_rooms()
                else:
                    with room["cond"]:
                        expired = room["host_seen"] and now - room["host_seen"] > HOST_TIMEOUT
                        if expired:
                            close_room(room, "timeout")
                        else:
                            room["admins"] = {
                                k: ts for k, ts in room["admins"].items() if now - ts < COOKIE_MAX_AGE
                            }
                            room["guest_sessions"] = {
                                k: guest for k, guest in room["guest_sessions"].items() if now < guest["expires_at"]
                            }
                            room["seen"] = {
                                k: ts for k, ts in room["seen"].items() if now - ts < GUEST_STALE
                            }
                    if expired:
                        save_rooms()
            except Exception:  # noqa: BLE001
                traceback.print_exc()


# --------------------------------------------------------------------------- #
# HTTP server
# --------------------------------------------------------------------------- #

STATIC = {
    "/": "index.html",
    "/index.html": "index.html",
    "/style.css": "style.css",
    "/party.css": "party.css",
    "/landing.js": "landing.js",
    "/i18n.js": "i18n.js",
    "/guest.js": "guest.js",
    "/host.js": "host.js",
    "/karaoke.js": "karaoke.js",
    "/party.js": "party.js",
    "/admin.js": "admin.js",
    "/song-limit.js": "song-limit.js",
    "/favicon.svg": "favicon.svg",
}

CONTENT_TYPES = {
    ".html": "text/html; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".js": "application/javascript; charset=utf-8",
    ".svg": "image/svg+xml",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".png": "image/png",
}

FONT_STYLE_SOURCES = "https://fonts.googleapis.com"
FONT_FILE_SOURCES = "https://fonts.gstatic.com"
PAGE_CSP = "; ".join((
    "default-src 'self'",
    f"style-src 'self' {FONT_STYLE_SOURCES}",
    f"font-src 'self' {FONT_FILE_SOURCES}",
    "object-src 'none'",
    "base-uri 'none'",
    "form-action 'self'",
    "frame-ancestors 'none'",
))
THUMBNAIL_SOURCES = "https://*.ytimg.com https://img.youtube.com"
GUEST_CSP = f"{PAGE_CSP}; frame-src 'none'; img-src 'self' data: {THUMBNAIL_SOURCES}"
HOST_CSP = "; ".join((
    PAGE_CSP,
    "script-src 'self' https://www.youtube.com/iframe_api https://www.youtube.com/s/player/ https://s.ytimg.com/yts/jsbin/",
    f"img-src 'self' data: {THUMBNAIL_SOURCES}",
    "frame-src https://www.youtube.com",
    "connect-src 'self' https://www.youtube.com",
))


def reject_json_constant(value: str) -> None:
    raise ValueError(f"Invalid JSON number: {value}")


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "WaterMusic"
    timeout = 20

    def log_message(self, fmt, *args):
        pass

    # ---- plumbing -------------------------------------------------------- #

    def _send(self, status: int, body: bytes, ctype: str, *, csp: str = "") -> None:
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        if csp:
            self.send_header("Content-Security-Policy", csp)
        self.end_headers()
        self.wfile.write(body)

    def _json(self, status: int, obj, cookies=()) -> None:
        body = json.dumps(obj).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        if self.close_connection:
            self.send_header("Connection", "close")
        for c in cookies or ():
            self.send_header("Set-Cookie", c)
        self.end_headers()
        self.wfile.write(body)

    def _reject_post(self, status: int, error: str):
        # Do not interpret an unread or partially read body as another HTTP request.
        self.close_connection = True
        return self._json(status, {"error": error})

    def _visitor(self) -> str:
        return client_address_key(
            self.client_address[0], ",".join(self.headers.get_all("X-Forwarded-For", []))
        )

    def _same_origin_post(self) -> bool:
        if self.headers.get("Sec-Fetch-Site") not in (None, "same-origin", "none"):
            return False
        origins = self.headers.get_all("Origin", [])
        if not origins or origins == [PUBLIC_ORIGIN]:
            return True
        # Standalone loopback development, with no proxy needed.
        host = self.headers.get("Host")
        port = self.server.server_port
        return (
            _public_url.scheme == "http"
            and _public_url.hostname in ("127.0.0.1", "localhost")
            and host in (f"127.0.0.1:{port}", f"localhost:{port}")
            and origins == [f"http://{host}"]
        )

    @staticmethod
    def _cookie_name(room_key_name: str, prefix: str) -> str:
        return prefix + "_" + hashlib.sha256(room_key_name.encode("utf-8")).hexdigest()[:12]

    def _cookie_token(self, room_key_name: str, prefix: str) -> str:
        name = self._cookie_name(room_key_name, prefix)
        for part in (self.headers.get("Cookie") or "").split(";"):
            k, _, v = part.strip().partition("=")
            if k == name and TOKEN_RE.fullmatch(v):
                return v
        return ""

    def _cookie_key(self, room: dict, prefix: str) -> str:
        token = self._cookie_token(room["key"], prefix)
        return _hash_token(token) if token else ""

    def _is_host(self, room: dict, session: str | None = None) -> bool:
        return bool(
            host_session_valid(room)
            and (session is None or session == room["host_session"])
            and secrets.compare_digest(self._cookie_key(room, HOST_COOKIE), room["host_token_hash"])
        )

    @staticmethod
    def _admin_valid(room: dict, key: str) -> bool:
        issued = room["admins"].get(key)
        return issued is not None and time.time() - issued < COOKIE_MAX_AGE

    def _is_admin(self, room: dict) -> bool:
        return self._admin_valid(room, self._cookie_key(room, ADMIN_COOKIE))

    def _require_staff(self, room: dict, body: dict) -> None:
        role = body.get("role")
        if role == "host" and self._is_host(room, body.get("hostSession") or ""):
            return
        if role == "admin" and self._is_admin(room):
            return
        raise StaffRequired

    def _guest_key(self, room: dict) -> str:
        key = self._cookie_key(room, GUEST_COOKIE)
        if key:
            return key
        legacy = self._cookie_key(room, LEGACY_GUEST_COOKIE)
        guest = room["guest_sessions"].get(legacy)
        return legacy if guest and guest.get("legacy_cookie") else ""

    @staticmethod
    def _guest_session(room: dict, key: str) -> dict | None:
        guest = room["guest_sessions"].get(key)
        return guest if guest and time.time() < guest["expires_at"] else None

    def _guest(self, room: dict) -> dict | None:
        return self._guest_session(room, self._guest_key(room))

    def _room_participant(self, room: dict, body: dict) -> tuple[dict | None, bool]:
        if room["closed"]:
            raise RoomClosed(room["closed"])
        guest = self._guest(room)
        if body.get("role", "guest") != "guest":
            self._require_staff(room, body)
            return guest, True
        if not guest:
            raise GuestJoinRequired
        return guest, False

    @classmethod
    def _set_auth_cookie(cls, room_key_name: str, raw: str, prefix: str, max_age: int = COOKIE_MAX_AGE) -> str:
        name = cls._cookie_name(room_key_name, prefix)
        return (
            f"{name}={raw}; Path=/; Max-Age={max_age}; "
            "HttpOnly; Secure; SameSite=Strict"
        )

    # ---- GET ------------------------------------------------------------- #

    def do_GET(self):
        try:
            parsed = urllib.parse.urlparse(self.path)
            path = parsed.path
            query = dict(urllib.parse.parse_qsl(parsed.query))

            if path == "/wm/health":
                return self._json(200, {"ok": True, "rooms": len(ROOMS)})
            if path == "/wm/qr.svg":
                return self._qr(query.get("data", ""))
            if path == "/wm/search":
                room = get_or_die(query.get("room", ""))
                with room["cond"]:
                    guest, _ = self._room_participant(room, {})
                term = " ".join(query.get("q", "").split())[:200]
                if not term:
                    return self._json(200, {"results": []})
                results = search_cache_get(term)
                if results is None:
                    who = f"search|{room['key']}|{guest['id'] if guest else 'staff'}"
                    visitor = self._visitor()
                    if not take_quota(who, SEARCH_LIMIT, SEARCH_WINDOW) or (
                        visitor and not take_quota(f"search-ip|{visitor}", SEARCH_IP_LIMIT, SEARCH_WINDOW)
                    ):
                        return self._json(429, {"error": "ลองอีกครั้งในอีกสักครู่", "code": "search_rate_limited"})
                    if not SEARCH_WORK.acquire(timeout=SEARCH_WAIT):
                        return self._json(503, {"error": "ลองอีกครั้งในอีกสักครู่"})
                    try:
                        # Someone may have finished the same search while this one waited.
                        results = search_cache_get(term)
                        if results is None:
                            results = yt_search(term)
                            ratings = video_age_ratings(
                                [item["videoId"] for item in results], watch_wait=1.2, reserved_slots=2,
                            )
                            results = [item for item in results if ratings.get(item["videoId"]) is not True]
                            search_cache_put(term, results)
                    finally:
                        SEARCH_WORK.release()
                for item in results:
                    meta_store(item["videoId"], item)
                return self._json(200, {"results": results})

            if path == "/wm/participants":
                room = get_or_die(query.get("room", ""))
                with room["cond"]:
                    if room["closed"]:
                        raise RoomClosed(room["closed"])
                    self._require_staff(room, {"role": query.get("role", "guest"),
                                               "hostSession": query.get("hostSession", "")})
                    participants = party_engine.online_guests(room)
                    total = len(room.get("guest_sessions") or {})
                return self._json(200, {"participants": participants, "total": total})

            if path == "/wm/lyrics":
                room = get_or_die(query.get("room", ""))
                with room["cond"]:
                    if room["closed"]:
                        raise RoomClosed(room["closed"])
                    if not self._guest(room) and not self._is_host(room) and not self._is_admin(room):
                        raise GuestJoinRequired
                video_id = query.get("videoId", "")
                if not VIDEO_ID_RE.fullmatch(video_id):
                    return self._json(400, {"error": "videoId ไม่ถูกต้อง", "code": "lyrics_invalid"})
                record = lyrics_get(room, video_id)
                return self._json(200, {
                    "lyrics": lyric_engine.public_lyrics(record),
                    "lyricsRev": room.get("lyrics_rev", 0),
                })

            if path == "/wm/countdown":
                return self._json(200, countdown_engine.payload())

            if path == "/wm/avatars":
                return self._json(200, {"avatars": AVATARS})

            if path == "/wm/room":
                return self._room_state(get_or_die(query.get("room", "")), query.get("hostSession"))

            if path == "/wm/admin/check":
                room = get_room(query.get("room", ""))
                if room:
                    with room["cond"]:
                        if room["closed"]:
                            raise RoomClosed(room["closed"])
                        if self._is_admin(room):
                            return self._json(200, {"ok": True})
                return self._json(401, {"error": "โทเคนผู้ดูแลไม่ถูกต้อง"})

            if path == "/wm/host/check":
                room = get_or_die(query.get("room", ""))
                with room["cond"]:
                    if room["closed"]:
                        raise RoomClosed(room["closed"])
                    if not self._is_host(room, query.get("hostSession")):
                        return self._json(401, {"error": "ไม่ใช่จอใหญ่ของห้องนี้"})
                    room["host_seen"] = time.time()
                    state = {"ok": True, "cmdSeq": room["cmd_seq"], "hostSession": room["host_session"]}
                return self._json(200, state)

            if path == "/wm/events":
                room = get_or_die(query.get("room", ""))
                role = query.get("role", "guest")
                with room["cond"]:
                    if room["closed"]:
                        raise RoomClosed(room["closed"])
                    if role == "guest":
                        session_key = self._guest_key(room)
                        guest = self._guest_session(room, session_key)
                        if not guest:
                            raise GuestJoinRequired
                        touch_guest(room, guest["id"])
                        bump(room)
                    elif role == "host":
                        if not self._is_host(room, query.get("hostSession", "")):
                            return self._json(401, {"error": "ไม่ใช่จอใหญ่ของห้องนี้"})
                        session_key = room["host_token_hash"]
                        room["host_seen"] = time.time()
                    elif role == "admin":
                        session_key = self._cookie_key(room, ADMIN_COOKIE)
                        if not self._admin_valid(room, session_key):
                            return self._json(401, {"error": "โทเคนผู้ดูแลไม่ถูกต้อง"})
                    else:
                        return self._json(400, {"error": "ไม่รู้จักคำสั่งนี้"})
                return self._sse(room, role, session_key)

            if path.startswith("/r/"):
                return self._static("guest.html")
            if path.startswith("/host/"):
                return self._static("host.html")
            if path.startswith("/admin/"):
                return self._static("admin.html")
            if path.startswith("/guide/"):
                name = path[len("/guide/") :]
                if re.fullmatch(r"[A-Za-z0-9._-]+", name or ""):
                    return self._static("guide/" + name)
                return self._send(404, b"not found", "text/plain")
            if path in STATIC:
                return self._static(STATIC[path])

            return self._json(404, {"error": "not found"})
        except RoomClosed as exc:
            return self._room_closed(str(exc))
        except GuestJoinRequired:
            return self._join_required()
        except RoomNotFound:
            return self._room_missing()
        except (BrokenPipeError, ConnectionResetError):
            self.close_connection = True
        except Exception:  # noqa: BLE001
            traceback.print_exc()
            return self._json(500, {"error": "เกิดข้อผิดพลาด"})

    def do_POST(self):
        try:
            path = urllib.parse.urlparse(self.path).path
            if not self._same_origin_post():
                return self._reject_post(403, "ไม่อนุญาตคำขอจากเว็บไซต์อื่น")
            if len(self.headers.get_all("Content-Type", [])) != 1 or self.headers.get_content_type() != "application/json":
                return self._reject_post(415, "กรุณาส่งข้อมูลแบบ JSON")
            lengths = self.headers.get_all("Content-Length", [])
            if (
                self.headers.get_all("Transfer-Encoding")
                or len(lengths) != 1
                or not re.fullmatch(r"[0-9]{1,9}", lengths[0])
            ):
                return self._reject_post(400, "ข้อมูลคำขอไม่ถูกต้อง")
            length = int(lengths[0])
            if length > MAX_JSON_BYTES:
                return self._reject_post(413, "ข้อมูลคำขอใหญ่เกินไป")
            try:
                payload = self.rfile.read(length)
                if len(payload) != length:
                    raise ValueError("incomplete body")
                body = json.loads(payload.decode("utf-8"), parse_constant=reject_json_constant) if payload else {}
                if not isinstance(body, dict):
                    raise ValueError("expected a JSON object")
            except (ValueError, RecursionError, TimeoutError):
                return self._reject_post(400, "ข้อมูลคำขอไม่ถูกต้อง")
            if path == "/wm/guest/join":
                return self._join_guest(get_or_die(body.get("room", "")), body)
            if path == "/wm/guest/nickname":
                return self._rename_guest(get_or_die(body.get("room", "")), body)
            if path == "/wm/guest/leave":
                return self._leave_guest(room_key(body.get("room", "")))

            if path == "/wm/add":
                room = get_or_die(body.get("room", ""))
                with room["cond"]:
                    _, staff = self._room_participant(room, body)
                if not room.get("accepting", True) and not staff:
                    return self._json(403, {"error": "ห้องปิดรับเพลงชั่วคราว"})
                if body.get("url"):
                    vid = extract_video_id(body["url"]) if isinstance(body["url"], str) else None
                    if not vid:
                        return self._json(400, {"error": "ไม่รู้จักลิงก์ YouTube นี้"})
                elif isinstance(body.get("videoId"), str) and VIDEO_ID_RE.fullmatch(body["videoId"]):
                    vid = body["videoId"]
                else:
                    return self._json(400, {"error": "ไม่มีเพลงให้เพิ่ม"})
                if video_age_ratings([vid], watch_wait=2).get(vid) is True:
                    return self._json(422, {
                        "error": "ไม่สามารถเพิ่มวิดีโอนี้ได้ เนื่องจากถูกจำกัดอายุ",
                        "code": "age_restricted",
                    })
                # Search and metadata workers populate this cache with YouTube data.
                cached = meta_cached(vid)
                info = cached or {
                    "videoId": vid,
                    "title": _clean_str(body.get("title"), 200) or f"YouTube video {vid}",
                    "author": _clean_str(body.get("author"), 100),
                    "duration": _num_dur(body.get("duration")),
                    "thumb": body.get("thumb"),
                }
                with room["cond"]:
                    # A guest may have left while the request was processing.
                    guest, staff = self._room_participant(room, body)
                    if not room.get("accepting", True) and not staff:
                        return self._json(403, {"error": "ห้องปิดรับเพลงชั่วคราว"})
                    viewer = guest["id"] if guest else ""
                    touch_guest(room, viewer)
                    mode = queue_engine.normalize_mode(body.get("mode"))
                    members = body.get("members") if isinstance(body.get("members"), list) else None
                    try:
                        # Queue rules live in backend.queue (shared with unit tests).
                        item = queue_engine.add_request(
                            room, info, guest, mode=mode, members=members, staff=staff
                        )
                    except queue_engine.QueueError as exc:
                        status = {
                            "duplicate": 409, "duplicate_song": 409, "limit_reached": 409,
                            "queue_full": 413, "forbidden": 403, "not_found": 404,
                            "playing": 409, "invalid_members": 400,
                        }.get(exc.code, 400)
                        return self._json(status, {"error": str(exc), "code": exc.code})
                    # Server-normalised thumbnails (metadata worker relies on them).
                    item["thumb"] = youtube_thumbnail(info.get("thumb"), vid)
                    item["art"] = youtube_thumbnail(info.get("art") or item["thumb"], vid)
                    item["at"] = time.time()
                    if room["now"] is item:
                        room["playing"] = True
                        room["pos"] = 0.0
                        room["at"] = time.time()
                        room["dur"] = item.get("duration") or 0
                    pos = queue_engine.position_of(room, item["id"]) or 0
                    state_item = decorated(item, viewer)
                    bump(room)
                if not cached:
                    try:
                        METADATA_JOBS.put_nowait((room, item))
                    except Full:
                        pass
                return self._json(200, {"item": state_item, "pos": pos})

            if path == "/wm/remove":
                room = get_or_die(body.get("room", ""))
                with room["cond"]:
                    guest, staff = self._room_participant(room, body)
                    item_id = body.get("id", "")
                    try:
                        queue_engine.cancel_request(room, item_id, guest, staff=staff)
                    except queue_engine.QueueError as exc:
                        status = {"not_found": 404, "forbidden": 403, "playing": 409}.get(exc.code, 400)
                        return self._json(status, {"error": str(exc), "code": exc.code})
                    bump(room)
                    state = public_state(room, guest)
                return self._json(200, state)

            if path == "/wm/skip":
                room = get_or_die(body.get("room", ""))
                with room["cond"]:
                    guest, staff = self._room_participant(room, body)
                    now = room["now"]
                    if not now:
                        return self._json(400, {"error": "ยังไม่มีเพลงกำลังเล่นอยู่"})
                    if body.get("id") and body.get("id") != now["id"]:
                        return self._json(409, {"error": "เพลงนั้นไม่ได้กำลังเล่น"})
                    if not staff and guest["id"] != now.get("by"):
                        return self._json(
                            403, {"error": "ข้ามได้เฉพาะเจ้าของเพลง จอใหญ่ หรือผู้ดูแลเท่านั้น"}
                        )
                    room["play_guard_until"] = time.time() + 8
                    queue_engine.skip(room)
                    if room["now"]:
                        room["playing"] = True
                        room["dur"] = room["now"].get("duration") or 0
                    else:
                        room["playing"] = False
                        room["dur"] = 0
                    room["pos"] = 0.0
                    room["at"] = time.time()
                    bump(room)
                    state = public_state(room, guest)
                return self._json(200, state)

            if path in ("/wm/host/claim", "/wm/admin/login"):
                if not PASSWORD_WORK.acquire(blocking=False):
                    return self._json(503, {"error": "ลองอีกครั้งในอีกสักครู่"})
                try:
                    return self._claim_host(body) if path == "/wm/host/claim" else self._login_admin(body)
                finally:
                    PASSWORD_WORK.release()

            if path == "/wm/host/invite":
                return self._host_invite(get_or_die(body.get("room", "")), body.get("hostSession") or "")

            if path == "/wm/host/move":
                room = get_or_die(body.get("room", ""))
                with room["cond"]:
                    if room["closed"]:
                        raise RoomClosed(room["closed"])
                    self._require_staff(room, body)
                    item_id = body.get("id", "")
                    try:
                        if body.get("to") == "top":
                            queue_engine.move_to_front(room, item_id)
                        else:
                            direction = "up" if body.get("to") == "up" else "down"
                            queue_engine.reorder(room, item_id, direction)
                    except queue_engine.QueueError as exc:
                        return self._json(404, {"error": str(exc), "code": exc.code})
                    bump(room)
                return self._json(200, "ok")

            if path == "/wm/host/clear":
                room = get_or_die(body.get("room", ""))
                with room["cond"]:
                    if room["closed"]:
                        raise RoomClosed(room["closed"])
                    self._require_staff(room, body)
                    queue_engine.clear_queue(room)
                    bump(room)
                return self._json(200, "ok")

            if path == "/wm/host/pos":
                room = get_room(body.get("room", ""))
                if not room:
                    return self._json(401, {"error": "ไม่ใช่จอใหญ่ของห้องนี้"})
                with room["cond"]:
                    if room["closed"]:
                        raise RoomClosed(room["closed"])
                    if not self._is_host(room, body.get("hostSession") or ""):
                        return self._json(401, {"error": "ไม่ใช่จอใหญ่ของห้องนี้"})
                    room["host_seen"] = time.time()
                    self._update_playback(room, body)
                return self._json(200, "ok")

            if path == "/wm/host/accepting":
                room = get_or_die(body.get("room", ""))
                with room["cond"]:
                    if room["closed"]:
                        raise RoomClosed(room["closed"])
                    self._require_staff(room, body)
                    room["accepting"] = bool(body.get("on", True))
                    bump(room)
                return self._json(200, "ok")

            if path == "/wm/host/song-limit":
                room = get_or_die(body.get("room", ""))
                with room["cond"]:
                    if room["closed"]:
                        raise RoomClosed(room["closed"])
                    self._require_staff(room, body)
                    limit = body.get("limit")
                    if type(limit) is not int or not 0 <= limit < 2**53:
                        raise ValueError("ใส่จำนวนเต็มตั้งแต่ 0 ขึ้นไป")
                    if limit != room["song_limit"]:
                        room["song_limit"] = limit
                        bump(room)
                    state = {"songLimit": limit, "seq": room["seq"]}
                save_rooms()
                return self._json(200, state)

            if path == "/wm/host/cmd":
                room = get_or_die(body.get("room", ""))
                with room["cond"]:
                    if room["closed"]:
                        raise RoomClosed(room["closed"])
                    self._require_staff(room, body)
                    action = body.get("action", "")
                    if action not in ("toggle", "restart", "volup", "voldown", "fullscreen"):
                        return self._json(400, {"error": "ไม่รู้จักคำสั่งนี้"})
                    room["cmd"] = action
                    room["cmd_seq"] += 1
                    bump(room)
                return self._json(200, "ok")

            # ---- singer queue extras (staff) ---------------------------- #
            if path == "/wm/host/change-singer":
                room = get_or_die(body.get("room", ""))
                with room["cond"]:
                    if room["closed"]:
                        raise RoomClosed(room["closed"])
                    self._require_staff(room, body)
                    try:
                        changed = queue_engine.change_singer(
                            room,
                            body.get("id", ""),
                            {"nickname": body.get("nickname"), "avatar": body.get("avatar")},
                            mode=body.get("mode") if "mode" in body else None,
                            members=body.get("members") if "members" in body else None,
                        )
                    except queue_engine.QueueError as exc:
                        status = {"not_found": 404}.get(exc.code, 400)
                        return self._json(status, {"error": str(exc), "code": exc.code})
                    bump(room)
                return self._json(200, {"ok": changed})

            # ---- party interactions ------------------------------------- #
            if path == "/wm/party/reaction":
                room = get_or_die(body.get("room", ""))
                with room["cond"]:
                    guest, _ = self._room_participant(room, body)
                    try:
                        event = party_engine.add_reaction(room, guest, str(body.get("kind", "")))
                    except party_engine.PartyError as exc:
                        status = {"reactions_disabled": 403}.get(exc.code, 400)
                        if exc.code == "reaction_rate_limited":
                            status = 429
                        return self._json(status, {"error": str(exc), "code": exc.code})
                    bump(room)
                return self._json(200, {"event": event})

            if path == "/wm/party/vote":
                room = get_or_die(body.get("room", ""))
                with room["cond"]:
                    guest, _ = self._room_participant(room, body)
                    try:
                        result = party_engine.toggle_vote(room, guest["id"] if guest else "", str(body.get("id", "")))
                    except party_engine.PartyError as exc:
                        status = {"voting_disabled": 403, "not_found": 404, "not_votable": 409}.get(exc.code, 400)
                        return self._json(status, {"error": str(exc), "code": exc.code})
                    bump(room)
                return self._json(200, result)

            if path == "/wm/party/setting":
                room = get_or_die(body.get("room", ""))
                with room["cond"]:
                    if room["closed"]:
                        raise RoomClosed(room["closed"])
                    self._require_staff(room, body)
                    try:
                        settings_now = party_engine.set_setting(room, str(body.get("key", "")), body.get("value"))
                    except party_engine.PartyError as exc:
                        return self._json(400, {"error": str(exc), "code": exc.code})
                    bump(room)
                save_rooms()
                return self._json(200, {"settings": settings_now, "seq": room["seq"]})

            if path in ("/wm/party/random-song", "/wm/party/random-singer", "/wm/party/lucky-draw"):
                room = get_or_die(body.get("room", ""))
                with room["cond"]:
                    if room["closed"]:
                        raise RoomClosed(room["closed"])
                    self._require_staff(room, body)
                    try:
                        if path == "/wm/party/random-song":
                            chosen = party_engine.random_song(room)
                            queue_engine.refresh_statuses(room)
                            draw = {
                                "kind": "random_song",
                                "id": secrets.token_urlsafe(6),
                                "at": time.time(),
                                "item": {"id": chosen["id"], "title": chosen.get("title", ""),
                                         "nickname": chosen.get("nickname", ""),
                                         "avatar": chosen.get("avatar", DEFAULT_AVATAR),
                                         "videoId": chosen.get("videoId", "")},
                            }
                        elif path == "/wm/party/random-singer":
                            singer = party_engine.random_singer(room)
                            draw = {"kind": "random_singer", "id": secrets.token_urlsafe(6),
                                    "at": time.time(), "singer": singer}
                        else:
                            winner = party_engine.lucky_draw(room)
                            draw = {"kind": "lucky_draw", "id": secrets.token_urlsafe(6),
                                    "at": time.time(), "winner": winner}
                    except party_engine.PartyError as exc:
                        status = {"no_participants": 409, "queue_empty": 409}.get(exc.code, 400)
                        return self._json(status, {"error": str(exc), "code": exc.code})
                    room["draw"] = draw
                    bump(room)
                save_rooms()
                return self._json(200, {"draw": draw})

            if path == "/wm/party/clear-reactions":
                room = get_or_die(body.get("room", ""))
                with room["cond"]:
                    if room["closed"]:
                        raise RoomClosed(room["closed"])
                    self._require_staff(room, body)
                    party_engine.clear_reactions(room)
                    room["draw"] = None
                    bump(room)
                return self._json(200, "ok")

            # ---- karaoke lyrics (staff edits, everyone reads) ----------- #
            if path == "/wm/lyrics/set":
                room = get_or_die(body.get("room", ""))
                video_id = body.get("videoId")
                if not isinstance(video_id, str) or not VIDEO_ID_RE.fullmatch(video_id):
                    return self._json(400, {"error": "videoId ไม่ถูกต้อง", "code": "lyrics_invalid"})
                with room["cond"]:
                    if room["closed"]:
                        raise RoomClosed(room["closed"])
                    self._require_staff(room, body)
                lrc = body.get("lrc") if isinstance(body.get("lrc"), str) else None
                lines = body.get("lines") if isinstance(body.get("lines"), list) else None
                source = "lrc" if lrc and not lines else "manual"
                if lrc and lines:
                    lrc = None  # explicit manual lines win when both are sent
                try:
                    record = lyric_engine.build_record(
                        video_id, lrc=lrc, lines=lines, source=source,
                        title=_clean_str(body.get("title"), 200),
                        artist=_clean_str(body.get("artist"), 200),
                    )
                    if "offsetMs" in body:
                        record["offsetMs"] = lyric_engine.normalize_offset(body.get("offsetMs"))
                except lyric_engine.LyricsError as exc:
                    return self._json(400, {"error": str(exc), "code": exc.code})
                record["updatedBy"] = "staff"
                try:
                    lyrics_put(room, record)
                except LyricsFull:
                    return self._json(409, {"error": "ห้องนี้เก็บเนื้อเพลงเต็มแล้ว ลบเพลงเก่าออกก่อน", "code": "lyrics_full"})
                with room["cond"]:
                    room["lyrics_rev"] = int(room.get("lyrics_rev", 0)) + 1
                    bump(room)
                return self._json(200, {"lyrics": lyric_engine.public_lyrics(record), "lyricsRev": room["lyrics_rev"]})

            if path == "/wm/lyrics/offset":
                room = get_or_die(body.get("room", ""))
                with room["cond"]:
                    if room["closed"]:
                        raise RoomClosed(room["closed"])
                    self._require_staff(room, body)
                video_id = body.get("videoId")
                if not isinstance(video_id, str) or not VIDEO_ID_RE.fullmatch(video_id):
                    return self._json(400, {"error": "videoId ไม่ถูกต้อง", "code": "lyrics_invalid"})
                record = lyrics_get(room, video_id)
                if not record:
                    return self._json(404, {"error": "ยังไม่มีเนื้อเพลงของเพลงนี้", "code": "lyrics_missing"})
                try:
                    offset = lyric_engine.normalize_offset(body.get("offsetMs"))
                except lyric_engine.LyricsError as exc:
                    return self._json(400, {"error": str(exc), "code": exc.code})
                record["offsetMs"] = offset
                record["updatedAt"] = time.time()
                lyrics_put(room, record)
                with room["cond"]:
                    room["lyrics_rev"] = int(room.get("lyrics_rev", 0)) + 1
                    bump(room)
                return self._json(200, {"lyrics": lyric_engine.public_lyrics(record), "lyricsRev": room["lyrics_rev"]})

            if path == "/wm/lyrics/delete":
                room = get_or_die(body.get("room", ""))
                with room["cond"]:
                    if room["closed"]:
                        raise RoomClosed(room["closed"])
                    self._require_staff(room, body)
                video_id = body.get("videoId")
                if not isinstance(video_id, str) or not VIDEO_ID_RE.fullmatch(video_id):
                    return self._json(400, {"error": "videoId ไม่ถูกต้อง", "code": "lyrics_invalid"})
                lyrics_delete(room, video_id)
                with room["cond"]:
                    room["lyrics_rev"] = int(room.get("lyrics_rev", 0)) + 1
                    bump(room)
                return self._json(200, {"ok": True, "lyricsRev": room["lyrics_rev"]})

            # ---- admin: participants ------------------------------------ #
            if path == "/wm/admin/kick":
                room = get_or_die(body.get("room", ""))
                with room["cond"]:
                    if room["closed"]:
                        raise RoomClosed(room["closed"])
                    self._require_staff(room, body)
                    guest_id = body.get("id")
                    if not isinstance(guest_id, str) or not guest_id:
                        return self._json(400, {"error": "ต้องระบุผู้เข้าร่วม"})
                    removed = 0
                    for key, guest in list(room["guest_sessions"].items()):
                        if guest.get("id") == guest_id:
                            room["guest_sessions"].pop(key, None)
                            removed += 1
                    room["seen"].pop(guest_id, None)
                    # Cancel their waiting requests so the queue stays fair.
                    for item in list(room["queue"]):
                        if item.get("by") == guest_id:
                            queue_engine.cancel_request(room, item["id"], None, staff=True)
                    bump(room)
                save_rooms()
                return self._json(200, {"ok": True, "removed": removed})

            # ---- admin: export event summary ---------------------------- #
            if path == "/wm/admin/export":
                room = get_or_die(body.get("room", ""))
                with room["cond"]:
                    if room["closed"]:
                        raise RoomClosed(room["closed"])
                    self._require_staff(room, body)
                    summary = self._export_summary(room)
                return self._json(200, summary)

            if path == "/wm/admin/logout":
                return self._logout_admin(room_key(body.get("room", "")))

            if path == "/wm/admin/close":
                room = get_or_die(body.get("room", ""))
                with room["cond"]:
                    if room["closed"]:
                        raise RoomClosed(room["closed"])
                    self._require_staff(room, body)
                    close_room(room, "admin")
                save_rooms()
                return self._json(200, "ok")

            return self._json(404, {"error": "not found"})
        except RoomClosed as exc:
            return self._room_closed(str(exc))
        except GuestJoinRequired:
            return self._join_required()
        except StaffRequired:
            return self._json(403, {"error": "เฉพาะจอใหญ่หรือผู้ดูแลเท่านั้น", "code": "staff_required"})
        except RoomNotFound:
            return self._room_missing()
        except ValueError as exc:
            return self._json(400, {"error": str(exc)})
        except (BrokenPipeError, ConnectionResetError):
            self.close_connection = True
        except Exception:  # noqa: BLE001
            traceback.print_exc()
            return self._json(500, {"error": "เกิดข้อผิดพลาด"})

    # ---- helpers --------------------------------------------------------- #

    def _export_summary(self, room: dict) -> dict:
        """Event summary for the admin export (JSON)."""
        history = list(room.get("history") or [])
        queue_stats = queue_engine.stats(room)
        leaderboard = party_engine.leaderboard(room)
        return {
            "room": room["key"],
            "exportedAt": time.time(),
            "createdAt": room.get("created_at"),
            "closed": room.get("closed"),
            "counts": {
                "guestsOnline": guests_online(room),
                "waiting": len(room.get("queue") or []),
                "songsSung": queue_stats["songsSung"],
                "songsSkipped": queue_stats["songsSkipped"],
                "reactions": sum(int(v) for v in (room.get("reactionTotals") or {}).values()
                                 if isinstance(v, int)),
                "luckyWinners": len(room.get("luckyWinners") or []),
            },
            "settings": party_engine.settings(room),
            "songLimit": room.get("song_limit", 0),
            "accepting": room.get("accepting", True),
            "history": history,
            "leaderboard": leaderboard,
            "luckyWinners": room.get("luckyWinners") or [],
            "now": queue_engine.public_item(room.get("now")),
            "queue": [queue_engine.public_item(i) for i in (room.get("queue") or [])],
        }

    def _room_closed(self, reason: str):
        return self._json(410, {"error": "ห้องนี้ถูกปิดแล้ว", "reason": reason})

    def _join_required(self):
        return self._json(401, {"error": "กรุณาเข้าห้องก่อน", "code": "join_required"})

    def _room_missing(self):
        return self._json(404, {"error": "ไม่พบห้องชื่อนี้", "code": "room_missing"})

    def _room_state(self, room: dict, host_session: str | None):
        cookies = ()
        with room["cond"]:
            if room["closed"]:
                raise RoomClosed(room["closed"])
            if host_session is not None and not self._is_host(room, host_session):
                return self._json(401, {"error": "ไม่ใช่จอใหญ่ของห้องนี้"})
            guest = self._guest(room)
            admin = self._is_admin(room)
            if not guest and not (admin or self._is_host(room)):
                raise GuestJoinRequired
            if guest:
                touch_guest(room, guest["id"])
                if guest.get("legacy_cookie"):
                    key = room["key"]
                    if self._cookie_token(key, GUEST_COOKIE):
                        # Confirm delivery before disabling the old cookie, so a retry keeps ownership.
                        guest.pop("legacy_cookie")
                        schedule_save()
                    else:
                        raw = self._cookie_token(key, LEGACY_GUEST_COOKIE)
                        lifetime = max(1, math.ceil(guest["expires_at"] - time.time()))
                        cookies = (
                            self._set_auth_cookie(key, raw, GUEST_COOKIE, max_age=lifetime),
                            self._set_auth_cookie(key, "", LEGACY_GUEST_COOKIE, max_age=0),
                        )
            state = public_state(room, guest)
            state["admin"] = admin
        return self._json(200, state, cookies=cookies)

    def _claim_host(self, body: dict):
        key = room_key(body.get("room", ""))
        password = body.get("password")
        if not valid_name(key):
            raise ValueError(
                "ชื่อห้องใช้ได้ 1-40 ตัวอักษร ห้ามมีอักขระพัง URL เช่น / ? # % & = + : ; \" < > | และห้ามเป็นจุดล้วน"
            )
        if not isinstance(password, str) or not password:
            raise ValueError("ต้องตั้งรหัสผ่าน")
        rate_tag = f"pw|{key}"
        raw = secrets.token_urlsafe(32)
        session = secrets.token_urlsafe(12)

        def assign(room: dict) -> dict:
            room["admins"].clear()
            room["host_token_hash"] = _hash_token(raw)
            room["host_session"] = session
            room["host_seen"] = time.time()
            room["host_expires_at"] = room["host_seen"] + COOKIE_MAX_AGE
            bump(room)
            return {"room": key, "cmdSeq": room["cmd_seq"], "hostSession": session}

        quota_taken = False
        while True:
            room = get_room(key)
            created = room is None or bool(room["closed"])
            if created:
                with LOCK:
                    full = sum(not r["closed"] for r in ROOMS.values()) >= MAX_ROOMS
                if full:
                    return self._json(503, {"error": "ตอนนี้มีห้องเปิดเต็มแล้ว ลองใหม่ภายหลัง", "code": "rooms_full"})
                if not quota_taken:
                    visitor = self._visitor()
                    if visitor and not take_quota(f"room|{visitor}", ROOM_CREATE_LIMIT, ROOM_CREATE_WINDOW):
                        return self._json(429, {"error": "เปิดห้องถี่เกินไป รอสักครู่แล้วลองใหม่", "code": "room_rate_limited"})
                    quota_taken = True
                candidate = new_room(key, _hash_password(password))
                candidate["lyrics_id"] = lyrics_id(key, password)
                with LOCK:
                    if ROOMS.get(key) is not room:
                        continue
                    reply = assign(candidate)
                    ROOMS[key] = candidate
                break
            with room["cond"]:
                if room["closed"]:
                    continue
                if rate_limited(rate_tag):
                    return self._json(429, {"error": "ลองอีกครั้งในอีกสักครู่"})
                if not _verify_password(password, room["password"]):
                    rate_fail(rate_tag)
                    return self._json(403, {"error": "รหัสห้องไม่ถูกต้อง"})
                if host_active(room) and body.get("force") is not True:
                    return self._json(409, {"error": "ห้องนี้มีจอใหญ่อยู่แล้ว"})
                reply = assign(room)
                break
        save_rooms()
        reply["created"] = created
        reply["joinUrl"] = f"{PUBLIC_URL}{BASE_PATH}/r/{urllib.parse.quote(key, safe='')}"
        return self._json(200, reply, cookies=[self._set_auth_cookie(key, raw, HOST_COOKIE)])

    def _login_admin(self, body: dict):
        room = get_or_die(body.get("room", ""))
        key = room["key"]
        rate_tag = f"pw|{key}"
        password = body.get("password")
        with room["cond"]:
            if room["closed"]:
                raise RoomClosed(room["closed"])
            if rate_limited(rate_tag):
                return self._json(429, {"error": "ลองอีกครั้งในอีกสักครู่"})
            if not isinstance(password, str) or not _verify_password(password, room["password"]):
                rate_fail(rate_tag)
                return self._json(403, {"error": "รหัสห้องไม่ถูกต้อง"})
            raw = secrets.token_urlsafe(32)
            room["admins"].pop(self._cookie_key(room, ADMIN_COOKIE), None)
            room["admins"][_hash_token(raw)] = time.time()
            bump(room)
        save_rooms()
        return self._json(200, {"ok": True}, cookies=[self._set_auth_cookie(key, raw, ADMIN_COOKIE)])

    def _logout_admin(self, key: str):
        if not valid_name(key):
            raise RoomNotFound
        room = get_room(key)
        revoked = False
        if room:
            with room["cond"]:
                revoked = room["admins"].pop(self._cookie_key(room, ADMIN_COOKIE), None) is not None
                if revoked:
                    bump(room)
        if revoked:
            save_rooms()
        return self._json(200, "ok", cookies=[self._set_auth_cookie(key, "", ADMIN_COOKIE, max_age=0)])

    def _join_guest(self, room: dict, body: dict):
        with room["cond"]:
            if room["closed"]:
                raise RoomClosed(room["closed"])
            guest = self._guest(room)
            if guest:
                return self._json(200, {"nickname": guest["nickname"], "avatar": guest.get("avatar") or DEFAULT_AVATAR})

            nickname = guest_nickname(body)
            avatar = guest_avatar(body.get("avatar"))
            stored_invite = room["guest_invite"]
            pin = invite_pin(stored_invite)
            invite = body.get("invite", "")
            if invite:
                if (
                    not pin
                    or not isinstance(invite, str)
                    or not invite.isascii()
                    or not secrets.compare_digest(invite, stored_invite)
                ):
                    return self._json(403, {"error": "คำเชิญไม่ถูกต้องหรือหมดอายุแล้ว", "code": "invalid_invite"})
            else:
                rate_tag = f"join|{_hash_token(stored_invite or room['key'])}"
                if rate_limited(rate_tag):
                    return self._json(429, {"error": "ลองอีกครั้งในอีกสักครู่"})
                entered_pin = body.get("pin", "")
                if (
                    not pin
                    or not isinstance(entered_pin, str)
                    or not re.fullmatch(r"[0-9]{6}", entered_pin)
                    or not secrets.compare_digest(entered_pin, pin)
                ):
                    rate_fail(rate_tag)
                    return self._json(403, {"error": "รหัสเข้าห้องไม่ถูกต้อง"})

            token = secrets.token_urlsafe(32)
            guest = {
                "id": secrets.token_urlsafe(12),
                "nickname": nickname,
                "avatar": avatar,
                "expires_at": time.time() + COOKIE_MAX_AGE,
            }
            room["guest_sessions"][_hash_token(token)] = guest
            touch_guest(room, guest["id"])
            bump(room)
        save_rooms()
        return self._json(200, {"nickname": nickname, "avatar": avatar},
                          cookies=[self._set_auth_cookie(room["key"], token, GUEST_COOKIE)])

    def _rename_guest(self, room: dict, body: dict):
        with room["cond"]:
            if room["closed"]:
                raise RoomClosed(room["closed"])
            guest = self._guest(room)
            if not guest:
                raise GuestJoinRequired
            nickname = guest_nickname(body)
            avatar = guest_avatar(body.get("avatar")) if "avatar" in body else guest.get("avatar") or DEFAULT_AVATAR
            guest["nickname"] = nickname
            guest["avatar"] = avatar
            for item in room["queue"]:
                if item.get("by") == guest["id"]:
                    item["nickname"] = nickname
                    item["avatar"] = avatar
                    item["singers"] = queue_engine.singers_of(item)
            if room["now"] and room["now"].get("by") == guest["id"]:
                room["now"]["nickname"] = nickname
                room["now"]["avatar"] = avatar
                room["now"]["singers"] = queue_engine.singers_of(room["now"])
            bump(room)
        save_rooms()
        return self._json(200, {"nickname": nickname, "avatar": avatar})

    def _leave_guest(self, key: str):
        if not valid_name(key):
            raise RoomNotFound
        room = get_room(key)
        guest = None
        admin_revoked = False
        if room:
            with room["cond"]:
                guest = room["guest_sessions"].pop(self._guest_key(room), None)
                admin_revoked = room["admins"].pop(self._cookie_key(room, ADMIN_COOKIE), None) is not None
                if guest:
                    room["seen"].pop(guest["id"], None)
                if guest or admin_revoked:
                    bump(room)
        if guest or admin_revoked:
            save_rooms()
        cookies = [
            self._set_auth_cookie(key, "", prefix, max_age=0)
            for prefix in (GUEST_COOKIE, LEGACY_GUEST_COOKIE, ADMIN_COOKIE)
        ]
        return self._json(200, "ok", cookies=cookies)

    def _host_invite(self, room: dict, session: str):
        with room["cond"]:
            if room["closed"]:
                raise RoomClosed(room["closed"])
            if not self._is_host(room, session):
                return self._json(401, {"error": "ไม่ใช่จอใหญ่ของห้องนี้"})
            invite = room["guest_invite"]
            pin = invite_pin(invite)
            created = not pin
            if created:
                pin = f"{secrets.randbelow(1_000_000):06d}"
                invite = invite_cipher().encrypt(pin.encode("ascii")).decode("ascii")
                room["guest_invite"] = invite
        if created:
            save_rooms()
        base = self.headers.get("Origin") or PUBLIC_ORIGIN
        url = f"{base}{BASE_PATH}/r/{urllib.parse.quote(room['key'], safe='')}#invite={invite}"
        qr = base64.b64encode(self._qr_svg(url)).decode("ascii")
        return self._json(200, {"pin": pin, "qr": qr})

    def _update_playback(self, room: dict, body: dict):
        now_id = (room["now"] or {}).get("id")
        sequenced = "revision" in body
        control = sequenced and "playing" in body
        revision = body.get("revision")
        if sequenced:
            if type(revision) is not int or revision < 0 or not body.get("id"):
                raise ValueError("ข้อมูลการเล่นไม่ถูกต้อง")
            if body["id"] != now_id:
                return  # A seek, pause, or end report arrived after the room moved on.
            current_revision = room["playback_revision"]
            if control and revision <= current_revision:
                return  # Late or repeated command.
            if not control and revision != current_revision:
                return  # Position sample from before a command, or before it arrived.

        try:
            position = float(body.get("pos") or 0)
            duration = float(body.get("dur") or 0)
        except (TypeError, ValueError, OverflowError):
            raise ValueError("ข้อมูลการเล่นไม่ถูกต้อง") from None
        if not math.isfinite(position) or not math.isfinite(duration) or duration < 0:
            raise ValueError("ข้อมูลการเล่นไม่ถูกต้อง")

        snapshot = (room["playing"], room["fullscreen"], room.get("dur"), room.get("last_skip"), now_id)
        seek_jump = False
        if "pos" in body:
            incoming = max(0.0, position)
            expected = float(room.get("pos") or 0) + (
                (time.time() - float(room.get("at") or 0)) if room.get("playing") else 0.0
            )
            seek_jump = abs(incoming - expected) > 2.5
            room["pos"] = incoming
            room["at"] = time.time()
        if duration:
            room["dur"] = duration
        if "fullscreen" in body:
            room["fullscreen"] = bool(body["fullscreen"])
        if "playing" in body:
            playing = bool(body["playing"])
            # Older Host clients report transient pauses while the next video loads.
            guard = (
                not control
                and not playing
                and time.time() < float(room.get("play_guard_until") or 0)
                and position < 3
            )
            if not guard:
                room["playing"] = playing
            if control:
                room["playback_revision"] = revision
        if body.get("error") and room["now"]:
            room["last_skip"] = {"at": time.time()}
        if body.get("ended") and room["now"]:
            advance(room)
        current = (
            room["playing"],
            room["fullscreen"],
            room.get("dur"),
            room.get("last_skip"),
            (room["now"] or {}).get("id"),
        )
        if control or seek_jump or current != snapshot:
            bump(room)
        else:
            schedule_save()

    def _static(self, filename: str):
        file_path = PUBLIC_DIR / filename
        if not file_path.is_file():
            return self._send(404, b"not found", "text/plain")
        csp = ""
        if file_path.suffix == ".html":
            csp = HOST_CSP if filename == "host.html" else GUEST_CSP
        ctype = CONTENT_TYPES.get(file_path.suffix, "application/octet-stream")
        return self._send(200, file_path.read_bytes(), ctype, csp=csp)

    @staticmethod
    def _qr_svg(data: str) -> bytes:
        qr = qrcode.QRCode(error_correction=qrcode.constants.ERROR_CORRECT_M, box_size=10, border=4)
        qr.add_data(data)
        qr.make(fit=True)
        img = qr.make_image(image_factory=qrcode.image.svg.SvgPathImage)
        return img.to_string()

    def _qr(self, data: str):
        data = (data or "").strip()[:600] or PUBLIC_URL
        return self._send(200, self._qr_svg(data), "image/svg+xml")

    def _sse(self, room: dict, role: str, session_key: str):
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        # An explicit encoding stops proxies from compressing, and so delaying, the stream.
        self.send_header("Cache-Control", "no-store, no-transform")
        self.send_header("Content-Encoding", "identity")
        self.send_header("Connection", "keep-alive")
        self.send_header("X-Accel-Buffering", "no")
        self.end_headers()
        self.wfile.write(b"retry: 2000\n\n")
        self.wfile.flush()

        cond = room["cond"]
        last_seq = -1
        last_admin = False
        admin_key = self._cookie_key(room, ADMIN_COOKIE) if role == "guest" else ""
        try:
            while True:
                payload = None
                with cond:
                    if not room["closed"] and room["seq"] == last_seq:
                        cond.wait(timeout=15)
                    closed = room["closed"]
                    if not closed:
                        guest = None
                        admin = False
                        if role == "host":
                            if not host_session_valid(room) or not secrets.compare_digest(session_key, room["host_token_hash"]):
                                return
                            room["host_seen"] = time.time()
                        elif role == "admin":
                            if not self._admin_valid(room, session_key):
                                return
                        else:
                            guest = self._guest_session(room, session_key)
                            if not guest:
                                return
                            touch_guest(room, guest["id"])
                            admin = self._admin_valid(room, admin_key)
                        if room["seq"] != last_seq or last_admin != admin:
                            last_seq = room["seq"]
                            last_admin = admin
                            state = public_state(room, guest)
                            if guest:
                                state["admin"] = admin
                            payload = json.dumps(state)
                if closed:
                    self.wfile.write(
                        b"event: closed\ndata: "
                        + json.dumps({"reason": closed}).encode()
                        + b"\n\n"
                    )
                    self.wfile.flush()
                    return
                if payload:
                    self.wfile.write(b"event: state\ndata: " + payload.encode("utf-8") + b"\n\n")
                else:
                    self.wfile.write(b": ping\n\n")
                self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError, OSError):
            pass
        finally:
            self.close_connection = True


class Server(ThreadingHTTPServer):
    # The default backlog of 5 drops connections when many phones open the page at once.
    request_queue_size = 1024


def main():
    def stop(_signum, _frame):
        raise KeyboardInterrupt

    with Server((HOST, PORT), Handler) as server:
        invite_cipher()
        load_rooms()
        load_lyrics()
        signal.signal(signal.SIGTERM, stop)
        threading.Thread(target=cleanup_worker, daemon=True).start()
        for _ in range(4):
            threading.Thread(target=metadata_worker, daemon=True).start()
        print(f"[waterweb] listening on http://{HOST}:{PORT}  (public: {PUBLIC_URL})")
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass
        finally:
            save_rooms(required=True)


if __name__ == "__main__":
    main()
