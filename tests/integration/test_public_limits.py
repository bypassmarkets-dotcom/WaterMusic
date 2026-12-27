"""Integration: rules that matter when strangers share one server."""

import json

import pytest

from conftest import Client, join_guest

VID = "dQw4w9WgXcQ"


def open_room(server_env, name, password="pw-123456", ip=None):
    host = Client("127.0.0.1", server_env["port"])
    headers = {"X-Forwarded-For": ip} if ip else None
    status, data = host.post("/wm/host/claim", {"room": name, "password": password}, headers=headers)
    return host, status, data


def staff(name, data, **extra):
    return {"room": name, "role": "host", "hostSession": data["hostSession"], "videoId": VID, **extra}


def lines_of(host, name):
    status, got = host.get(f"/wm/lyrics?room={name}&videoId={VID}")
    assert status == 200, got
    return got["lyrics"] and [line["text"] for line in got["lyrics"]["lines"]]


def close(server_env, name):
    server_env["server"].close_room(server_env["server"].ROOMS[name], "test")


# ------------------------------------------------------------------ lyrics

def test_lyrics_are_private_to_each_room(server_env):
    a, _, da = open_room(server_env, "lyr-a")
    b, _, db = open_room(server_env, "lyr-b")
    assert a.post("/wm/lyrics/set", staff("lyr-a", da, lrc="[00:01.00]from A"))[0] == 200
    assert lines_of(b, "lyr-b") is None
    assert b.post("/wm/lyrics/set", staff("lyr-b", db, lrc="[00:01.00]from B"))[0] == 200
    assert b.post("/wm/lyrics/delete", staff("lyr-b", db))[0] == 200
    assert lines_of(a, "lyr-a") == ["from A"]


def test_lyrics_return_only_to_the_same_password(server_env):
    host, _, data = open_room(server_env, "lyr-again")
    host.post("/wm/lyrics/set", staff("lyr-again", data, lrc="[00:01.00]prepared"))
    close(server_env, "lyr-again")
    other, status, _ = open_room(server_env, "lyr-again", password="someone-else")
    assert status == 200 and lines_of(other, "lyr-again") is None
    close(server_env, "lyr-again")
    owner, status, _ = open_room(server_env, "lyr-again")
    assert status == 200 and lines_of(owner, "lyr-again") == ["prepared"]


def test_lyrics_storage_is_capped_per_room(server_env, monkeypatch):
    monkeypatch.setattr(server_env["server"], "MAX_ROOM_LYRICS", 1)
    host, _, data = open_room(server_env, "lyr-cap")
    assert host.post("/wm/lyrics/set", staff("lyr-cap", data, lrc="[00:01.00]one"))[0] == 200
    assert host.post("/wm/lyrics/set", staff("lyr-cap", data, lrc="[00:01.00]edited"))[0] == 200
    body = {**staff("lyr-cap", data, lrc="[00:01.00]two"), "videoId": "abcdefghijk"}
    status, got = host.post("/wm/lyrics/set", body)
    assert status == 409 and got["code"] == "lyrics_full"


def test_lyrics_survive_restart_and_old_ones_expire(server_env):
    server = server_env["server"]
    host, _, data = open_room(server_env, "lyr-disk")
    host.post("/wm/lyrics/set", staff("lyr-disk", data, lrc="[00:01.00]kept"))
    server.load_lyrics()
    assert lines_of(host, "lyr-disk") == ["kept"]
    server.LYRICS["gone"] = {"usedAt": 1.0, "videos": {VID: {"videoId": VID}}}
    server.LYRICS[server.ROOMS["lyr-disk"]["lyrics_id"]]["usedAt"] = 1.0
    server.prune_lyrics()
    assert "gone" not in server.LYRICS
    assert lines_of(host, "lyr-disk") == ["kept"]


def test_shared_lyrics_store_is_migrated(server_env):
    server = server_env["server"]
    host, _, data = open_room(server_env, "lyr-old")
    host.post("/wm/lyrics/set", staff("lyr-old", data, lrc="[00:01.00]old"))
    record = server.lyrics_get(server.ROOMS["lyr-old"], VID)
    old = server.LYRICS_FORMAT_V1 + server.rooms_cipher().encrypt(json.dumps({VID: record}).encode())
    server.LYRICS_FILE.write_bytes(old)
    server.load_lyrics()
    assert lines_of(host, "lyr-old") == ["old"]
    assert server.LYRICS_FILE.read_bytes().startswith(server.LYRICS_FORMAT)
    assert server.LYRICS_FILE.with_name("lyrics.json.v1").read_bytes() == old


