"""Singer-oriented queue model.

Every queue entry represents *a singer request* (not just a song)::

    {
      "id": "abc123",
      "videoId": "dQw4w9WgXcQ",
      "title": "...", "author": "...", "thumb": "..." , "duration": 215,
      "by": "<guest id>", "nickname": "Ann", "avatar": "🎤",
      "mode": "solo" | "duet" | "group",
      "members": ["Bob"],            # extra singers (duet / group)
      "singers": ["Ann", "Bob"],     # computed display list
      "status": "waiting" | "preparing" | "singing" | "completed" | "skipped" | "cancelled",
      "requestedAt": 1767..., "startedAt": null, "endedAt": null
    }

The functions mutate the plain room dict in place (``room["queue"]``,
``room["now"]``, ``room["history"]``) so they integrate with the existing
``server.py`` room structure and its locking/SSE ``bump()``.
"""

from __future__ import annotations

import secrets
import time

MAX_QUEUE = 300
MAX_HISTORY = 60
MAX_MEMBERS = 8
MAX_MEMBER_NAME = 24

MODES = ("solo", "duet", "group")

STATUS_WAITING = "waiting"
STATUS_PREPARING = "preparing"
STATUS_SINGING = "singing"
STATUS_COMPLETED = "completed"
STATUS_SKIPPED = "skipped"
STATUS_CANCELLED = "cancelled"

STATUSES = (STATUS_WAITING, STATUS_PREPARING, STATUS_SINGING,
            STATUS_COMPLETED, STATUS_SKIPPED, STATUS_CANCELLED)


class QueueError(ValueError):
    """Queue rule violation; ``code`` lets HTTP map to a status."""

    def __init__(self, message: str, code: str = "queue_error"):
        super().__init__(message)
        self.code = code


def normalize_mode(value) -> str:
    if isinstance(value, str) and value.strip().lower() in MODES:
        return value.strip().lower()
    return "solo"


def normalize_members(value) -> list[str]:
    """Clean the extra singer names for duet / group requests."""
    if value is None:
        return []
    if not isinstance(value, list):
        raise QueueError("รายชื่อนักร้องต้องเป็นลิสต์", "invalid_members")
    out: list[str] = []
    for raw in value:
        if not isinstance(raw, str):
            continue
        name = "".join(ch for ch in raw if ch >= " ").strip()[:MAX_MEMBER_NAME]
        if len(name) < 1:
            continue
        if name not in out:
            out.append(name)
        if len(out) >= MAX_MEMBERS:
            break
    return out


def singers_of(item: dict) -> list[str]:
    names = []
    if item.get("nickname"):
        names.append(item["nickname"])
    for m in item.get("members") or []:
        if m and m not in names:
            names.append(m)
    return names


def _viewer_matches(item: dict, viewer_id: str) -> bool:
    return bool(viewer_id) and item.get("by") == viewer_id


def make_item(info: dict, guest: dict | None, *, mode: str = "solo", members=None) -> dict:
    """Build a new singer request item from YouTube metadata + guest profile."""
    guest = guest or {}
    norm_mode = normalize_mode(mode)
    norm_members = normalize_members(members) if norm_mode != "solo" else []
    item = {
        "id": secrets.token_urlsafe(6),
        "videoId": info["videoId"],
        "title": info.get("title", "") or f"YouTube video {info['videoId']}",
        "author": info.get("author", ""),
        "thumb": info.get("thumb", ""),
        "art": info.get("art") or info.get("thumb", ""),
        "duration": info.get("duration"),
        "by": guest.get("id", ""),
        "nickname": guest.get("nickname", ""),
        "avatar": guest.get("avatar", "🎤"),
        "mode": norm_mode,
        "members": norm_members,
        "status": STATUS_WAITING,
        "requestedAt": time.time(),
        "startedAt": None,
        "endedAt": None,
    }
    item["singers"] = singers_of(item)
    return item


def _pending_songs(room: dict) -> set[str]:
    pending = {i.get("videoId") for i in room.get("queue", []) if i.get("videoId")}
    if room.get("now") and room["now"].get("videoId"):
        pending.add(room["now"]["videoId"])
    return pending


def queued_by(room: dict, viewer_id: str) -> int:
    """Waiting songs owned by this guest (currently playing does not count)."""
    return sum(1 for item in room.get("queue", []) if item.get("by") == viewer_id)


