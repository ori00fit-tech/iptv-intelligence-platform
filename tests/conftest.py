"""Shared fixtures. Tests use a temporary config and database, never data/."""
import os
import re
import socket
import ssl
import subprocess
import sys
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import httpx
import pytest
import yaml

ROOT = Path(__file__).resolve().parent.parent


def pytest_sessionfinish(session):
    """CI sets this so that a missing tool fails the run instead of hiding tests."""
    reporter = session.config.pluginmanager.get_plugin("terminalreporter")
    if os.environ.get("REQUIRE_ALL_TESTS") and reporter.stats.get("skipped"):
        reporter.write_line("\nTests were skipped, but REQUIRE_ALL_TESTS is set.", red=True)
        session.exitstatus = 1


def write_config(folder: Path, port: int = 8000, allow: list[str] | None = None,
                 server: dict | None = None, online: bool = False,
                 channel_test: bool = False) -> Path:
    raw = yaml.safe_load((ROOT / "config.yaml").read_text(encoding="utf-8"))
    raw["server"].update(host="127.0.0.1", port=port, **(server or {}))
    raw["database"]["path"] = str(folder / "test.db")
    raw["logging"]["file"] = str(folder / "test.log")
    raw["benchmark"].update(sample_seconds=2, timeout_seconds=8, repeats=1)
    raw["security"]["key_file"] = str(folder / "keys" / "secret.key")
    raw.setdefault("online", {})["enabled"] = bool(online)
    raw.setdefault("channel_test", {})["enabled"] = bool(channel_test)
    raw["network"] = {"allow_private_targets": bool(allow),
                      "allowed_private_targets": allow or []}
    path = folder / "config.yaml"
    path.write_text(yaml.safe_dump(raw), encoding="utf-8")
    return path


# app.main builds its database at import time, so this must be set first.
_tmp = tempfile.TemporaryDirectory(prefix="iptv-tests-")
os.environ["IPTV_INTELLIGENCE_CONFIG"] = str(write_config(Path(_tmp.name)))


class RecordingServer:
    """Local HTTP server that records each requested path."""
    def __init__(self, routes=None, folder: Path | None = None, cert: Path | None = None):
        self.hits: list[str] = []
        self.routes = routes or {}
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_GET(self):
                outer.hits.append(self.path)
                route = outer.routes.get(self.path, (None, {}, b""))
                if callable(route):
                    try:
                        return route(self)
                    except OSError:
                        return
                status, headers, body = route
                if status is None and folder and (folder / Path(self.path).name).is_file():
                    status, body = 200, (folder / Path(self.path).name).read_bytes()
                if status is None:
                    status, body = 200, b"INTERNAL-SECRET"
                try:
                    self.send_response(status)
                    for k, v in headers.items():
                        self.send_header(k, v)
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                except OSError:
                    pass

        self._httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.port = self._httpd.server_address[1]
        self.base = f"{'https' if cert else 'http'}://127.0.0.1:{self.port}"
        if cert:
            ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            ctx.load_cert_chain(cert)
            self._httpd.socket = ctx.wrap_socket(self._httpd.socket, server_side=True,
                                                 do_handshake_on_connect=False)
        threading.Thread(target=self._httpd.serve_forever,
                         kwargs={"poll_interval": 0.02}, daemon=True).start()

    def close(self):
        self._httpd.shutdown()
        self._httpd.server_close()


@pytest.fixture()
def cert(tmp_path) -> Path:
    """A self-signed certificate and its key in one file."""
    path = tmp_path / "cert.pem"
    subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "2",
                    "-subj", "/CN=127.0.0.1", "-keyout", "k.pem", "-out", "c.pem"],
                   cwd=tmp_path, check=True, capture_output=True)
    path.write_bytes((tmp_path / "k.pem").read_bytes() + (tmp_path / "c.pem").read_bytes())
    return path


@pytest.fixture()
def serve():
    servers = []

    def make(routes=None, folder=None, cert=None):
        servers.append(RecordingServer(routes, folder, cert))
        return servers[-1]
    yield make
    for s in servers:
        s.close()


@pytest.fixture(scope="session")
def hls(tmp_path_factory) -> Path:
    """A real 6-second HLS stream (s.m3u8 + segments) and a local clip.mp4."""
    d = tmp_path_factory.mktemp("hls")
    src = ["-f", "lavfi", "-i", "testsrc2=size=320x240:rate=25", "-f", "lavfi", "-i",
           "sine", "-t", "6", "-c:v", "libx264", "-preset", "ultrafast", "-g", "50",
           "-c:a", "aac"]
    subprocess.run(["ffmpeg", "-v", "error", *src, "-f", "hls", "-hls_time", "2",
                    "-hls_list_size", "0", "s.m3u8"], cwd=d, check=True, timeout=60)
    subprocess.run(["ffmpeg", "-v", "error", *src, "clip.mp4"], cwd=d, check=True, timeout=60)
    return d


@pytest.fixture()
def client():
    """In-process client for a paired device."""
    from fastapi.testclient import TestClient
    from app.main import app, auth
    # The "with" keeps one event loop for all requests. Without it each request
    # gets its own loop, and closing that loop kills the benchmark it started.
    with TestClient(app, base_url="http://127.0.0.1:8000") as c:
        r = c.post("/api/auth/login", json={"pin": auth.current_pin, "device_name": "pytest"})
        assert r.status_code == 200
        yield c


class LiveApp:
    """The real application, started with run.py in its own process."""
    def __init__(self, folder: Path, allow: list[str], server: dict | None = None,
                 online: bool = False, channel_test: bool = False):
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            self.port = s.getsockname()[1]
        self.folder = folder
        self.base = f"{'https' if server else 'http'}://127.0.0.1:{self.port}"
        env = {**os.environ, "PYTHONIOENCODING": "utf-8",
               "IPTV_INTELLIGENCE_CONFIG":
                   str(write_config(folder, self.port, allow, server, online, channel_test))}
        self.lines: list[str] = []
        self._proc = subprocess.Popen(
            [sys.executable, str(ROOT / "run.py")], cwd=folder, env=env, text=True,
            encoding="utf-8", stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        threading.Thread(target=self._read, daemon=True).start()
        self._wait(lambda: any("Uvicorn running" in ln for ln in self.lines))

    def _read(self):
        for line in self._proc.stdout:
            self.lines.append(line)

    def _wait(self, cond, seconds=20):
        end = time.time() + seconds
        while not cond():
            if time.time() > end:
                raise AssertionError("live app: " + "".join(self.lines))
            time.sleep(0.05)

    @property
    def output(self) -> str:
        return "".join(self.lines)

    @property
    def pid(self) -> int:
        return self._proc.pid

    def pin(self) -> str:
        return "".join(re.findall(r"PIN .*?: (\d{4}) (\d{4})", self.output)[-1])

    def pair(self, name="phone") -> httpx.Client:
        before = self.pin()
        c = httpx.Client(base_url=self.base, trust_env=False, timeout=60, verify=False)
        r = c.post("/api/auth/login", json={"pin": before, "device_name": name})
        assert r.status_code == 200, r.text
        self._wait(lambda: self.pin() != before)
        return c

    def close(self):
        self._proc.terminate()
        self._proc.wait(10)


@pytest.fixture()
def live(tmp_path):
    apps = []

    def start(allow=(), server=None, online=False, channel_test=False):
        apps.append(LiveApp(tmp_path, list(allow), server, online, channel_test))
        return apps[-1]
    yield start
    for a in apps:
        a.close()
