"""Unit tests for the singer queue module (backend.queue)."""

import pytest

from backend import queue as q


def make_room():
    return {
        "queue": [],
        "now": None,
        "history": [],
        "song_limit": 0,
        "votes": {},
        "reactions": [],
    }


def guest(gid="g1", nickname="Ann", avatar="🎤"):
    return {"id": gid, "nickname": nickname, "avatar": avatar}


def info(video_id="abcdefghijk", title="Song", author="Artist", duration=200):
    return {
        "videoId": video_id,
        "title": title,
        "author": author,
        "duration": duration,
        "thumb": f"https://i.ytimg.com/vi/{video_id}/hqdefault.jpg",
    }


# ---------------------------------------------------------------- modes

def test_normalize_mode_defaults_to_solo():
    assert q.normalize_mode("") == "solo"
    assert q.normalize_mode(None) == "solo"
    assert q.normalize_mode("duet") == "duet"
    assert q.normalize_mode("GROUP") == "group"
    assert q.normalize_mode("weird") == "solo"


def test_normalize_members_cleans_and_limits():
    members = q.normalize_members([" Bob ", "Bob", "", "x" * 60, " เฌอ "])
    assert members[0] == "Bob"
    assert "x" * 60 not in members
    assert len(members) <= q.MAX_MEMBERS
    assert len(members) == len(set(members))


def test_normalize_members_rejects_non_list():
    with pytest.raises(q.QueueError):
        q.normalize_members("not a list")


def test_item_has_singer_profile_and_status():
    room = make_room()
    item = q.add_request(room, info(), guest(), mode="duet", members=["Bob"])
    assert item["status"] == "singing"  # first request starts playing immediately
    assert item["nickname"] == "Ann"
    assert item["avatar"] == "🎤"
    assert item["mode"] == "duet"
    assert item["members"] == ["Bob"]
    assert item["singers"] == ["Ann", "Bob"]
    assert item["requestedAt"] > 0


def test_solo_item_singers_is_just_requester():
    room = make_room()
    room["now"] = q.add_request(room, info(), guest())  # occupies now
    item = q.add_request(room, info("bbbbbbbbbbb"), guest("g2", "Bee"), mode="solo", members=["Bob"])
    assert item["singers"] == ["Bee"]
    assert item["members"] == []


# ---------------------------------------------------------------- add / limits

def test_second_request_goes_to_queue_and_gets_positions():
    room = make_room()
    first = q.add_request(room, info(), guest())
    assert room["now"] is first
    second = q.add_request(room, info("bbbbbbbbbbb", "Song 2"), guest("g2", "Bob"))
    third = q.add_request(room, info("ccccccccccc", "Song 3"), guest("g3", "Cee"))
    assert [i["id"] for i in room["queue"]] == [second["id"], third["id"]]
    assert q.position_of(room, second["id"]) == 1
    assert q.position_of(room, third["id"]) == 2


def test_duplicate_by_same_guest_is_rejected():
    room = make_room()
    q.add_request(room, info(), guest())
    with pytest.raises(q.QueueError) as e:
        q.add_request(room, info(), guest())
    assert e.value.code == "duplicate"


def test_duplicate_song_in_queue_by_other_guest_is_rejected():
    room = make_room()
    q.add_request(room, info(), guest())
    with pytest.raises(q.QueueError) as e:
        q.add_request(room, info(), guest("g2", "Bob"))
    assert e.value.code == "duplicate_song"


def test_staff_can_bypass_duplicate_song():
    room = make_room()
    q.add_request(room, info(), guest())
    item = q.add_request(room, info(), guest("g2", "Bob"), staff=True)
    assert item["videoId"] == "abcdefghijk"


def test_song_limit_enforced_per_guest():
    room = make_room()
    room["song_limit"] = 1
    q.add_request(room, info(), guest())  # now: does not count
    q.add_request(room, info("bbbbbbbbbbb"), guest())  # waiting -> 1
    with pytest.raises(q.QueueError) as e:
        q.add_request(room, info("ccccccccccc"), guest())
    assert e.value.code == "limit_reached"
    # a different guest can still request
    q.add_request(room, info("ddddddddddd"), guest("g2", "Bob"))


def test_song_limit_uses_room_dict_directly():
    room = make_room()
    room["song_limit"] = 1
    q.add_request(room, info("aaaaaaaaaaa"), guest())
    q.add_request(room, info("bbbbbbbbbbb"), guest())
    # bypass
    q.add_request(room, info("ccccccccccc"), guest(), staff=True)


def test_queue_full_raises():
    room = make_room()
    room["now"] = {"id": "n"}
    room["queue"] = [{"id": f"i{i}"} for i in range(q.MAX_QUEUE)]
    with pytest.raises(q.QueueError) as e:
        q.add_request(room, info("zzzzzzzzzzz"), guest())
    assert e.value.code == "queue_full"


