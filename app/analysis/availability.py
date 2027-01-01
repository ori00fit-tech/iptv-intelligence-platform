"""Controlled, lightweight channel-availability testing.

This is SEPARATE from the FFmpeg benchmark in ``probe.py``. The benchmark plays
several seconds of a stream and scores its quality; this module only classifies
whether a stream URL is reachable and, when authorized, whether it returns valid
media — it downloads and retains nothing and produces no score.

It keeps apart the four things the spec insists on not confusing:

  1. a reachable portal            -> the portal health check (``app/net/health.py``)
  2. an accessible stream URL       -> the HTTP check here (``check_url``)
  3. a stream that returns media    -> an optional lightweight ``ffprobe`` read
  4. availability actually verified -> only when (3) succeeds

An HTTP ``200`` alone is NEVER reported as AVAILABLE: without media confirmation
the status is UNKNOWN. ``ffprobe`` reads only enough of the stream to report
container and codec metadata (bounded by ``-probesize`` / ``-analyzeduration``);
no content is written to disk or kept. Every connection — the HTTP check and the
``ffprobe`` read alike — goes through the same SSRF gate (resolve once, pin the
vetted IP, block private / loopback / link-local / metadata, revalidate every
redirect). No credential is ever logged or returned: results carry a redacted
URL only. There is no decryption and no DRM circumvention.
"""
from __future__ import annotations

import asyncio
import json
import os
import shutil
import time
from dataclasses import asdict, dataclass
from enum import Enum
from typing import Any, Optional

from ..net import health
from ..net.egress import EgressProxy
from ..net.policy import NetworkPolicy
from ..net.safe_fetch import parse_http_url
from ..redact import redact_text, redact_url, sanitize

_USER_AGENT = "IPTV-Intelligence/1.0 (+local channel availability check)"
# FFprobe must never open local files, pipes or raw sockets for a playlist, and
# deliberately omits ``crypto``: we do not decrypt streams. An encrypted stream
# we cannot read stays UNKNOWN rather than being decrypted to confirm it.
_PROTOCOLS = "http,https,httpproxy,tcp,tls"
_MAX_OUTPUT = 1 << 20          # cap ffprobe's JSON output; metadata is tiny


class Availability(str, Enum):
    """The only statuses this engine emits — never fabricated."""
    AVAILABLE = "AVAILABLE"            # reachable AND valid media confirmed
    UNAVAILABLE = "UNAVAILABLE"        # connection failure or a confirmed error
    AUTH_REQUIRED = "AUTH_REQUIRED"    # access denied / authentication challenge
    TIMEOUT = "TIMEOUT"               # no response within the configured limit
    UNKNOWN = "UNKNOWN"               # not enough evidence to classify


@dataclass
class AvailabilityResult:
    """A masked, storable summary of one channel-availability test."""
    url: str                           # redacted: scheme + host(:port) only
    status: str
    reason: str = ""
    http_status: Optional[int] = None
    latency_ms: Optional[float] = None
    media_verified: bool = False       # ffprobe confirmed valid media data
    container: Optional[str] = None
    video_codec: Optional[str] = None
    audio_codec: Optional[str] = None
    width: Optional[int] = None
    height: Optional[int] = None
    attempts: int = 1
    checked_at: float = 0.0

    def to_dict(self) -> dict[str, Any]:
        return sanitize(asdict(self))


def ffprobe_available() -> bool:
    return shutil.which("ffprobe") is not None


def _child_env(proxy_url: str) -> dict[str, str]:
    env = {k: v for k, v in os.environ.items()
           if not k.lower().endswith("_proxy") and k != "FFREPORT"}
    env["http_proxy"] = proxy_url
    return env


def _from_health(h: health.HealthResult) -> AvailabilityResult:
    """Map an HTTP health result onto an availability status. A reachable URL is
    only UNKNOWN here: HTTP success is not proof of a playable stream."""
    r = AvailabilityResult(url=h.url, status=Availability.UNKNOWN.value, reason=h.reason,
                           http_status=h.http_status, latency_ms=h.latency_ms,
                           checked_at=h.checked_at)
    c = h.classification
    if c == health.AUTH_REQUIRED:
        r.status = Availability.AUTH_REQUIRED.value
    elif c == health.ACCESS_DENIED:
        if h.http_status == 403:                       # the server refused access
            r.status = Availability.AUTH_REQUIRED.value
        else:                                          # our own SSRF policy blocked it
            r.status = Availability.UNKNOWN.value
            r.reason = "Not tested: " + h.reason
    elif c == health.SERVICE_ERROR:
        r.status = Availability.UNAVAILABLE.value
    elif c == health.UNREACHABLE:
        r.status = (Availability.TIMEOUT.value if "timed out" in h.reason.lower()
                    else Availability.UNAVAILABLE.value)
    elif c == health.REACHABLE:
        r.status = Availability.UNKNOWN.value
        r.reason = ("URL reachable; media not verified (an HTTP success status is "
                    "not proof of a playable stream).")
    return r


