"""Read-only online health check for an authorized URL.

SCOPE AND SAFETY
----------------
This checks whether an http(s) URL the user explicitly authorizes is reachable,
and reports DNS resolution, TLS validity, HTTP status, latency and redirect
behaviour. It is a GENERIC URL diagnostic: it speaks no IPTV-portal or Stalker
protocol, sends no MAC address, performs no authentication, and never reads a
meaningful response body. An HTTP 200 means the URL answered, it is NOT proof
that an IPTV service behind it works.

Every destination goes through the same SSRF gate as the playlist fetcher
(`policy.resolve_checked`: resolve once, pin the vetted IP so DNS rebinding has
no effect, block private / loopback / link-local / multicast / metadata).
Redirects are followed manually and every hop is revalidated the same way.
Nothing here is stored; the record carries a redacted URL and the host only, so
a credential in a query string never reaches a caller, a log or an export.
"""
from __future__ import annotations

import http.client
import socket
import ssl
import time
import urllib.parse
from dataclasses import asdict, dataclass, field
from typing import Optional

from ..redact import redact_url
from .policy import FetchError, NetworkPolicy, SSRFError, resolve_checked
from .safe_fetch import parse_http_url

DEFAULT_TIMEOUT = 10.0
DEFAULT_MAX_REDIRECTS = 4
_USER_AGENT = "IPTV-Intelligence/1.0 (+local portal health check)"
_REDIRECT_CODES = (301, 302, 303, 307, 308)

# Status classifications. `reachable` means the URL answered with a success
# code; it deliberately does NOT claim the IPTV service itself is working.
REACHABLE = "reachable"
AUTH_REQUIRED = "auth_required"      # 401
ACCESS_DENIED = "access_denied"      # 403, or a destination the policy blocks
SERVICE_ERROR = "service_error"      # 5xx
UNREACHABLE = "unreachable"          # DNS / TCP / TLS / timeout
UNKNOWN = "unknown"                  # any other response


def _ms(seconds: float) -> float:
    return round(seconds * 1000, 1)


@dataclass
class HealthResult:
    """A masked, storable summary of one URL health check."""
    url: str                                   # redacted: scheme + host(:port) only
    host: str
    classification: str
    reason: str = ""
    dns_ok: Optional[bool] = None
    dns_ms: Optional[float] = None
    addresses: Optional[int] = None            # how many IPs the host resolved to
    tcp_ok: Optional[bool] = None
    tcp_ms: Optional[float] = None
    tls_ok: Optional[bool] = None
    tls_error: Optional[str] = None
    http_status: Optional[int] = None
    latency_ms: Optional[float] = None
    redirects: list[str] = field(default_factory=list)   # redacted hops
    final_url: Optional[str] = None            # redacted
    http_reachable: bool = False               # a success code was returned
    service_confirmed: bool = False            # always False: a status is not proof
    checked_at: float = 0.0

    def to_dict(self) -> dict:
        return asdict(self)


def _classify_status(status: int) -> tuple[str, str]:
    if 200 <= status < 300:
        return REACHABLE, ("HTTP reachable (a success status is not proof the "
                           "IPTV service works).")
    if status == 401:
        return AUTH_REQUIRED, "Authentication required (401)."
    if status == 403:
        return ACCESS_DENIED, "Access denied (403)."
    if 500 <= status < 600:
        return SERVICE_ERROR, f"Server error ({status})."
    return UNKNOWN, f"Unexpected response ({status})."


def _remaining(deadline: float) -> float:
    left = deadline - time.monotonic()
    if left <= 0:
        raise TimeoutError("health check timed out")
    return left


def _encode_path(parts: urllib.parse.SplitResult) -> str:
    path = urllib.parse.quote(parts.path or "/", safe="/%:@!$&'()*+,;=~-._")
    if parts.query:
        path += "?" + urllib.parse.quote(parts.query, safe="/%:@!$&'()*+,;=~-._?")
    return path


def _connect(host: str, port: int, ips: list[str], tls: bool, deadline: float,
             result: HealthResult) -> http.client.HTTPConnection:
    """Open a connection to one vetted IP, timing the TCP (and TLS) phases. The
    Host header, SNI and certificate checks still use the real hostname."""
    last: OSError | None = None
    t0 = time.monotonic()
    sock = None
    for ip in ips:
        try:
            sock = socket.create_connection((ip, port), _remaining(deadline))
            break
        except OSError as e:
            last = e
    if sock is None:
        result.tcp_ok = False
        raise last or OSError("no address to connect to")
    result.tcp_ok = True
    result.tcp_ms = _ms(time.monotonic() - t0)
    if tls:
        try:
            sock = ssl.create_default_context().wrap_socket(sock, server_hostname=host)
            result.tls_ok = True
        except (ssl.SSLError, ssl.CertificateError, OSError) as e:
            result.tls_ok = False
            result.tls_error = type(e).__name__
            try:
                sock.close()
            except OSError:
                pass
            raise
    conn = http.client.HTTPConnection(host, port, timeout=_remaining(deadline))
    conn.sock = sock
    return conn


