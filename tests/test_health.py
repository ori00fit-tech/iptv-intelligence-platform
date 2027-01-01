"""Tests for the read-only online portal health check (app/net/health.py) and
its gated endpoint. All servers are local mocks; no third-party portal is
contacted."""
import threading
import time
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest

from app.net.health import (ACCESS_DENIED, AUTH_REQUIRED, REACHABLE, SERVICE_ERROR,
                            UNKNOWN, UNREACHABLE, check_url)
from app.net.policy import NetworkPolicy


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
            if body:
                self.wfile.write(body)
        except OSError:
            pass

    def _route(self, method):
        if self.path == "/ok":
            return self._send(200, body=b"hello")
        if self.path == "/auth":
            return self._send(401)
        if self.path == "/denied":
            return self._send(403)
        if self.path == "/err":
            return self._send(500)
        if self.path == "/redir":
            return self._send(302, {"Location": "/ok"})
        if self.path == "/nolocation":
            return self._send(302)
        if self.path == "/loop":
            return self._send(302, {"Location": "/loop"})
        if self.path == "/nohead":
            # Reject HEAD, accept GET — exercises the HEAD->GET fallback.
            return self._send(200 if method == "GET" else 405, body=b"x")
        if self.path == "/slow":
            time.sleep(1.5)
            return self._send(200)
        return self._send(404)

    def do_HEAD(self):
        self._route("HEAD")

    def do_GET(self):
        self._route("GET")


@pytest.fixture()
def server():
    httpd = HTTPServer(("127.0.0.1", 0), _Handler)
    port = httpd.server_address[1]
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    yield port
    httpd.shutdown()
    httpd.server_close()


def _allow(port):
    return NetworkPolicy.from_config(True, [f"127.0.0.1:{port}"])


# --- classification ---

def test_reachable(server):
    r = check_url(f"http://127.0.0.1:{server}/ok", policy=_allow(server))
    assert r.classification == REACHABLE
    assert r.http_status == 200
    assert r.http_reachable is True
    assert r.service_confirmed is False          # a status is never proof
    assert r.dns_ok and r.tcp_ok
    assert r.latency_ms is not None


def test_auth_required(server):
    r = check_url(f"http://127.0.0.1:{server}/auth", policy=_allow(server))
    assert r.classification == AUTH_REQUIRED and r.http_status == 401
    assert r.http_reachable is False


def test_access_denied(server):
    r = check_url(f"http://127.0.0.1:{server}/denied", policy=_allow(server))
    assert r.classification == ACCESS_DENIED and r.http_status == 403


def test_service_error(server):
    r = check_url(f"http://127.0.0.1:{server}/err", policy=_allow(server))
    assert r.classification == SERVICE_ERROR and r.http_status == 500


def test_redirect_followed_and_revalidated(server):
    r = check_url(f"http://127.0.0.1:{server}/redir", policy=_allow(server))
    assert r.classification == REACHABLE and r.http_status == 200
    assert r.redirects                        # one hop recorded
    assert all("127.0.0.1" in h for h in r.redirects)


def test_redirect_without_location_is_unknown(server):
    r = check_url(f"http://127.0.0.1:{server}/nolocation", policy=_allow(server))
    assert r.classification == UNKNOWN


def test_too_many_redirects(server):
    r = check_url(f"http://127.0.0.1:{server}/loop", policy=_allow(server),
                  max_redirects=2)
    assert r.classification == UNKNOWN
    assert "redirect" in r.reason.lower()


def test_head_falls_back_to_get(server):
    r = check_url(f"http://127.0.0.1:{server}/nohead", policy=_allow(server))
    assert r.classification == REACHABLE and r.http_status == 200


def test_timeout(server):
    r = check_url(f"http://127.0.0.1:{server}/slow", policy=_allow(server), timeout=0.4)
    assert r.classification == UNREACHABLE
    assert "timed out" in r.reason.lower()


def test_connection_refused_is_unreachable():
    # Port 9 (discard) is in the allowlist but nothing listens on this host.
    r = check_url("http://127.0.0.1:9/x", policy=NetworkPolicy.from_config(True, ["127.0.0.1:9"]))
    assert r.classification == UNREACHABLE


def test_tls_verification_failure(serve, cert):
    srv = serve(routes={"/ok": (200, {}, b"hi")}, cert=cert)   # self-signed
    r = check_url(f"{srv.base}/ok", policy=_allow(srv.port))
    assert r.classification == UNREACHABLE
    assert r.tls_ok is False
    assert "tls" in r.reason.lower() or "cert" in r.reason.lower()


# --- SSRF gate reused ---

