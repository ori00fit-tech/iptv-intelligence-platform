"""SSRF-hardened HTTP(S) fetcher for importing playlists from URLs you own
or are authorized to use.

Protections:
  * scheme restricted to http/https
  * every resolved IP (across all A/AAAA records) checked against private,
    loopback, link-local, multicast, reserved and unspecified ranges
  * redirects are NOT auto-followed; each hop is re-validated
  * hard download-size cap and timeout
  * credentials in the URL (user:pass@host) are never written to logs
"""
from __future__ import annotations

import ipaddress
import logging
import socket
import urllib.error
import urllib.parse
import urllib.request

logger = logging.getLogger("iptv_intelligence")

DEFAULT_MAX_BYTES = 8 * 1024 * 1024      # 8 MiB
DEFAULT_TIMEOUT = 15.0
DEFAULT_MAX_REDIRECTS = 4


class SSRFError(Exception):
    """Raised when a URL targets a disallowed destination."""


class FetchError(Exception):
    """Raised on transport / size / scheme problems."""


def _ip_is_blocked(ip: str) -> bool:
    try:
        addr = ipaddress.ip_address(ip)
    except ValueError:
        return True
    # Map IPv4-mapped IPv6 (::ffff:a.b.c.d) back to IPv4 for the checks.
    if isinstance(addr, ipaddress.IPv6Address) and addr.ipv4_mapped:
        addr = addr.ipv4_mapped
    return (addr.is_private or addr.is_loopback or addr.is_link_local
            or addr.is_multicast or addr.is_reserved or addr.is_unspecified)


def safe_url_for_log(url: str) -> str:
    """Strip userinfo and query so credentials/tokens never hit the logs."""
    p = urllib.parse.urlsplit(url)
    host = p.hostname or ""
    port = f":{p.port}" if p.port else ""
    return f"{p.scheme}://{host}{port}{p.path}"


def _validate_destination(url: str, *, allow_private: bool = False) -> None:
    p = urllib.parse.urlsplit(url)
    if p.scheme not in ("http", "https"):
        raise SSRFError(f"scheme '{p.scheme}' not allowed (http/https only)")
    host = p.hostname
    if not host:
        raise SSRFError("missing host")
    if allow_private:
        return
    try:
        infos = socket.getaddrinfo(host, p.port or (443 if p.scheme == "https" else 80),
                                   proto=socket.IPPROTO_TCP)
    except socket.gaierror as e:
        raise FetchError(f"DNS resolution failed: {e}") from e
    resolved = {info[4][0] for info in infos}
    if not resolved:
        raise FetchError("host did not resolve to any address")
    for ip in resolved:
        if _ip_is_blocked(ip):
            raise SSRFError(
                f"destination resolves to a restricted address and was blocked"
            )


def fetch_text(
    url: str,
    *,
    max_bytes: int = DEFAULT_MAX_BYTES,
    timeout: float = DEFAULT_TIMEOUT,
    max_redirects: int = DEFAULT_MAX_REDIRECTS,
    allow_private: bool = False,
    user_agent: str = "IPTV-Intelligence/0.2 (+local media QA)",
) -> str:
    """Fetch text content from a URL with SSRF and size/timeout protection.

    `allow_private` exists only for local testing against a loopback server;
    production callers must leave it False.
    """
    current = url
    opener = urllib.request.build_opener(_NoRedirect)
    for hop in range(max_redirects + 1):
        _validate_destination(current, allow_private=allow_private)
        req = urllib.request.Request(current, headers={"User-Agent": user_agent})
        try:
            resp = opener.open(req, timeout=timeout)
        except urllib.error.HTTPError as e:
            if e.code in (301, 302, 303, 307, 308):
                location = e.headers.get("Location")
                if not location:
                    raise FetchError(f"redirect {e.code} without Location")
                current = urllib.parse.urljoin(current, location)
                logger.info("url-import redirect -> %s", safe_url_for_log(current))
                continue
            raise FetchError(f"HTTP {e.code} fetching playlist")
        except urllib.error.URLError as e:
            raise FetchError(f"could not fetch playlist: {e.reason}") from e

        # Read with a hard size cap.
        chunks: list[bytes] = []
        read = 0
        while True:
            chunk = resp.read(65536)
            if not chunk:
                break
            read += len(chunk)
            if read > max_bytes:
                resp.close()
                raise FetchError(f"playlist exceeds size limit ({max_bytes} bytes)")
            chunks.append(chunk)
        logger.info("url-import ok %s (%d bytes)", safe_url_for_log(current), read)
        return b"".join(chunks).decode("utf-8", "replace")

    raise FetchError(f"too many redirects (> {max_redirects})")


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """Turn auto-redirects off so each hop can be re-validated."""
    def redirect_request(self, req, fp, code, msg, headers, newurl):  # noqa: D401
        return None