# ---------------------------------------------------------------- cancel / remove

def test_cancel_own_waiting_request():
    room = make_room()
    q.add_request(room, info(), guest())
    item = q.add_request(room, info("bbbbbbbbbbb"), guest())
    removed = q.cancel_request(room, item["id"], guest())
    assert removed["id"] == item["id"]
    assert room["queue"] == []
    assert removed["status"] == "cancelled"


def test_cannot_cancel_other_guest_request():
    room = make_room()
    q.add_request(room, info(), guest())
    item = q.add_request(room, info("bbbbbbbbbbb"), guest())
    with pytest.raises(q.QueueError) as e:
        q.cancel_request(room, item["id"], guest("g2", "Bob"))
    assert e.value.code == "forbidden"


def test_admin_can_cancel_any_request():
    room = make_room()
    q.add_request(room, info(), guest())
    item = q.add_request(room, info("bbbbbbbbbbb"), guest())
    removed = q.cancel_request(room, item["id"], None, staff=True)
    assert removed["status"] == "cancelled"


def test_cancel_missing_item():
    room = make_room()
    with pytest.raises(q.QueueError) as e:
        q.cancel_request(room, "nope", guest())
    assert e.value.code == "not_found"


# ---------------------------------------------------------------- advance

def test_advance_completes_previous_and_promotes_next():
    room = make_room()
    first = q.add_request(room, info(), guest())
    second = q.add_request(room, info("bbbbbbbbbbb"), guest("g2", "Bob"))
    prev, nxt = q.advance(room)
    assert prev["id"] == first["id"] and prev["status"] == "completed"
    assert nxt["id"] == second["id"] and nxt["status"] == "singing"
    assert room["now"] is nxt
    assert room["history"][-1]["id"] == first["id"]


def test_advance_with_empty_queue_clears_now():
    room = make_room()
    first = q.add_request(room, info(), guest())
    prev, nxt = q.advance(room)
    assert nxt is None
    assert room["now"] is None
    assert prev["status"] == "completed"


def test_skip_marks_skipped_not_completed():
    room = make_room()
    first = q.add_request(room, info(), guest())
    prev, nxt = q.skip(room)
    assert prev["status"] == "skipped"
    assert prev["endedAt"] > 0


def test_preparing_status_marks_first_waiting_item():
    room = make_room()
    q.add_request(room, info(), guest())
    a = q.add_request(room, info("bbbbbbbbbbb"), guest())
    b = q.add_request(room, info("ccccccccccc"), guest())
    q.refresh_statuses(room)
    assert a["status"] == "preparing"
    assert b["status"] == "waiting"


# ---------------------------------------------------------------- reorder / singer

def test_reorder_up_down():
    room = make_room()
    room["now"] = {"id": "n"}
    a = q.add_request(room, info("aaaaaaaaaaa"), guest())
    b = q.add_request(room, info("bbbbbbbbbbb"), guest())
    c = q.add_request(room, info("ccccccccccc"), guest())
    assert q.reorder(room, c["id"], "up") is True
    assert [i["id"] for i in room["queue"]] == [a["id"], c["id"], b["id"]]
    assert q.reorder(room, a["id"], "down") is True
    assert [i["id"] for i in room["queue"]] == [c["id"], a["id"], b["id"]]
    assert q.reorder(room, c["id"], "up") is False  # already first


def test_change_singer_updates_item():
    room = make_room()
    room["now"] = {"id": "n"}
    item = q.add_request(room, info("aaaaaaaaaaa"), guest())
    ok = q.change_singer(room, item["id"], {"nickname": "New Singer", "avatar": "🎸"}, mode="group", members=["A", "B"])
    assert ok is True
    assert item["nickname"] == "New Singer"
    assert item["avatar"] == "🎸"
    assert item["mode"] == "group"
    assert item["singers"] == ["New Singer", "A", "B"]


def test_change_singer_validates_nickname():
    room = make_room()
    room["now"] = {"id": "n"}
    item = q.add_request(room, info("aaaaaaaaaaa"), guest())
    with pytest.raises(q.QueueError):
        q.change_singer(room, item["id"], {"nickname": "", "avatar": "🎸"})


def test_history_is_capped():
    room = make_room()
    for i in range(q.MAX_HISTORY + 10):
        q.add_request(room, info(f"vid{i:08d}"), guest(f"g{i}", f"N{i}"))
        q.advance(room)
    assert len(room["history"]) == q.MAX_HISTORY


def test_duplicate_after_previous_finished_is_allowed():
    room = make_room()
    q.add_request(room, info(), guest())
    q.advance(room)
    room["votes"] = {}
    item = q.add_request(room, info(), guest())
    assert item["videoId"] == "abcdefghijk"
