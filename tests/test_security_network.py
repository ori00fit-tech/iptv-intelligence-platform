"""Regression tests: SSRF, DNS rebinding, local file access, FFmpeg abuse.
Each block test has a positive control so it cannot pass by breaking everything."""
import asyncio
import socket
import subprocess
import time

import pytest

import app.analysis.probe as probe_module
from app.analysis.benchmark import JobControl, benchmark_stream
from app.config import BenchmarkConfig, load_config
from app.models import Channel, TestStatus
from app.net.policy import (FetchError, NetworkPolicy, SSRFError, ip_is_blocked,
                            resolve_checked)
from app.net.safe_fetch import fetch_text

CFG = BenchmarkConfig(sample_seconds=2, timeout_seconds=8, repeats=1)


def allow(*servers):
    return NetworkPolicy.from_config(True, [f"127.0.0.1:{s.port}" for s in servers])


def probe(url, policy=NetworkPolicy()):
    async def emit(_):
        pass
    return asyncio.run(benchmark_stream(
        [Channel(name="c", url=url)], CFG, JobControl(), emit, policy=policy))[0]


# --- address policy ---

@pytest.mark.parametrize("ip", [
    "100.64.0.1", "10.0.0.1", "192.168.1.1", "169.254.169.254", "0.0.0.0", "224.0.0.1",
    "fd00::1", "fe80::1%eth0", "::ffff:127.0.0.1", "::7f00:1", "64:ff9b::a00:1",
    "2002:a00:1::1", "2001:0:a00:1::1", "not-an-ip"])
def test_internal_addresses_blocked(ip):
    assert ip_is_blocked(ip)


@pytest.mark.parametrize("ip", ["8.8.8.8", "2606:4700:4700::1111"])
def test_public_addresses_allowed(ip):
    assert not ip_is_blocked(ip)


@pytest.mark.parametrize("host", ["2130706433", "0x7f.1", "127.1", "localhost"])
def test_alternative_loopback_spellings_blocked(host):
    with pytest.raises((SSRFError, FetchError)):
        resolve_checked(host, 80, NetworkPolicy())


@pytest.mark.parametrize("target", [
    "192.168.1.0/24:80", "192.168.1.5", "nas.local:80", "169.254.169.254:80",
    "0.0.0.0:80", "192.168.1.5:99999"])
def test_allowlist_accepts_exact_ip_and_port_only(target):
    with pytest.raises(ValueError):
        NetworkPolicy.from_config(True, [target])


def test_allowlist_is_exact_and_needs_the_switch():
    p = NetworkPolicy.from_config(True, ["192.168.1.50:8080"])
    assert p.permits("192.168.1.50", 8080)
    assert not p.permits("192.168.1.50", 80)
    assert not p.permits("192.168.1.51", 8080)
    assert not NetworkPolicy.from_config(False, ["192.168.1.50:8080"]).permits("192.168.1.50", 8080)


def test_shipped_config_blocks_private_networks():
    cfg = load_config("config.yaml")
    assert not cfg.network.allowed_targets


# --- DNS rebinding ---

@pytest.fixture()
def rebinding(monkeypatch):
    """rebind.test: public on the first lookup, loopback on every later one."""
    real_lookup, real_connect = socket.getaddrinfo, socket.create_connection
    seen = {"lookups": 0, "dialed": []}

    def lookup(host, port, *a, **k):
        if host in ("rebind.test", b"rebind.test"):
            seen["lookups"] += 1
            host = "8.8.8.8" if seen["lookups"] == 1 else "127.0.0.1"
        return real_lookup(host, port, *a, **k)

    def connect(addr, *a, **k):
        seen["dialed"].append(addr[0])
        if addr[0] == "8.8.8.8":
            raise ConnectionRefusedError
        return real_connect(addr, *a, **k)

    monkeypatch.setattr(socket, "getaddrinfo", lookup)
    monkeypatch.setattr(socket, "create_connection", connect)
    return seen


def test_import_connects_to_the_checked_ip(rebinding, serve):
    internal = serve()
    with pytest.raises(FetchError):
        fetch_text(f"http://rebind.test:{internal.port}/x")
    assert rebinding == {"lookups": 1, "dialed": ["8.8.8.8"]}
    assert internal.hits == []


def test_stream_rebinding_blocked(rebinding, serve):
    """Passes the pre-check as public; the proxy's own lookup sees loopback."""
    internal = serve()
    r = probe(f"http://rebind.test:{internal.port}/s.m3u8")
    assert rebinding["lookups"] >= 2, "the attack must get past the pre-check"
    assert r.status == TestStatus.TEST_FAILED
    assert internal.hits == []


