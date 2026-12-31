"""Tests for the SSRF-hardened fetcher."""
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest

from app.net.safe_fetch import (fetch_text, safe_url_for_log, _validate_destination,
                                _ip_is_blocked, SSRFError, FetchError)
from app.net.policy import NetworkPolicy


# --- pure validator checks (the core SSRF logic) ---

def test_blocked_ip_ranges():
    assert _ip_is_blocked("127.0.0.1")        # loopback
    assert _ip_is_blocked("10.0.0.1")         # private
    assert _ip_is_blocked("192.168.1.5")      # private
    assert _ip_is_blocked("169.254.169.254")  # link-local (cloud metadata!)
    assert _ip_is_blocked("::1")              # ipv6 loopback
    assert _ip_is_blocked("::ffff:10.0.0.1")  # ipv4-mapped private
    assert not _ip_is_blocked("8.8.8.8")      # public


def test_scheme_rejected():
    with pytest.raises(SSRFError):
        _validate_destination("ftp://example.com/list.m3u")
    with pytest.raises(SSRFError):
        _validate_destination("file:///etc/passwd")


def test_literal_private_host_blocked():
    with pytest.raises(SSRFError):
        _validate_destination("http://127.0.0.1:8000/x.m3u")
    with pytest.raises(SSRFError):
        _validate_destination("http://169.254.169.254/latest/meta-data/")


def test_safe_url_for_log_strips_credentials_and_query():
    logged = safe_url_for_log("https://user:secret@host.tv/list.m3u?token=abc123")
    assert "secret" not in logged
    assert "token" not in logged
    assert logged == "https://host.tv/***"   # the path can hold credentials too


# --- happy path + size cap + redirect handling against a loopback server ---

class _Handler(BaseHTTPRequestHandler):
    playlist = b"#EXTM3U\n#EXTINF:-1,Test\nhttp://example.test/s.m3u8\n"

    def log_message(self, *a):  # silence
        pass

    def handle_one_request(self):
        try:
            super().handle_one_request()
        except (BrokenPipeError, ConnectionResetError):
            pass  # client aborted (expected in the size-cap test)

    def do_GET(self):
        try:
            self._do_get()
        except (BrokenPipeError, ConnectionResetError):
            pass

    def _do_get(self):
        if self.path == "/redir":
            self.send_response(302)
            self.send_header("Location", "/list.m3u")
            self.end_headers()
        elif self.path == "/big":
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b"x" * (2 * 1024 * 1024))
        else:
            self.send_response(200)
            self.send_header("Content-Type", "application/x-mpegurl")
            self.end_headers()
            self.wfile.write(self.playlist)


@pytest.fixture()
def server():
    httpd = HTTPServer(("127.0.0.1", 0), _Handler)
    port = httpd.server_address[1]
    t = threading.Thread(target=httpd.serve_forever, daemon=True)
    t.start()
    yield port
    httpd.shutdown()


def _only(port):
    return NetworkPolicy.from_config(True, [f"127.0.0.1:{port}"])


def test_fetch_happy_path(server):
    text = fetch_text(f"http://127.0.0.1:{server}/list.m3u", policy=_only(server))
    assert text.startswith("#EXTM3U")
    assert "example.test" in text


def test_fetch_redirect_followed_and_revalidated(server):
    text = fetch_text(f"http://127.0.0.1:{server}/redir", policy=_only(server))
    assert "#EXTM3U" in text


def test_fetch_size_cap(server):
    with pytest.raises(FetchError):
        fetch_text(f"http://127.0.0.1:{server}/big",
                   max_bytes=1024, policy=_only(server))


def test_fetch_blocks_loopback_by_default(server):
    with pytest.raises(SSRFError):
        fetch_text(f"http://127.0.0.1:{server}/list.m3u")
