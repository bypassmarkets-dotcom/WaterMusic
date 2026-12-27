"""Party interactions: reactions, voting, random song/singer, lucky draw,
leaderboard.

All state lives in the existing room dict (``room["reactions"]``,
``room["votes"]``, ``room["party"]``, ``room["luckyWinners"]``) so the
existing SSE ``bump(room)`` broadcasts changes to every device.
"""

from __future__ import annotations

import random
import time

MAX_REACTION_LOG = 80
REACTION_BURST = 8          # max reactions per guest within REACTION_WINDOW_S
REACTION_WINDOW_S = 4.0
MAX_VOTES_PER_GUEST = 3

# kind -> emoji + animation hint used by the Host screen
REACTIONS = {
    "clap": {"emoji": "👏", "label": "ปรบมือ", "effect": "applause"},
    "heart": {"emoji": "❤️", "label": "หัวใจ", "effect": "hearts"},
    "fire": {"emoji": "🔥", "label": "ไฟ", "effect": "fire"},
    "firework": {"emoji": "🎆", "label": "ดอกไม้ไฟ", "effect": "fireworks"},
    "confetti": {"emoji": "🎉", "label": "คอนเฟตตี", "effect": "confetti"},
    "bravo": {"emoji": "🙌", "label": "สุดยอด", "effect": "applause"},
    "love": {"emoji": "😍", "label": "ปลื้ม", "effect": "hearts"},
    "cheer": {"emoji": "🥳", "label": "ฉลอง", "effect": "confetti"},
}

DEFAULT_SETTINGS = {
    "voting": True,
    "reactions": True,
    "autoAdvance": True,
}

SETTING_KEYS = tuple(DEFAULT_SETTINGS)
PARTICIPANT_STALE_S = 75


class PartyError(ValueError):
    def __init__(self, message: str, code: str = "party_error"):
        super().__init__(message)
        self.code = code


def default_settings() -> dict:
    return dict(DEFAULT_SETTINGS)


def settings(room: dict) -> dict:
    current = room.get("party")
    if not isinstance(current, dict):
        current = default_settings()
        room["party"] = current
    for key, value in DEFAULT_SETTINGS.items():
        current.setdefault(key, value)
    return current


def set_setting(room: dict, key: str, value) -> dict:
    if key not in SETTING_KEYS:
        raise PartyError("ไม่รู้จักการตั้งค่านี้", "invalid_setting")
    settings(room)[key] = bool(value)
    return settings(room)


# ---------------------------------------------------------------- reactions

def _reaction_log(room: dict) -> list:
    log = room.get("reactions")
    if not isinstance(log, list):
        log = []
        room["reactions"] = log
    return log


def _reaction_times(room: dict) -> dict:
    times = room.get("reactionTimes")
    if not isinstance(times, dict):
        times = {}
        room["reactionTimes"] = times
    return times


def add_reaction(room: dict, guest: dict, kind: str) -> dict:
    """Record a reaction burst from a guest.  Returns the event for SSE."""
    if not settings(room)["reactions"]:
        raise PartyError("ปิดการส่งรีแอ็กชันอยู่", "reactions_disabled")
    spec = REACTIONS.get(kind)
    if not spec:
        raise PartyError("ไม่รู้จักรีแอ็กชันนี้", "invalid_reaction")
    guest = guest or {}
    gid = guest.get("id") or ""
    now = time.time()
    times = _reaction_times(room)
    recent = [t for t in times.get(gid, []) if now - t < REACTION_WINDOW_S]
    if len(recent) >= REACTION_BURST:
        raise PartyError("ส่งรีแอ็กชันถี่เกินไป", "reaction_rate_limited")
    recent.append(now)
    times[gid] = recent

    event = {
        "id": f"{now:.3f}-{len(_reaction_log(room))}",
        "kind": kind,
        "emoji": spec["emoji"],
        "effect": spec["effect"],
        "by": gid,
        "nickname": guest.get("nickname", ""),
        "avatar": guest.get("avatar", "🎤"),
        "at": now,
    }
    log = _reaction_log(room)
    log.append({k: event[k] for k in ("id", "kind", "emoji", "effect", "by", "nickname", "avatar", "at")})
    if len(log) > MAX_REACTION_LOG:
        del log[: len(log) - MAX_REACTION_LOG]
    totals = room.get("reactionTotals")
    if not isinstance(totals, dict):
        totals = {}
        room["reactionTotals"] = totals
    totals[gid] = int(totals.get(gid, 0)) + 1
    return event


