"""Unit tests for party interactions (backend.party): reactions, voting,
random song/singer, lucky draw and the leaderboard."""

import random

import pytest

from backend import party, queue as q


def new_room():
    return {
        "queue": [],
        "now": None,
        "history": [],
        "song_limit": 0,
        "votes": {},
        "reactions": [],
        "seen": {},
        "guest_sessions": {},
        "party": party.default_settings(),
    }


def guest(gid="g1", nickname="Ann", avatar="🎤"):
    return {"id": gid, "nickname": nickname, "avatar": avatar, "expires_at": 9e9}


def info(video_id, title="Song"):
    return {"videoId": video_id, "title": title, "author": "A", "duration": 200,
            "thumb": f"https://i.ytimg.com/vi/{video_id}/hqdefault.jpg"}


def room_with_queue(n=3):
    room = new_room()
    q.add_request(room, info("aaaaaaaaaaa", "Now"), guest("owner", "Owner"))
    items = []
    for i in range(n):
        items.append(q.add_request(room, info(f"vid{i:08d}", f"Song {i}"), guest(f"g{i}", f"Singer {i}")))
    return room, items


# ---------------------------------------------------------------- reactions

def test_default_settings_enable_features():
    s = party.default_settings()
    assert s["voting"] is True
    assert s["reactions"] is True
    assert s["autoAdvance"] is True


def test_add_reaction_returns_event_with_profile():
    room, _ = room_with_queue()
    ev = party.add_reaction(room, guest(), "clap")
    assert ev["kind"] == "clap"
    assert ev["emoji"] == "👏"
    assert ev["nickname"] == "Ann"
    assert ev["avatar"] == "🎤"
    assert ev["id"]
    assert ev["at"] > 0
    assert room["reactions"][-1]["id"] == ev["id"]


def test_add_reaction_rejects_unknown_kind():
    room, _ = room_with_queue()
    with pytest.raises(party.PartyError) as e:
        party.add_reaction(room, guest(), "nuke")
    assert e.value.code == "invalid_reaction"


def test_add_reaction_respects_disable_flag():
    room, _ = room_with_queue()
    party.set_setting(room, "reactions", False)
    with pytest.raises(party.PartyError) as e:
        party.add_reaction(room, guest(), "heart")
    assert e.value.code == "reactions_disabled"


def test_reaction_log_is_bounded():
    room, _ = room_with_queue()
    for i in range(party.MAX_REACTION_LOG + 25):
        party.add_reaction(room, guest(f"g{i}", f"P{i}"), "heart")
    assert len(room["reactions"]) == party.MAX_REACTION_LOG


def test_reaction_totals_are_counted_per_guest():
    room, _ = room_with_queue()
    g = guest()
    party.add_reaction(room, g, "heart")
    party.add_reaction(room, g, "heart")
    party.add_reaction(room, g, "clap")
    assert party.reaction_total(room, g["id"]) == 3


def test_reaction_rate_limited_per_guest():
    room, _ = room_with_queue()
    g = guest()
    for _ in range(party.REACTION_BURST):
        party.add_reaction(room, g, "fire")
    with pytest.raises(party.PartyError) as e:
        party.add_reaction(room, g, "fire")
    assert e.value.code == "reaction_rate_limited"


# ---------------------------------------------------------------- voting

def test_toggle_vote_adds_then_removes():
    room, items = room_with_queue()
    g = guest()
    state = party.toggle_vote(room, g["id"], items[0]["id"])
    assert state == {"voted": True, "count": 1}
    assert party.vote_count(room, items[0]["id"]) == 1
    state = party.toggle_vote(room, g["id"], items[0]["id"])
    assert state == {"voted": False, "count": 0}


def test_vote_on_missing_item_is_rejected():
    room, _ = room_with_queue()
    with pytest.raises(party.PartyError) as e:
        party.toggle_vote(room, "g1", "nope")
    assert e.value.code == "not_found"


def test_cannot_vote_for_currently_playing_song():
    room, _ = room_with_queue()
    with pytest.raises(party.PartyError) as e:
        party.toggle_vote(room, "g1", room["now"]["id"])
    assert e.value.code == "not_votable"


def test_votes_disabled_setting():
    room, items = room_with_queue()
    party.set_setting(room, "voting", False)
    with pytest.raises(party.PartyError) as e:
        party.toggle_vote(room, "g1", items[0]["id"])
    assert e.value.code == "voting_disabled"


