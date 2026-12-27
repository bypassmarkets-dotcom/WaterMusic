"""Integration test harness.

Runs the real ``server.py`` Handler in-process on an ephemeral port with
network-dependent YouTube helpers stubbed out, and an isolated encrypted
state directory (temporary XDG_STATE_HOME, temporary rooms/lyrics files).
"""

import http.client
import importlib
import json
import os
import sys
import tempfile
import threading
from http.server import ThreadingHTTPServer
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


class Client:
    """Minimal HTTP client with a manual cookie jar (Secure cookies are sent
    like an HTTPS browser would: the tests are the TLS terminator)."""

    def __init__(self, host, port):
        self.host = host
        self.port = port
        self.cookies = {}
        self.last_headers = {}

    def request(self, method, path, body=None, headers=None, raw_body=None, content_type="application/json"):
        conn = http.client.HTTPConnection(self.host, self.port, timeout=15)
        hdrs = dict(headers or {})
        data = None
        if raw_body is not None:
            data = raw_body
            hdrs.setdefault("Content-Type", content_type)
        elif body is not None:
            data = json.dumps(body).encode("utf-8")
            hdrs.setdefault("Content-Type", "application/json")
        if self.cookies:
            hdrs["Cookie"] = "; ".join(f"{k}={v}" for k, v in self.cookies.items())
        conn.request(method, path, body=data, headers=hdrs)
        resp = conn.getresponse()
        raw = resp.read()
        self.last_headers = dict(resp.getheaders())
        for k, v in resp.getheaders():
            if k.lower() == "set-cookie":
                pair = v.split(";", 1)[0]
                name, _, val = pair.partition("=")
                if val:
                    self.cookies[name] = val
                else:
                    self.cookies.pop(name, None)
        conn.close()
        try:
            payload = json.loads(raw.decode("utf-8")) if raw else None
        except (ValueError, UnicodeDecodeError):
            payload = raw
        return resp.status, payload

    def get(self, path, headers=None):
        return self.request("GET", path, headers=headers)

    def post(self, path, body=None, headers=None):
        return self.request("POST", path, body=body, headers=headers)


@pytest.fixture(scope="session")
def server_env():
    state_dir = tempfile.mkdtemp(prefix="wm-state-")
    work_dir = Path(tempfile.mkdtemp(prefix="wm-work-"))
    os.environ["XDG_STATE_HOME"] = state_dir
    os.environ["WATERMUSIC_PORT"] = "18080"
    os.environ["WATERMUSIC_PUBLIC_URL"] = "http://localhost:18080"
    os.environ.pop("WATERMUSIC_YOUTUBE_API_KEY", None)
    sys.modules.pop("server", None)
    server = importlib.import_module("server")
    server.ROOMS_FILE = work_dir / "rooms.json"
    server.LYRICS_FILE = work_dir / "lyrics.json"
    # No YouTube network in tests: metadata and age checks are stubbed.
    server.video_age_ratings = lambda video_ids, **kw: {}
    calls = {"search": 0}

    def fake_search(term, limit=12):
        calls["search"] += 1
        return [{
            "videoId": "dQw4w9WgXcQ",
            "title": "Test Video",
            "author": "Tester",
            "album": "",
            "duration": 212,
            "art": "https://i.ytimg.com/vi/dQw4w9WgXcQ/hqdefault.jpg",
            "thumb": "https://i.ytimg.com/vi/dQw4w9WgXcQ/hqdefault.jpg",
        }]

    server.yt_search = fake_search
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
    port = httpd.server_address[1]
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    env = {"server": server, "port": port, "calls": calls, "work_dir": work_dir, "state_dir": state_dir}
    yield env
    httpd.shutdown()
    httpd.server_close()


@pytest.fixture()
def base(server_env):
    return f"http://127.0.0.1:{server_env['port']}"


@pytest.fixture()
def client(server_env):
    return Client("127.0.0.1", server_env["port"])


@pytest.fixture()
def room_name(request):
    """A unique room name per test (rooms live in a shared global map)."""
    return "testroom-" + request.node.name[:40].replace("_", "-")


@pytest.fixture()
def host_setup(server_env, base, room_name):
    """Create a room as Host and return (host_client, hostSession, pin, qr)."""
    host = Client("127.0.0.1", server_env["port"])
    status, data = host.post("/wm/host/claim", {"room": room_name, "password": "pw-123456"})
    assert status == 200, data
    session = data["hostSession"]
    status, inv = host.post("/wm/host/invite", {"room": room_name, "hostSession": session})
    assert status == 200, inv
    return {"client": host, "room": room_name, "session": session, "pin": inv["pin"], "qr": inv["qr"],
            "password": "pw-123456"}


def join_guest(server_env, room, pin, nickname, avatar=None):
    guest = Client("127.0.0.1", server_env["port"])
    body = {"room": room, "nickname": nickname, "pin": pin}
    if avatar:
        body["avatar"] = avatar
    status, data = guest.post("/wm/guest/join", body)
    assert status == 200, data
    return guest