def reaction_total(room: dict, guest_id: str) -> int:
    totals = room.get("reactionTotals")
    if not isinstance(totals, dict):
        return 0
    return int(totals.get(guest_id, 0))


def clear_reactions(room: dict) -> None:
    room["reactions"] = []


# ---------------------------------------------------------------- voting

def _votes(room: dict) -> dict:
    votes = room.get("votes")
    if not isinstance(votes, dict):
        votes = {}
        room["votes"] = votes
    return votes


def vote_count(room: dict, item_id: str) -> int:
    return len(_votes(room).get(item_id) or [])


def voted_items(room: dict, guest_id: str) -> list[str]:
    if not guest_id:
        return []
    return [item_id for item_id, voters in _votes(room).items() if guest_id in (voters or [])]


def _waiting_ids(room: dict) -> set[str]:
    return {item["id"] for item in room.get("queue") or []}


def toggle_vote(room: dict, guest_id: str, item_id: str) -> dict:
    """Toggle one guest's vote on a waiting (not playing) song."""
    if not settings(room)["voting"]:
        raise PartyError("ปิดการโหวตอยู่", "voting_disabled")
    if not guest_id:
        raise PartyError("กรุณาเข้าห้องก่อน", "join_required")
    if item_id not in _waiting_ids(room):
        if room.get("now") and room["now"]["id"] == item_id:
            raise PartyError("โหวตเพลงที่กำลังเล่นอยู่ไม่ได้", "not_votable")
        raise PartyError("ไม่พบเพลงนี้ในคิว", "not_found")
    votes = _votes(room)
    voters = list(votes.get(item_id) or [])
    if guest_id in voters:
        voters.remove(guest_id)
        voted = False
    else:
        if len(voted_items(room, guest_id)) >= MAX_VOTES_PER_GUEST:
            raise PartyError(f"โหวตได้สูงสุด {MAX_VOTES_PER_GUEST} เพลง", "vote_limit")
        voters.append(guest_id)
        voted = True
    if voters:
        votes[item_id] = voters
    else:
        votes.pop(item_id, None)
    return {"voted": voted, "count": len(voters)}


def prune_votes(room: dict) -> None:
    """Drop votes that reference songs no longer waiting."""
    valid = _waiting_ids(room)
    votes = _votes(room)
    for item_id in list(votes.keys()):
        if item_id not in valid:
            votes.pop(item_id, None)


def top_voted(room: dict, limit: int = 3) -> list[dict]:
    votes = _votes(room)
    queue = room.get("queue") or []
    rows = []
    for item in queue:
        count = len(votes.get(item["id"]) or [])
        if count:
            rows.append({"id": item["id"], "title": item.get("title", ""),
                         "nickname": item.get("nickname", ""), "votes": count})
    rows.sort(key=lambda r: -r["votes"])
    return rows[:limit]


# ---------------------------------------------------------------- random

def random_song(room: dict, rng: random.Random | None = None) -> dict:
    """Pick a random waiting request and move it to the front of the queue."""
    queue = room.get("queue") or []
    if not queue:
        raise PartyError("ไม่มีเพลงในคิวให้สุ่ม", "queue_empty")
    rng = rng or random.Random()
    chosen = rng.choice(queue)
    queue.remove(chosen)
    queue.insert(0, chosen)
    return chosen