# --- SSRF through streams ---

def test_allowed_stream_works(serve, hls):
    ok = serve(folder=hls)
    r = probe(f"{ok.base}/s.m3u8", allow(ok))
    assert r.status == TestStatus.STREAM_TESTED, r.error
    assert r.height == 240
    assert any(h.endswith(".ts") for h in ok.hits)


def test_allowed_https_stream_works(hls, tmp_path, monkeypatch):
    subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "2",
                    "-subj", "/CN=127.0.0.1", "-keyout", "k.pem", "-out", "c.pem"],
                   cwd=tmp_path, check=True, capture_output=True)
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    srv = subprocess.Popen(["openssl", "s_server", "-quiet", "-WWW", "-accept", str(port),
                            "-key", str(tmp_path / "k.pem"), "-cert", str(tmp_path / "c.pem")],
                           cwd=hls, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        time.sleep(0.7)
        url = f"https://127.0.0.1:{port}/s0.ts"
        policy = NetworkPolicy.from_config(True, [f"127.0.0.1:{port}"])
        # The app leaves certificates to FFmpeg: older versions accept this
        # self-signed one, newer ones must name it as the reason for refusing.
        r = probe(url, policy)
        assert r.height == 240 or (
            r.status == TestStatus.TEST_FAILED and "certificate" in r.error.lower()), r.error
        # With the certificate out of the way, HTTPS plays through the proxy.
        opts = probe_module._net_opts
        monkeypatch.setattr(probe_module, "_net_opts",
                            lambda *a: [*opts(*a), "-tls_verify", "0"])
        ok = probe(url, policy)
        assert ok.height == 240, ok.error
        assert probe(url).status == TestStatus.NOT_TESTED
    finally:
        srv.kill()
        srv.wait()


def test_stream_to_internal_address_blocked(serve):
    internal = serve()
    r = probe(f"{internal.base}/admin")
    assert r.status == TestStatus.NOT_TESTED and "restricted address" in r.error
    assert internal.hits == []


def test_stream_redirect_to_internal_blocked(serve):
    internal = serve()
    outer = serve({"/go": (302, {"Location": f"{internal.base}/admin"}, b"")})
    r = probe(f"{outer.base}/go", allow(outer))
    assert "/go" in outer.hits
    assert r.status == TestStatus.TEST_FAILED
    assert internal.hits == []


def test_import_redirect_to_internal_blocked(serve):
    internal = serve()
    outer = serve({"/go": (302, {"Location": f"{internal.base}/admin"}, b"")})
    with pytest.raises(SSRFError):
        fetch_text(f"{outer.base}/go", policy=allow(outer))
    assert outer.hits == ["/go"] and internal.hits == []


def _playlist(entry):
    return ("#EXTM3U\n#EXT-X-VERSION:3\n#EXT-X-TARGETDURATION:2\n#EXTINF:2.0,\n"
            f"{entry}\n#EXT-X-ENDLIST\n").encode()


def test_hls_segment_on_internal_host_blocked(serve, hls):
    internal = serve(folder=hls)
    outer = serve({"/evil.m3u8": (200, {}, _playlist(f"{internal.base}/s0.ts"))})
    url = f"{outer.base}/evil.m3u8"
    blocked = probe(url, allow(outer))
    assert "/evil.m3u8" in outer.hits
    assert blocked.status != TestStatus.STREAM_TESTED and blocked.height is None
    assert internal.hits == []
    # Same playlist, both hosts allowed: proves the policy is what stopped it.
    assert probe(url, allow(outer, internal)).height == 240


# --- local files, other protocols, option injection ---

def test_local_media_cannot_be_opened(hls):
    clip = hls / "clip.mp4"
    for url in (str(clip), f"file://{clip}", f"file:{clip}", f"concat:{clip}",
                f"subfile,,start,0,end,0,,:{clip}", f"crypto:{clip}", "pipe:0"):
        r = probe(url)
        assert r.height is None and r.status != TestStatus.STREAM_TESTED, url


@pytest.mark.parametrize("scheme", ["file://", "crypto:file://", ""])
def test_playlist_cannot_pull_in_local_files(serve, hls, scheme):
    outer = serve({"/evil.m3u8": (200, {}, _playlist(f"{scheme}{hls / 's0.ts'}"))})
    r = probe(f"{outer.base}/evil.m3u8", allow(outer))
    assert "/evil.m3u8" in outer.hits
    assert r.height is None and r.status != TestStatus.STREAM_TESTED


def test_concat_script_cannot_open_raw_sockets(serve):
    internal = serve()
    outer = serve({"/x": (200, {}, f"ffconcat version 1.0\nfile 'tcp://127.0.0.1:{internal.port}'\n".encode())})
    connections = []
    real = internal._httpd.process_request
    internal._httpd.process_request = lambda *a: (connections.append(1), real(*a))
    r = probe(f"{outer.base}/x", allow(outer))
    assert "/x" in outer.hits and r.status == TestStatus.TEST_FAILED
    assert connections == []


def test_ffmpeg_whitelists_work_on_their_own(serve, hls):
    """Second layer: even if a bad URL reached FFmpeg, it refuses the open."""
    from app.analysis.probe import _net_opts
    from app.net.egress import EgressProxy
    clip = str(hls / "clip.mp4")
    outer = serve({"/x": (200, {}, b"ffconcat version 1.0\nfile 'a.mp4'\n")})

    def ffprobe(opts, url):
        return subprocess.run(["ffprobe", "-v", "error", *opts, "-show_streams", "-i", url],
                              capture_output=True, text=True, timeout=20)
    assert "height=240" in ffprobe([], clip).stdout          # control
    refused = ffprobe(_net_opts(5, "t", "http://127.0.0.1:1")[:4], clip)
    assert refused.returncode != 0 and "whitelist" in refused.stderr.lower()

    async def concat():
        async with EgressProxy(allow(outer)) as p:
            return await asyncio.to_thread(ffprobe, _net_opts(5, "t", p.url), f"{outer.base}/x")
    r = asyncio.run(concat())
    assert "/x" in outer.hits and "not on whitelist" in r.stderr
    assert "'a.mp4'" not in r.stderr and "/a.mp4" not in outer.hits


def test_ffmpeg_option_injection(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    for url in ("-report", "-version", "http://h.test/ -report", "http://h.test/\t-i"):
        assert probe(url).status != TestStatus.STREAM_TESTED
    assert list(tmp_path.iterdir()) == []


def test_proxy_forwards_only_one_request_per_connection(serve):
    """A second pipelined request must not ride on the first one's approval."""
    from app.net.egress import EgressProxy
    ok, internal = serve(), serve()

    async def run():
        async with EgressProxy(allow(ok)) as p:
            r, w = await asyncio.open_connection("127.0.0.1", int(p.url.rsplit(":", 1)[1]))
            for s in (ok, internal):
                w.write(f"GET {s.base}/r HTTP/1.1\r\nHost: {s.base[7:]}\r\n\r\n".encode())
            await w.drain()
            await asyncio.wait_for(r.read(), 5)
            w.close()
            # And a direct request for the internal host is refused.
            r, w = await asyncio.open_connection("127.0.0.1", int(p.url.rsplit(":", 1)[1]))
            w.write(f"CONNECT 127.0.0.1:{internal.port} HTTP/1.1\r\n\r\n".encode())
            reply = await asyncio.wait_for(r.read(), 5)
            w.close()
            return reply
    assert asyncio.run(run()).startswith(b"HTTP/1.1 403")
    assert internal.hits == []


# --- malformed / slow servers ---

@pytest.mark.parametrize("url", ["http://h.test:99999/x", "http://[bad/x", "http://h.test/a b"])
def test_malformed_urls_are_clean_errors(client, url):
    with pytest.raises(FetchError):
        fetch_text(url)
    assert client.post("/api/sources/import_url",
                       data={"label": "x", "url": url}).status_code == 400


def test_download_has_a_total_deadline():
    """A server sending one byte at a time must not hold the import open."""
    import threading
    srv = socket.create_server(("127.0.0.1", 0))

    def drip():
        c, _ = srv.accept()
        c.recv(4096)
        try:
            c.sendall(b"HTTP/1.1 200 OK\r\nContent-Length: 1000\r\n\r\n")
            for _ in range(100):
                c.sendall(b"#")
                time.sleep(0.1)
        except OSError:
            pass
        finally:
            c.close()
    threading.Thread(target=drip, daemon=True).start()
    port = srv.getsockname()[1]
    t0 = time.monotonic()
    with pytest.raises(FetchError):
        fetch_text(f"http://127.0.0.1:{port}/", timeout=1,
                   policy=NetworkPolicy.from_config(True, [f"127.0.0.1:{port}"]))
    assert time.monotonic() - t0 < 3
    srv.close()