def _probe(host: str, port: int, ips: list[str], tls: bool, path: str,
           method: str, deadline: float, result: HealthResult
           ) -> tuple[int, Optional[str]]:
    """Open a fresh connection, send one request, and return (status, Location).
    A fresh connection each time keeps the check correct against servers that
    close the socket after every response. The body is never read."""
    conn = _connect(host, port, ips, tls, deadline, result)
    try:
        conn.sock.settimeout(_remaining(deadline))
        t0 = time.monotonic()
        conn.request(method, path, headers={"User-Agent": _USER_AGENT, "Accept": "*/*"})
        resp = conn.getresponse()
        result.latency_ms = _ms(time.monotonic() - t0)
        status, location = resp.status, resp.getheader("Location")
        resp.close()
        return status, location
    finally:
        try:
            conn.close()
        except OSError:
            pass


def _request(host: str, port: int, ips: list[str], tls: bool, path: str,
             deadline: float, result: HealthResult) -> tuple[int, Optional[str]]:
    """One lightweight request: HEAD, falling back to GET when HEAD is refused."""
    status, location = _probe(host, port, ips, tls, path, "HEAD", deadline, result)
    if status in (400, 405, 501):
        status, location = _probe(host, port, ips, tls, path, "GET", deadline, result)
    return status, location


def check_url(url: str, *, policy: Optional[NetworkPolicy] = None,
              timeout: float = DEFAULT_TIMEOUT,
              max_redirects: int = DEFAULT_MAX_REDIRECTS) -> HealthResult:
    """Check one authorized URL and return a masked HealthResult. Never raises
    for an unreachable host: the failure is recorded in the result instead."""
    policy = policy if policy is not None else NetworkPolicy()
    deadline = time.monotonic() + timeout
    checked_at = time.time()

    try:
        parts, host, port = parse_http_url(url)
    except (FetchError, SSRFError) as e:
        shown = redact_url(url) if isinstance(url, str) else "***"
        return HealthResult(url=shown, host="", classification=UNKNOWN,
                            reason=f"Invalid URL ({type(e).__name__}).",
                            checked_at=checked_at)

    result = HealthResult(url=redact_url(url), host=host, classification=UNKNOWN,
                          checked_at=checked_at)
    current = url
    hops: list[str] = []

    for _ in range(max_redirects + 1):
        parts, host, port = parse_http_url(current)
        result.host = host
        result.final_url = redact_url(current)
        try:
            t0 = time.monotonic()
            ips = resolve_checked(host, port, policy)
            result.dns_ok = True
            result.dns_ms = _ms(time.monotonic() - t0)
            result.addresses = len(ips)

            status, location = _request(host, port, ips, parts.scheme == "https",
                                        _encode_path(parts), deadline, result)
            result.http_status = status

            if status in _REDIRECT_CODES:
                if not location:
                    result.classification = UNKNOWN
                    result.reason = f"Redirect {status} without a Location header."
                    result.redirects = hops
                    return result
                current = urllib.parse.urljoin(current, location)
                hops.append(redact_url(current))
                continue

            result.http_reachable = 200 <= status < 300
            result.classification, result.reason = _classify_status(status)
            result.redirects = hops
            return result
        except SSRFError as e:
            result.classification = ACCESS_DENIED
            result.reason = f"Blocked destination ({e})."
            result.redirects = hops
            return result
        except FetchError:
            if result.dns_ok is None:
                result.dns_ok = False
            result.classification = UNREACHABLE
            result.reason = "DNS resolution failed."
            result.redirects = hops
            return result
        except (TimeoutError, socket.timeout):
            result.classification = UNREACHABLE
            result.reason = "Timed out."
            result.redirects = hops
            return result
        except (ssl.SSLError, ssl.CertificateError):
            result.classification = UNREACHABLE
            result.reason = "TLS/certificate verification failed."
            result.redirects = hops
            return result
        except (OSError, http.client.HTTPException) as e:
            result.classification = UNREACHABLE
            result.reason = f"Connection failed ({type(e).__name__})."
            result.redirects = hops
            return result

    result.classification = UNKNOWN
    result.reason = f"Too many redirects (> {max_redirects})."
    result.redirects = hops
    return result