def add_request(room: dict, info: dict, guest: dict | None, *, mode: str = "solo",
                members=None, staff: bool = False) -> dict:
    """Add a singer request.  First request starts playing if nothing is on."""
    queue = room.setdefault("queue", [])
    now = room.get("now")
    pending = _pending_songs(room)

    if not staff:
        if info["videoId"] in pending:
            if any(i.get("by") == (guest or {}).get("id") and i.get("videoId") == info["videoId"]
                   for i in ([now] if now else []) + queue):
                raise QueueError("คุณเพิ่มเพลงนี้ไว้แล้ว", "duplicate")
            raise QueueError("เพลงนี้อยู่ในคิวแล้ว", "duplicate_song")
        limit = int(room.get("song_limit") or 0)
        if limit and guest and queued_by(room, guest["id"]) >= limit:
            raise QueueError("คุณมีเพลงรอในคิวถึงลิมิตแล้ว", "limit_reached")

    if len(queue) >= MAX_QUEUE and now is not None:
        raise QueueError("คิวเต็มแล้ว", "queue_full")

    item = make_item(info, guest, mode=mode, members=members)
    if now is None:
        item["status"] = STATUS_SINGING
        item["startedAt"] = time.time()
        room["now"] = item
    else:
        queue.append(item)
    refresh_statuses(room)
    return item


def refresh_statuses(room: dict) -> None:
    """The first waiting item is 'preparing', the rest stay 'waiting'."""
    queue = room.get("queue") or []
    for idx, item in enumerate(queue):
        if item.get("status") in (STATUS_WAITING, STATUS_PREPARING):
            item["status"] = STATUS_PREPARING if idx == 0 else STATUS_WAITING
    if room.get("now") is not None:
        room["now"]["status"] = STATUS_SINGING


def position_of(room: dict, item_id: str) -> int | None:
    for idx, item in enumerate(room.get("queue") or []):
        if item["id"] == item_id:
            return idx + 1
    return None


def _find(room: dict, item_id: str) -> tuple[str, int]:
    for idx, item in enumerate(room.get("queue") or []):
        if item["id"] == item_id:
            return "queue", idx
    now = room.get("now")
    if now and now["id"] == item_id:
        return "now", 0
    raise QueueError("ไม่พบเพลงนี้ในคิว", "not_found")


def cancel_request(room: dict, item_id: str, guest: dict | None, *, staff: bool = False) -> dict:
    """Cancel a *waiting* request (owner or staff).  Returns the cancelled item."""
    where, idx = _find(room, item_id)
    queue = room["queue"]
    item = queue[idx] if where == "queue" else room["now"]
    if not staff and not _viewer_matches(item, (guest or {}).get("id", "")):
        raise QueueError("ลบได้เฉพาะเพลงของตัวเองเท่านั้น", "forbidden")
    if where == "now":
        raise QueueError("เพลงนี้กำลังเล่นอยู่ ใช้ปุ่มข้ามแทน", "playing")
    item["status"] = STATUS_CANCELLED
    item["endedAt"] = time.time()
    queue.pop(idx)
    _prune_votes(room, item["id"])
    refresh_statuses(room)
    return item


def _prune_votes(room: dict, item_id: str) -> None:
    votes = room.get("votes")
    if isinstance(votes, dict):
        votes.pop(item_id, None)


def _archive(room: dict, item: dict) -> None:
    history = room.setdefault("history", [])
    history.append({k: item.get(k) for k in (
        "id", "videoId", "title", "author", "nickname", "avatar", "mode",
        "singers", "status", "requestedAt", "startedAt", "endedAt")})
    if len(history) > MAX_HISTORY:
        del history[: len(history) - MAX_HISTORY]


def _finish_current(room: dict, status: str) -> dict | None:
    now = room.get("now")
    if not now:
        return None
    now["status"] = status
    now["endedAt"] = time.time()
    _archive(room, now)
    room.pop("votes", None)
    room["votes"] = {}
    return now


def finish_current(room: dict, status: str = STATUS_CANCELLED) -> dict | None:
    """Archive the current song and clear ``now`` *without* promoting the next."""
    prev = _finish_current(room, status)
    if prev:
        _prune_votes(room, prev["id"])
    room["now"] = None
    return prev


def clear_queue(room: dict) -> int:
    """Cancel every waiting request (staff 'clear queue')."""
    queue = room.get("queue") or []
    for item in queue:
        item["status"] = STATUS_CANCELLED
        item["endedAt"] = time.time()
        _prune_votes(room, item["id"])
    count = len(queue)
    queue.clear()
    refresh_statuses(room)
    return count