def _pick_streams(info: dict[str, Any], r: AvailabilityResult) -> bool:
    """Fill codec/resolution/container from ffprobe JSON. Returns True if at
    least one stream with a known codec was found (i.e. valid media)."""
    fmt = info.get("format") or {}
    r.container = fmt.get("format_name") or r.container
    found = False
    for s in info.get("streams") or []:
        codec = s.get("codec_name")
        if not codec:
            continue
        if s.get("codec_type") == "video" and r.video_codec is None:
            r.video_codec, found = codec, True
            if isinstance(s.get("width"), int):
                r.width, r.height = s.get("width"), s.get("height")
        elif s.get("codec_type") == "audio" and r.audio_codec is None:
            r.audio_codec, found = codec, True
    return found


async def _ffprobe(url: str, policy: NetworkPolicy, timeout: float
                   ) -> tuple[bool, dict[str, Any], str]:
    """Run a bounded ffprobe through the SSRF egress proxy. Returns
    (valid_media, parsed_info, error_text). Never raises; never keeps content."""
    # Fail fast with a clear message if the URL is not even a valid http(s) URL.
    try:
        parse_http_url(url)
    except Exception as e:                              # noqa: BLE001 - recorded, not raised
        return False, {}, f"invalid URL ({type(e).__name__})"

    async with EgressProxy(policy) as proxy:
        cmd = ["ffprobe", "-hide_banner", "-v", "error", "-of", "json",
               "-show_format", "-show_streams",
               "-protocol_whitelist", _PROTOCOLS,
               "-http_proxy", proxy.url, "-user_agent", _USER_AGENT,
               "-rw_timeout", str(int(timeout * 1_000_000)),
               "-analyzeduration", "3000000", "-probesize", "1000000",
               url]
        try:
            proc = await asyncio.create_subprocess_exec(
                *cmd, env=_child_env(proxy.url),
                stdin=asyncio.subprocess.DEVNULL,
                stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
        except FileNotFoundError:
            return False, {}, "ffprobe not installed"
        try:
            out, err = await asyncio.wait_for(proc.communicate(), timeout=timeout + 2)
        except asyncio.TimeoutError:
            if proc.returncode is None:
                proc.kill()
                await proc.wait()
            return False, {}, "timeout"
        finally:
            if proc.returncode is None:
                proc.kill()
                await proc.wait()

    err_text = redact_text(err.decode("utf-8", "replace")[:600]) if err else ""
    if proc.returncode != 0 or not out:
        return False, {}, err_text or f"ffprobe exit {proc.returncode}"
    try:
        info = json.loads(out[:_MAX_OUTPUT].decode("utf-8", "replace"))
    except (ValueError, UnicodeDecodeError):
        return False, {}, "ffprobe produced no readable metadata"
    return True, info, err_text


async def check_availability(url: str, *, policy: Optional[NetworkPolicy] = None,
                             http_timeout: float = 10.0, probe_timeout: float = 8.0,
                             verify_media: bool = True, max_redirects: int = 4,
                             retries: int = 0) -> AvailabilityResult:
    """Classify one authorized stream URL. Runs the HTTP check first; only when
    the URL is reachable and ``verify_media`` is on does it attempt a lightweight
    ffprobe read to confirm valid media. Never raises for a bad URL or a dead
    host — the failure is recorded in the result. ``retries`` re-runs only on an
    inconclusive TIMEOUT/UNKNOWN, never on a definite result."""
    policy = policy if policy is not None else NetworkPolicy()
    attempts = 0
    result: Optional[AvailabilityResult] = None
    for attempt in range(max(1, retries + 1)):
        attempts = attempt + 1
        h = await asyncio.to_thread(health.check_url, url.strip(), policy=policy,
                                    timeout=http_timeout, max_redirects=max_redirects)
        result = _from_health(h)
        reachable = h.classification == health.REACHABLE

        if reachable and verify_media and ffprobe_available():
            ok, info, err = await _ffprobe(url.strip(), policy, probe_timeout)
            if ok and _pick_streams(info, result):
                result.status = Availability.AVAILABLE.value
                result.media_verified = True
                result.reason = "Reachable and valid media confirmed (ffprobe)."
            elif "401" in err or "403" in err:
                result.status = Availability.AUTH_REQUIRED.value
                result.reason = "Access to the media was refused (ffprobe)."
            elif "timeout" in err:
                result.status = Availability.TIMEOUT.value
                result.reason = "No media within the time limit (ffprobe)."
            elif "Invalid data" in err or "invalid URL" in err:
                result.status = Availability.UNAVAILABLE.value
                result.reason = "Reachable, but no valid media was found (ffprobe)."
            else:
                result.status = Availability.UNKNOWN.value
                result.reason = "Reachable; media could not be verified."

        result.attempts = attempts
        # Retry only helps a transient, inconclusive outcome.
        if result.status not in (Availability.TIMEOUT.value, Availability.UNKNOWN.value):
            break
        if attempt < retries:
            await asyncio.sleep(0.2)
    assert result is not None
    return result
