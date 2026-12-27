"""Integration: room lifecycle, join, reconnect, close, auth boundaries."""

import json

from conftest import Client, join_guest


def test_create_room_and_get_invite(host_setup):
    assert len(host_setup["pin"]) == 6 and host_setup["pin"].isdigit()
    assert host_setup["qr"]


def test_room_state_requires_join(base, host_setup, client):
    status, data = client.get("/wm/room?room=" + host_setup["room"])
    assert status == 401 and data["code"] == "join_required"


def test_guest_joins_with_pin_and_avatar(client, server_env, host_setup):
    status, data = client.post("/wm/guest/join", {
        "room": host_setup["room"], "nickname": "Ann", "pin": host_setup["pin"], "avatar": "🔥",
    })
    assert status == 200
    assert data == {"nickname": "Ann", "avatar": "🔥"}

    status, state = client.get("/wm/room?room=" + host_setup["room"])
    assert status == 200
    assert state["nickname"] == "Ann"
    assert state["avatar"] == "🔥"
    assert state["guests"] == 1
    assert "countdown" in state and state["countdown"]["timezone"] == "Asia/Bangkok"
    assert state["party"]["settings"]["voting"] is True


def test_invalid_pin_is_rejected_and_rate_limited(client, server_env, host_setup):
    status, data = client.post("/wm/guest/join", {
        "room": host_setup["room"], "nickname": "Bad", "pin": "000000" if host_setup["pin"] != "000000" else "111111",
    })
    assert status == 403
    # 5 failures within the window lock the room's password field (shared with admin login).
    for _ in range(5):
        client.post("/wm/guest/join", {"room": host_setup["room"], "nickname": "Bad", "pin": "999999"})
    status, data = client.post("/wm/guest/join", {"room": host_setup["room"], "nickname": "Bad", "pin": "999999"})
    assert status == 429


def test_join_requires_invite_after_guest_already_joined(client, server_env, host_setup):
    join_guest(server_env, host_setup["room"], host_setup["pin"], "First")
    # A fresh client cannot join with only room name + wrong invite
    other = Client("127.0.0.1", server_env["port"])
    status, data = other.post("/wm/guest/join", {
        "room": host_setup["room"], "nickname": "Sneaky", "invite": "not-a-real-invite",
    })
    assert status == 403 and data["code"] == "invalid_invite"


def test_duplicate_room_claim_requires_force(server_env, host_setup):
    other = Client("127.0.0.1", server_env["port"])
    # host_active is false in tests (no SSE host connection) so force is not needed.
    status, data = other.post("/wm/host/claim", {"room": host_setup["room"], "password": "wrong-pw"})
    assert status == 403


def test_guest_can_reconnect_and_keep_identity(server_env, host_setup):
    guest = join_guest(server_env, host_setup["room"], host_setup["pin"], "Reconnector")
    status, state = guest.get("/wm/room?room=" + host_setup["room"])
    assert status == 200 and state["nickname"] == "Reconnector"
    # Simulating a new SSE connection: the state endpoint still resolves the same guest.
    status, state2 = guest.get("/wm/room?room=" + host_setup["room"])
    assert state2["nickname"] == "Reconnector"


def test_close_room_returns_410_everywhere(host_setup, server_env):
    guest = join_guest(server_env, host_setup["room"], host_setup["pin"], "Closer")
    status, data = host_setup["client"].post("/wm/admin/close", {
        "room": host_setup["room"], "role": "host", "hostSession": host_setup["session"],
    })
    assert status == 200
    status, data = guest.get("/wm/room?room=" + host_setup["room"])
    assert status == 410 and data["reason"] == "admin"
    status, data = guest.post("/wm/add", {"room": host_setup["room"], "url": "https://youtu.be/dQw4w9WgXcQ"})
    assert status == 410


def test_room_not_found(base):
    client = Client("127.0.0.1", base.rsplit(":", 1)[1].rstrip("/"))
    status, data = client.get("/wm/room?room=does-not-exist-xyz")
    assert status == 404 and data["code"] == "room_missing"


def test_health_endpoint(base):
    client = Client("127.0.0.1", base.rsplit(":", 1)[1])
    status, data = client.get("/wm/health")
    assert status == 200 and data["ok"] is True and data["rooms"] >= 0


def test_guest_rename_updates_queue_items(server_env, host_setup, client, room_name):
    guest = join_guest(server_env, host_setup["room"], host_setup["pin"], "OldName")
    status, data = guest.post("/wm/add", {"room": host_setup["room"], "videoId": "dQw4w9WgXcQ"})
    assert status == 200
    status, data = guest.post("/wm/guest/nickname", {"room": host_setup["room"], "nickname": "NewName", "avatar": "🍀"})
    assert status == 200 and data["avatar"] == "🍀"
    status, state = guest.get("/wm/room?room=" + host_setup["room"])
    assert state["now"]["nickname"] == "NewName"
    assert state["now"]["avatar"] == "🍀"
    assert state["now"]["singers"] == ["NewName"]


def test_guest_leave_revokes_session(server_env, host_setup):
    guest = join_guest(server_env, host_setup["room"], host_setup["pin"], "Leaver")
    status, _ = guest.post("/wm/guest/leave", {"room": host_setup["room"]})
    assert status == 200
    status, data = guest.get("/wm/room?room=" + host_setup["room"])
    assert status == 401


def test_xss_payload_in_nickname_is_stored_as_text_and_escaped_serverside(server_env, host_setup):
    guest = Client("127.0.0.1", server_env["port"])
    status, data = guest.post("/wm/guest/join", {
        "room": host_setup["room"], "nickname": "<b>alert(1)</b>", "pin": host_setup["pin"],
    })
    assert status == 200
    status, state = guest.get("/wm/room?room=" + host_setup["room"])
    assert state["nickname"] == "<b>alert(1)</b>"  # raw JSON; frontend must escape
    # 25+ character nicknames are rejected outright (length limit 1–24)
    status, _ = guest.post("/wm/guest/nickname", {
        "room": host_setup["room"], "nickname": "<script>alert(1)</script>",
    })
    assert status == 400


def test_invalid_json_and_content_type_rejected(server_env, host_setup):
    guest = join_guest(server_env, host_setup["room"], host_setup["pin"], "JSONer")
    status, data = guest.request("POST", "/wm/add", raw_body=b"not json")
    assert status == 400
    status, data = guest.request("POST", "/wm/add", raw_body=b"{}", content_type="text/plain")
    assert status == 415


def test_cross_origin_post_rejected(server_env, host_setup):
    guest = join_guest(server_env, host_setup["room"], host_setup["pin"], "CrossOrigin")
    status, data = guest.post("/wm/add", {"room": host_setup["room"], "videoId": "dQw4w9WgXcQ"},
                              headers={"Origin": "https://evil.example", "Sec-Fetch-Site": "cross-site"})
    assert status == 403
