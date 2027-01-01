"""The Channels tab in a real browser: intelligence stats, the channel table, a
controlled availability test, and a playlist comparison. No third-party service
is contacted — the streams are a local mock."""
import json
import os
import subprocess
from pathlib import Path

import pytest

from tests.test_security_web import HAS_PLAYWRIGHT, NODE


@pytest.mark.skipif(not HAS_PLAYWRIGHT, reason="needs node + playwright")
def test_channels_ui(live, serve, hls):
    srv = serve({"/gone.ts": (404, {}, b"")}, folder=hls)
    app = live([f"127.0.0.1:{srv.port}"], channel_test=True)
    c = app.pair()
    for label, files in (("List A", ["s.m3u8", "gone.ts"]), ("List B", ["s.m3u8"])):
        text = "#EXTM3U\n" + "".join(
            f'#EXTINF:-1 tvg-logo="{srv.base}/logo.png" group-title="News",{f}\n'
            f"{srv.base}/{f}\n" for f in files)
        r = c.post("/api/sources/import", data={"label": label, "playlist_text": text})
        assert r.status_code == 200, r.text

    out = subprocess.run(
        [NODE, str(Path(__file__).with_name("channels_check.js")),
         app.base, app.pin(), os.environ.get("UX_SHOTS", "")],
        capture_output=True, text=True, timeout=120)
    assert out.returncode == 0, out.stderr
    res = json.loads(out.stdout)
    assert res["cards"] >= 3                 # intelligence stat tiles shown
    assert res["rows"] >= 1                  # channel table rendered
    assert "Available" in res["statuses"]    # a real media stream verified as available
    assert res["cut"] == [] and res["cutCompare"] == []      # no horizontal overflow
    assert res["download"] == "channels.csv"     # redacted export (no URLs) downloads
    assert "gone.ts" in res["compare"]           # the diff lists the differing channel
    assert res["errors"] == []