def test_loopback_blocked_by_default(server):
    r = check_url(f"http://127.0.0.1:{server}/ok")        # default policy blocks loopback
    assert r.classification == ACCESS_DENIED
    assert "blocked" in r.reason.lower()


def test_metadata_endpoint_blocked():
    r = check_url("http://169.254.169.254/latest/meta-data/")
    assert r.classification == ACCESS_DENIED


def test_redirect_to_internal_is_blocked(server):
    """A redirect attack: a reachable host bounces to the cloud metadata IP. The
    next hop must be revalidated and refused, never followed."""
    class _Evil(_Handler):
        def _route(self, method):
            return self._send(302, {"Location": "http://169.254.169.254/latest/"})
    httpd = HTTPServer(("127.0.0.1", 0), _Evil)
    port = httpd.server_address[1]
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    try:
        r = check_url(f"http://127.0.0.1:{port}/evil",
                      policy=NetworkPolicy.from_config(True, [f"127.0.0.1:{port}"]))
        assert r.classification == ACCESS_DENIED
        assert "blocked" in r.reason.lower()
    finally:
        httpd.shutdown()
        httpd.server_close()


def test_invalid_scheme_is_unknown():
    r = check_url("ftp://example.test/x")
    assert r.classification == UNKNOWN and "invalid" in r.reason.lower()


def test_result_is_masked(server):
    r = check_url(f"http://user:secret@127.0.0.1:{server}/ok?token=abc123",
                  policy=_allow(server))
    blob = str(r.to_dict())
    assert "secret" not in blob and "token" not in blob and "abc123" not in blob


# --- endpoint gate ---

def test_endpoint_disabled_by_default(client):
    r = client.post("/api/portal/health", data={"url": "http://example.test/"})
    assert r.status_code == 503
    assert "disabled" in r.json()["detail"].lower()


def test_online_status_endpoint(client):
    r = client.get("/api/online")
    assert r.status_code == 200 and r.json()["enabled"] is False


def test_endpoint_enabled(client, server, monkeypatch):
    from app import main
    monkeypatch.setattr(main.cfg.online, "enabled", True)
    monkeypatch.setattr(main.cfg, "network", _allow(server))
    r = client.post("/api/portal/health", data={"url": f"http://127.0.0.1:{server}/ok"})
    assert r.status_code == 200
    body = r.json()
    assert body["classification"] == REACHABLE and body["http_status"] == 200
    assert body["service_confirmed"] is False


# --- batch check ---

def _enable(main, server, monkeypatch, **online):
    monkeypatch.setattr(main.cfg.online, "enabled", True)
    monkeypatch.setattr(main.cfg, "network", _allow(server))
    for k, v in online.items():
        monkeypatch.setattr(main.cfg.online, k, v)


def test_batch_mixed(client, server, monkeypatch):
    from app import main
    _enable(main, server, monkeypatch)
    base = f"http://127.0.0.1:{server}"
    urls = f"{base}/ok\n{base}/auth\n{base}/denied"
    r = client.post("/api/portal/health/batch", data={"urls": urls})
    assert r.status_code == 200
    d = r.json()
    assert d["total"] == 3
    assert d["counts"][REACHABLE] == 1 and d["counts"][AUTH_REQUIRED] == 1
    assert d["counts"][ACCESS_DENIED] == 1


def test_batch_deduplicates(client, server, monkeypatch):
    from app import main
    _enable(main, server, monkeypatch)
    u = f"http://127.0.0.1:{server}/ok"
    r = client.post("/api/portal/health/batch", data={"urls": f"{u}\n{u}\n  \n{u}"})
    assert r.json()["total"] == 1                # duplicates and blanks dropped


def test_batch_cap(client, server, monkeypatch):
    from app import main
    _enable(main, server, monkeypatch, max_urls=1)
    base = f"http://127.0.0.1:{server}"
    r = client.post("/api/portal/health/batch", data={"urls": f"{base}/ok\n{base}/auth"})
    assert r.status_code == 400 and "limit" in r.json()["detail"].lower()


def test_batch_empty_is_rejected(client, server, monkeypatch):
    from app import main
    _enable(main, server, monkeypatch)
    r = client.post("/api/portal/health/batch", data={"urls": "   \n  \n"})
    assert r.status_code == 400


def test_batch_disabled_by_default(client):
    r = client.post("/api/portal/health/batch", data={"urls": "http://example.test/"})
    assert r.status_code == 503


def test_batch_masks_every_result(client, server, monkeypatch):
    from app import main
    _enable(main, server, monkeypatch)
    u = f"http://user:secret@127.0.0.1:{server}/ok?token=abc123"
    r = client.post("/api/portal/health/batch", data={"urls": u})
    assert "secret" not in r.text and "token" not in r.text and "abc123" not in r.text
