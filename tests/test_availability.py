"""Tests for the controlled channel-availability engine (app/analysis/availability.py).

All servers are local mocks and all media is synthetic (generated with ffmpeg at
test time). No third-party stream or portal is contacted.
"""
import asyncio
import shutil
import subprocess
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from app.analysis.availability import Availability, check_availability, ffprobe_available
from app.net.policy import NetworkPolicy

pytestmark = pytest.mark.filterwarnings("ignore")

_HAVE_FFPROBE = ffprobe_available()


def _make_ts() -> bytes:
    """A ~1s MPEG-TS clip with built-in codecs (mpeg2video + mp2), or b'' if
    ffmpeg cannot produce one here."""
    if not shutil.which("ffmpeg"):
        return b""
    try:
        out = subprocess.run(
            ["ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error",
             "-f", "lavfi", "-i", "testsrc=duration=1:size=128x72:rate=10",
             "-f", "lavfi", "-i", "sine=duration=1:frequency=440",
             "-c:v", "mpeg2video", "-c:a", "mp2", "-t", "1", "-f", "mpegts", "pipe:1"],
            capture_output=True, timeout=30)
        return out.stdout if out.returncode == 0 else b""
    except (OSError, subprocess.SubprocessError):
        return b""


_TS = _make_ts()
_HAVE_MEDIA = _HAVE_FFPROBE and bool(_TS)


class _Handler(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def _send(self, status, headers=None, body=b""):
        try:
            self.send_response(status)
            for k, v in (headers or {}).items():
                self.send_header(k, v)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            if body and self.command != "HEAD":
                self.wfile.write(body)
        except OSError:
            pass

    def _route(self):
        if self.path == "/ok.ts":
            return self._send(200, {"Content-Type": "video/mp2t"}, _TS)
        if self.path == "/page":                       # 200 but not media
            return self._send(200, {"Content-Type": "text/html"}, b"<html>no video</html>")
        if self.path == "/auth":
            return self._send(401)
        if self.path == "/denied":
            return self._send(403)
        if self.path == "/err":
            return self._send(500)
        return self._send(404)

    def do_HEAD(self):
        self._route()

    def do_GET(self):
        self._route()


@pytest.fixture()
def server():
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    port = httpd.server_address[1]
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    yield port
    httpd.shutdown()
    httpd.server_close()


def _allow(port):
    return NetworkPolicy.from_config(True, [f"127.0.0.1:{port}"])


def _run(url, **kw):
    return asyncio.run(check_availability(url, **kw))


# --- HTTP-only classification (no media verification) ---

def test_auth_required_401(server):
    r = _run(f"http://127.0.0.1:{server}/auth", policy=_allow(server), verify_media=False)
    assert r.status == Availability.AUTH_REQUIRED.value


def test_access_denied_is_auth_required(server):
    r = _run(f"http://127.0.0.1:{server}/denied", policy=_allow(server), verify_media=False)
    assert r.status == Availability.AUTH_REQUIRED.value


def test_server_error_unavailable(server):
    r = _run(f"http://127.0.0.1:{server}/err", policy=_allow(server), verify_media=False)
    assert r.status == Availability.UNAVAILABLE.value


def test_connection_refused_unavailable():
    # Nothing listening on this port -> connection refused.
    r = _run("http://127.0.0.1:9", policy=NetworkPolicy.from_config(True, ["127.0.0.1:9"]),
             verify_media=False, http_timeout=2)
    assert r.status == Availability.UNAVAILABLE.value


def test_http_200_alone_is_unknown(server):
    """An HTTP success without media verification is never AVAILABLE."""
    r = _run(f"http://127.0.0.1:{server}/ok.ts", policy=_allow(server), verify_media=False)
    assert r.status == Availability.UNKNOWN.value
    assert r.media_verified is False


def test_policy_block_is_unknown_not_unavailable(server):
    """A URL our own SSRF policy blocks is 'not tested', not a stream failure."""
    r = _run(f"http://127.0.0.1:{server}/ok.ts", policy=NetworkPolicy(), verify_media=False)
    assert r.status == Availability.UNKNOWN.value
    assert "not tested" in r.reason.lower()


def test_invalid_url_is_unknown():
    r = _run("not-a-url", verify_media=False)
    assert r.status == Availability.UNKNOWN.value


def test_result_url_is_redacted(server):
    r = _run(f"http://user:secret@127.0.0.1:{server}/ok.ts?token=abc123",
             policy=_allow(server), verify_media=False)
    blob = str(r.to_dict())
    assert "secret" not in blob and "abc123" not in blob and "token" not in blob


# --- media verification (needs ffprobe + a generated clip) ---

@pytest.mark.skipif(not _HAVE_MEDIA, reason="ffmpeg/ffprobe not available to make media")
def test_valid_media_is_available(server):
    r = _run(f"http://127.0.0.1:{server}/ok.ts", policy=_allow(server), verify_media=True)
    assert r.status == Availability.AVAILABLE.value
    assert r.media_verified is True
    assert r.video_codec is not None


@pytest.mark.skipif(not _HAVE_MEDIA, reason="ffmpeg/ffprobe not available to make media")
def test_reachable_but_not_media_is_unavailable(server):
    r = _run(f"http://127.0.0.1:{server}/page", policy=_allow(server), verify_media=True)
    assert r.status == Availability.UNAVAILABLE.value
    assert r.media_verified is False


@pytest.mark.skipif(not _HAVE_FFPROBE, reason="ffprobe not installed")
def test_auth_still_auth_with_media_on(server):
    r = _run(f"http://127.0.0.1:{server}/auth", policy=_allow(server), verify_media=True)
    assert r.status == Availability.AUTH_REQUIRED.value


def test_retry_only_on_inconclusive(server):
    """A definite result (auth) is not retried; attempts stays 1."""
    r = _run(f"http://127.0.0.1:{server}/auth", policy=_allow(server),
             verify_media=False, retries=2)
    assert r.attempts == 1
