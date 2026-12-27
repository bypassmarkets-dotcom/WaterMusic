"""The real server with YouTube lookups replaced, for tests/browser/run.sh."""
import os
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
work = Path(tempfile.mkdtemp(prefix="wm-browser-"))
os.environ["XDG_STATE_HOME"] = str(work)
import server  # noqa: E402

server.ROOMS_FILE = work / "rooms.json"
server.LYRICS_FILE = work / "lyrics.json"
server.video_age_ratings = lambda ids, **kw: {}


def song(video_id, title):
    thumb = f"https://i.ytimg.com/vi/{video_id}/hqdefault.jpg"
    return {"videoId": video_id, "title": title, "author": "Tester", "album": "",
            "duration": 212, "art": thumb, "thumb": thumb}


server.yt_search = lambda term, limit=12: [song("aaaaaaaaaaa", "Song One"), song("bbbbbbbbbbb", "Song Two")]
server.main()