def online_guests(room: dict, now: float | None = None) -> list[dict]:
    """Guest profiles of participants seen recently (derived from ``seen``)."""
    now = time.time() if now is None else now
    seen = room.get("seen") or {}
    profiles = {}
    for guest in (room.get("guest_sessions") or {}).values():
        if isinstance(guest, dict) and guest.get("id"):
            profiles[guest["id"]] = guest
    out = []
    for gid, ts in seen.items():
        if now - float(ts) > PARTICIPANT_STALE_S:
            continue
        guest = profiles.get(gid)
        if guest:
            out.append({"id": gid, "nickname": guest.get("nickname", ""),
                        "avatar": guest.get("avatar", "🎤")})
    out.sort(key=lambda g: g["nickname"])
    return out


def random_singer(room: dict, rng: random.Random | None = None, now: float | None = None) -> dict:
    candidates = online_guests(room, now)
    if not candidates:
        raise PartyError("ยังไม่มีผู้เข้าร่วมออนไลน์", "no_participants")
    rng = rng or random.Random()
    return rng.choice(candidates)


def lucky_draw(room: dict, rng: random.Random | None = None, now: float | None = None) -> dict:
    """Pick a random online participant who has not won in the current round."""
    candidates = online_guests(room, now)
    if not candidates:
        raise PartyError("ยังไม่มีผู้เข้าร่วมออนไลน์", "no_participants")
    rng = rng or random.Random()
    winners = room.get("luckyWinners")
    if not isinstance(winners, list):
        winners = []
        room["luckyWinners"] = winners
    all_ids = {c["id"] for c in candidates}
    round_ids = {w["id"] for w in winners}
    remaining = [c for c in candidates if c["id"] not in round_ids]
    if not remaining:
        winners.clear()
        remaining = candidates
    winner = rng.choice(remaining)
    entry = {"id": winner["id"], "nickname": winner["nickname"],
             "avatar": winner.get("avatar", "🎤"), "at": time.time()}
    winners.append(entry)
    if len(winners) > 100:
        del winners[: len(winners) - 100]
    return entry


# ---------------------------------------------------------------- leaderboard

def leaderboard(room: dict) -> list[dict]:
    """Party leaderboard: completed songs (+2), reactions (+1) from history."""
    stats: dict[str, dict] = {}

    def row(name: str, avatar: str = "🎤") -> dict:
        entry = stats.get(name)
        if not entry:
            entry = {"nickname": name, "avatar": avatar, "songs": 0, "skipped": 0, "reactions": 0, "score": 0}
            stats[name] = entry
        return entry

    for item in room.get("history") or []:
        names = item.get("singers") or ([item["nickname"]] if item.get("nickname") else [])
        for name in names:
            entry = row(name)
            if item.get("status") == "completed":
                entry["songs"] += 1
                entry["score"] += 2
            elif item.get("status") == "skipped":
                entry["skipped"] += 1

    now = room.get("now")
    if now and now.get("status") == "singing":
        for name in now.get("singers") or ([now["nickname"]] if now.get("nickname") else []):
            row(name)  # show current singers even with score 0

    # Reactions: attribute to the reacting guest's nickname from the log.
    for reaction in room.get("reactions") or []:
        name = reaction.get("nickname") or ""
        if not name:
            continue
        entry = row(name, reaction.get("avatar", "🎤"))
        entry["reactions"] += 1
        entry["score"] += 1

    for total_guest_id, total in (room.get("reactionTotals") or {}).items():
        if not isinstance(total, int):
            continue

    rows = sorted(stats.values(), key=lambda e: (-e["score"], -e["songs"], e["nickname"]))
    return rows[:20]


def public_party(room: dict) -> dict:
    """Party-state summary attached to the SSE state payload."""
    return {
        "settings": settings(room),
        "reactions": (room.get("reactions") or [])[-20:],
        "votes": {k: len(v) for k, v in (room.get("votes") or {}).items()},
        "topVoted": top_voted(room, limit=3),
        "leaderboard": leaderboard(room)[:10],
        "luckyWinners": (room.get("luckyWinners") or [])[-10:],
    }