def advance(room: dict, status: str = STATUS_COMPLETED) -> tuple[dict | None, dict | None]:
    """Finish the current song and promote the next waiting request.

    Returns ``(previous_item, new_now)``.
    """
    prev = _finish_current(room, status)
    if prev:
        _prune_votes(room, prev["id"])
    queue = room.get("queue") or []
    if queue:
        nxt = queue.pop(0)
        nxt["status"] = STATUS_SINGING
        nxt["startedAt"] = time.time()
        _prune_votes(room, nxt["id"])
        room["now"] = nxt
    else:
        room["now"] = None
    refresh_statuses(room)
    return prev, room.get("now")


def skip(room: dict) -> tuple[dict | None, dict | None]:
    return advance(room, status=STATUS_SKIPPED)


def reorder(room: dict, item_id: str, direction: str) -> bool:
    """Move a waiting item one slot up/down.  Returns True if it moved."""
    queue = room.get("queue") or []
    idx = next((i for i, it in enumerate(queue) if it["id"] == item_id), None)
    if idx is None:
        raise QueueError("ไม่พบเพลงนี้ในคิว", "not_found")
    to = idx - 1 if direction == "up" else idx + 1
    to = max(0, min(len(queue) - 1, to))
    if to == idx:
        return False
    queue.insert(to, queue.pop(idx))
    refresh_statuses(room)
    return True


def change_singer(room: dict, item_id: str, singer: dict, *, mode=None, members=None) -> bool:
    """Replace the singer profile of a waiting/current item (staff action)."""
    nickname = "".join(ch for ch in str((singer or {}).get("nickname") or "") if ch >= " ").strip()[:24]
    if len(nickname) < 1:
        raise QueueError("ใส่ชื่อนักร้อง 1–24 ตัวอักษร", "invalid_singer")
    avatar = str((singer or {}).get("avatar") or "🎤")[:8]
    where, idx = _find(room, item_id)
    item = room["queue"][idx] if where == "queue" else room["now"]
    item["nickname"] = nickname
    item["avatar"] = avatar
    if mode is not None:
        item["mode"] = normalize_mode(mode)
        if item["mode"] == "solo":
            item["members"] = []
    if members is not None:
        item["members"] = normalize_members(members) if item["mode"] != "solo" else []
    item["singers"] = singers_of(item)
    return True


def move_to_front(room: dict, item_id: str) -> bool:
    """Staff shortcut: put a waiting request next in line."""
    queue = room.get("queue") or []
    idx = next((i for i, it in enumerate(queue) if it["id"] == item_id), None)
    if idx is None:
        raise QueueError("ไม่พบเพลงนี้ในคิว", "not_found")
    if idx == 0:
        return False
    queue.insert(0, queue.pop(idx))
    refresh_statuses(room)
    return True


def public_item(item: dict | None, viewer_id: str = "") -> dict | None:
    """Client-facing view of a singer request."""
    if not item:
        return None
    return {
        "id": item["id"],
        "videoId": item["videoId"],
        "title": item.get("title", ""),
        "author": item.get("author", ""),
        "thumb": item.get("thumb", ""),
        "art": item.get("art") or item.get("thumb", ""),
        "duration": item.get("duration"),
        "nickname": item.get("nickname", ""),
        "avatar": item.get("avatar", "🎤"),
        "mode": item.get("mode", "solo"),
        "members": list(item.get("members") or []),
        "singers": list(item.get("singers") or singers_of(item)),
        "status": item.get("status", STATUS_WAITING),
        "requestedAt": item.get("requestedAt"),
        "mine": bool(viewer_id) and item.get("by") == viewer_id,
    }


def stats(room: dict) -> dict:
    """Summary numbers used by the event export and leaderboard fallbacks."""
    history = room.get("history") or []
    by_singer: dict[str, dict] = {}
    for item in history:
        if item.get("status") not in (STATUS_COMPLETED, STATUS_SKIPPED):
            continue
        for name in item.get("singers") or [item.get("nickname") or ""]:
            if not name:
                continue
            entry = by_singer.setdefault(name, {"nickname": name, "songs": 0, "skipped": 0})
            if item.get("status") == STATUS_COMPLETED:
                entry["songs"] += 1
            else:
                entry["skipped"] += 1
    leaderboard = sorted(by_singer.values(), key=lambda e: (-e["songs"], -e["skipped"], e["nickname"]))
    return {
        "songsSung": sum(1 for i in history if i.get("status") == STATUS_COMPLETED),
        "songsSkipped": sum(1 for i in history if i.get("status") == STATUS_SKIPPED),
        "leaderboard": leaderboard[:20],
    }