def test_vote_limit_per_guest():
    room, items = room_with_queue(4)
    for item in items[: party.MAX_VOTES_PER_GUEST]:
        party.toggle_vote(room, "g1", item["id"])
    with pytest.raises(party.PartyError) as e:
        party.toggle_vote(room, "g1", items[party.MAX_VOTES_PER_GUEST]["id"])
    assert e.value.code == "vote_limit"
    # removing a vote frees a slot
    party.toggle_vote(room, "g1", items[0]["id"])
    party.toggle_vote(room, "g1", items[party.MAX_VOTES_PER_GUEST]["id"])


def test_votes_are_cleared_for_removed_item():
    room, items = room_with_queue()
    party.toggle_vote(room, "g1", items[0]["id"])
    q.cancel_request(room, items[0]["id"], None, staff=True)
    assert party.vote_count(room, items[0]["id"]) == 0
    assert party.voted_items(room, "g1") == []


def test_top_voted_orders_by_count():
    room, items = room_with_queue(3)
    party.toggle_vote(room, "a", items[1]["id"])
    party.toggle_vote(room, "b", items[1]["id"])
    party.toggle_vote(room, "a", items[2]["id"])
    top = party.top_voted(room, limit=2)
    assert [t["id"] for t in top] == [items[1]["id"], items[2]["id"]]
    assert top[0]["votes"] == 2


# ---------------------------------------------------------------- random song / singer

def test_random_song_picks_from_queue_and_moves_it_first():
    room, items = room_with_queue(3)
    rng = random.Random(7)
    chosen = party.random_song(room, rng=rng)
    assert chosen["id"] in {i["id"] for i in items}
    assert room["queue"][0]["id"] == chosen["id"]


def test_random_song_empty_queue_raises():
    room = new_room()
    with pytest.raises(party.PartyError) as e:
        party.random_song(room)
    assert e.value.code == "queue_empty"


def test_random_singer_uses_online_guests():
    room, _ = room_with_queue()
    now = 1_000_000.0
    room["seen"] = {"g1": now - 5, "g2": now - 10, "offline": now - 999}
    room["guest_sessions"] = {"k1": guest("g1", "Ann"), "k2": guest("g2", "Bob")}
    picked = party.random_singer(room, rng=random.Random(1), now=now)
    assert picked["nickname"] in ("Ann", "Bob")
    assert set(picked) >= {"id", "nickname", "avatar"}


def test_random_singer_no_participants_raises():
    room = new_room()
    with pytest.raises(party.PartyError) as e:
        party.random_singer(room, now=1.0)
    assert e.value.code == "no_participants"


# ---------------------------------------------------------------- lucky draw

def test_lucky_draw_never_repeats_until_exhausted():
    room, _ = room_with_queue()
    now = 1000.0
    room["seen"] = {"g1": now, "g2": now}
    room["guest_sessions"] = {"k1": guest("g1", "Ann"), "k2": guest("g2", "Bob")}
    rng = random.Random(3)
    first = party.lucky_draw(room, rng=rng, now=now)
    second = party.lucky_draw(room, rng=rng, now=now)
    assert {first["nickname"], second["nickname"]} == {"Ann", "Bob"}
    # everyone already won -> a new round starts
    third = party.lucky_draw(room, rng=rng, now=now)
    assert third["nickname"] in ("Ann", "Bob")
    assert len(room["luckyWinners"]) == 1


def test_lucky_draw_no_participants_raises():
    room = new_room()
    with pytest.raises(party.PartyError) as e:
        party.lucky_draw(room, now=1.0)
    assert e.value.code == "no_participants"


# ---------------------------------------------------------------- leaderboard

def test_leaderboard_counts_sung_songs_and_reactions():
    room, items = room_with_queue(2)
    # finish "Now" (owner) then skip one of the queued songs by singer g0
    q.advance(room)                # owner completed, g0 now singing
    q.skip(room)                   # g0 skipped, g1 now singing
    party.add_reaction(room, guest("g1", "Singer 1"), "heart")
    party.add_reaction(room, guest("g1", "Singer 1"), "fire")
    board = party.leaderboard(room)
    by_name = {row["nickname"]: row for row in board}
    assert by_name["Owner"]["songs"] == 1
    assert by_name["Singer 1"]["reactions"] == 2
    assert board[0]["score"] >= board[-1]["score"]


def test_set_setting_validates_known_keys():
    room = new_room()
    with pytest.raises(party.PartyError):
        party.set_setting(room, "nonsense", True)
    party.set_setting(room, "voting", False)
    assert room["party"]["voting"] is False


def test_settings_can_be_read_from_room_defaults():
    room = new_room()
    room.pop("party")
    assert party.settings(room)["voting"] is True
    party.set_setting(room, "voting", False)
    assert party.settings(room)["voting"] is False