# ------------------------------------------------------------------- rooms

def test_new_rooms_are_limited_per_address(server_env, monkeypatch):
    monkeypatch.setattr(server_env["server"], "ROOM_CREATE_LIMIT", 2)
    ip = "198.51.100.7"
    assert open_room(server_env, "lim-1", ip=ip)[1] == 200
    assert open_room(server_env, "lim-2", ip=ip)[1] == 200
    _, status, data = open_room(server_env, "lim-3", ip=ip)
    assert status == 429 and data["code"] == "room_rate_limited"
    # A forged first entry does not help; another visitor is unaffected.
    assert open_room(server_env, "lim-3", ip=f"203.0.113.9, {ip}")[1] == 429
    assert open_room(server_env, "lim-3", ip="198.51.100.8")[1] == 200


def test_open_rooms_have_a_ceiling_but_owners_can_return(server_env, monkeypatch):
    server = server_env["server"]
    host, _, _ = open_room(server_env, "cap-mine")
    monkeypatch.setattr(server, "MAX_ROOMS", sum(not r["closed"] for r in server.ROOMS.values()))
    _, status, data = open_room(server_env, "cap-new")
    assert status == 503 and data["code"] == "rooms_full"
    status, _ = host.post("/wm/host/claim", {"room": "cap-mine", "password": "pw-123456", "force": True})
    assert status == 200


@pytest.mark.parametrize("peer,forwarded,expected", [
    ("127.0.0.1", "", ""),
    ("127.0.0.1", "1.2.3.4", "1.2.3.4"),
    ("127.0.0.1", "9.9.9.9, 1.2.3.4", "1.2.3.4"),
    ("127.0.0.1", "junk", ""),
    ("8.8.8.8", "1.2.3.4", "8.8.8.8"),
    ("192.168.1.5", "", "192.168.1.5"),
    ("127.0.0.1", "2001:db8:1:2:3::4", "2001:db8:1:2::/64"),
    ("::ffff:8.8.8.8", "", "8.8.8.8"),
])
def test_visitor_address(server_env, peer, forwarded, expected):
    assert server_env["server"].client_address_key(peer, forwarded) == expected


# ------------------------------------------------------------------ search

def test_repeated_search_is_cached(server_env, host_setup):
    guest = join_guest(server_env, host_setup["room"], host_setup["pin"], "A")
    before = server_env["calls"]["search"]
    for term in ("cache%20me", "CACHE%20%20me", "cache%20me"):
        status, got = guest.get(f"/wm/search?room={host_setup['room']}&q={term}")
        assert status == 200 and got["results"][0]["videoId"] == VID
    assert server_env["calls"]["search"] == before + 1


def test_search_is_limited_per_guest(server_env, host_setup, monkeypatch):
    monkeypatch.setattr(server_env["server"], "SEARCH_LIMIT", 2)
    room = host_setup["room"]
    a = join_guest(server_env, room, host_setup["pin"], "A")
    b = join_guest(server_env, room, host_setup["pin"], "B")
    codes = [a.get(f"/wm/search?room={room}&q=limit-{i}")[0] for i in range(3)]
    assert codes == [200, 200, 429]
    assert b.get(f"/wm/search?room={room}&q=limit-b")[0] == 200


# ------------------------------------------------------------ live updates

def test_live_updates_forbid_compression(server_env, host_setup):
    """A compressing proxy holds back small updates, so the big screen freezes."""
    import http.client
    client = host_setup["client"]
    conn = http.client.HTTPConnection("127.0.0.1", server_env["port"], timeout=5)
    conn.request("GET", f"/wm/events?room={host_setup['room']}&role=host&hostSession={host_setup['session']}",
                 headers={"Cookie": "; ".join(f"{k}={v}" for k, v in client.cookies.items())})
    resp = conn.getresponse()
    assert resp.status == 200
    assert resp.getheader("Content-Encoding") == "identity"
    assert "no-transform" in resp.getheader("Cache-Control")
    conn.close()
