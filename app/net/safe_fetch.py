"""SSRF-hardened HTTP(S) fetcher for importing playlists from URLs you own
or are authorized to use.

  * http/https only
  * each host is resolved once, every address is checked, and the socket is
    opened to that checked IP (no second lookup, so DNS rebinding has no effect)
  * redirects are followed manually; every hop is validated the same way
  * size cap plus an overall deadline
  * system HTTP proxy settings are ignored, because a proxy would re-resolve
"""
from __future__ import annotations

import http.client
import logging
import socket
import ssl
import time
import urllib.parse

from ..redact import redact_url
from .policy import (FetchError, NetworkPolicy, SSRFError, ip_is_blocked,
                     resolve_checked)

logger = logging.getLogger("iptv_intelligence")

DEFAULT_MAX_BYTES = 8 * 1024 * 1024      # 8 MiB
DEFAULT_TIMEOUT = 15.0
DEFAULT_MAX_REDIRECTS = 4

safe_url_for_log = redact_url
_ip_is_blocked = ip_is_blocked


def parse_http_url(url: str) -> tuple[urllib.parse.SplitResult, str, int]:
    """Validate the URL's form and return (parts, host, port)."""
    if any(c.isspace() or ord(c) < 32 or ord(c) == 127 for c in url):
        raise FetchError("URL contains whitespace or control characters")
    try:
        p = urllib.parse.urlsplit(url)
        host, port = p.hostname, p.port
    except ValueError as e:
        raise FetchError("malformed URL") from e
    if p.scheme not in ("http", "https"):
        raise SSRFError("only http and https URLs are allowed")
    if not host:
        raise SSRFError("missing host")
    return p, host, port or (443 if p.scheme == "https" else 80)


def _validate_destination(url: str, policy: NetworkPolicy = NetworkPolicy()) -> list[str]:
    _, host, port = parse_http_url(url)
    return resolve_checked(host, port, policy)


class _PinnedConnection(http.client.HTTPConnection):
    """Connects to a pre-vetted IP; Host header, SNI and certificate checks
    still use the original hostname."""
    def __init__(self, host: str, port: int, ips: list[str], timeout: float, tls: bool):
        super().__init__(host, port, timeout=timeout)
        self._ips, self._tls = ips, tls
        if tls:
            self.default_port = 443

    def connect(self) -> None:
        last: OSError | None = None
        for ip in self._ips:
            try:
                sock = socket.create_connection((ip, self.port), self.timeout)
                break
            except OSError as e:
                last = e
        else:
            raise last or OSError("no address to connect to")
        if self._tls:
            sock = ssl.create_default_context().wrap_socket(
                sock, server_hostname=self.host)
        self.sock = sock


def fetch_text(
    url: str,
    *,
    max_bytes: int = DEFAULT_MAX_BYTES,
    timeout: float = DEFAULT_TIMEOUT,
    max_redirects: int = DEFAULT_MAX_REDIRECTS,
    policy: NetworkPolicy = NetworkPolicy(),
    user_agent: str = "IPTV-Intelligence/0.2 (+local media QA)",
) -> str:
    """Fetch text with SSRF, size and total-time protection."""
    deadline = time.monotonic() + timeout
    current = url
    for _ in range(max_redirects + 1):
        parts, host, port = parse_http_url(current)
        conn = _PinnedConnection(host, port, resolve_checked(host, port, policy),
                                 _remaining(deadline), parts.scheme == "https")
        try:
            path = urllib.parse.quote(parts.path or "/", safe="/%:@!$&'()*+,;=~-._")
            if parts.query:
                path += "?" + urllib.parse.quote(parts.query, safe="/%:@!$&'()*+,;=~-._?")
            conn.request("GET", path, headers={"User-Agent": user_agent})
            resp = conn.getresponse()
            if resp.status in (301, 302, 303, 307, 308):
                location = resp.getheader("Location")
                if not location:
                    raise FetchError(f"redirect {resp.status} without Location")
                current = urllib.parse.urljoin(current, location)
                logger.info("url-import redirect -> %s", redact_url(current))
                continue
            if resp.status != 200:
                raise FetchError(f"HTTP {resp.status} fetching playlist")
            body = _read_capped(resp, conn, max_bytes, deadline)
            logger.info("url-import ok %s (%d bytes)", redact_url(current), len(body))
            return body.decode("utf-8", "replace")
        except (OSError, http.client.HTTPException, ValueError) as e:
            # Never include the exception text: it can carry the URL.
            raise FetchError(f"could not fetch playlist ({type(e).__name__})") from e
        finally:
            conn.close()
    raise FetchError(f"too many redirects (> {max_redirects})")


def _remaining(deadline: float) -> float:
    left = deadline - time.monotonic()
    if left <= 0:
        raise FetchError("playlist download timed out")
    return left


def _read_capped(resp: http.client.HTTPResponse, conn: _PinnedConnection,
                 max_bytes: int, deadline: float) -> bytes:
    data = bytearray()
    while True:
        left = _remaining(deadline)
        if conn.sock is not None:
            conn.sock.settimeout(left)
        chunk = resp.read1(65536)
        if not chunk:
            return bytes(data)
        data += chunk
        if len(data) > max_bytes:
            raise FetchError(f"playlist exceeds size limit ({max_bytes} bytes)")
