"""FFprobe/FFmpeg stream measurement.

Runs ffprobe (and a short ffmpeg read) against a single stream URL to measure
real quality metrics. Only used on streams the user owns or is authorized to
test. Never fabricates values: a metric stays None when it cannot be measured.
"""
from __future__ import annotations

import asyncio
import json
import os
import time
from typing import Optional

from ..models import ProbeResult, TestStatus
from ..net.policy import FetchError, NetworkPolicy, SSRFError, resolve_checked
from ..net.safe_fetch import parse_http_url
from ..redact import redact_text

# FFmpeg must never open local files, pipes or raw sockets on behalf of a
# playlist. "httpproxy" carries https through the egress proxy.
_PROTOCOLS = "http,https,httpproxy,tcp,tls,crypto"
_FORMATS = ("hls,dash,mpegts,mpeg,mov,mp4,flv,live_flv,matroska,webm,aac,mp3,"
            "ac3,eac3,ogg,asf,webvtt")


def _child_env(proxy_url: str) -> dict[str, str]:
    env = {k: v for k, v in os.environ.items()
           if not k.lower().endswith("_proxy") and k != "FFREPORT"}
    env["http_proxy"] = proxy_url
    return env


async def _run(cmd: list[str], timeout: float, env: dict[str, str]) -> tuple[int, bytes, bytes]:
    proc = await asyncio.create_subprocess_exec(
        *cmd,
        env=env,
        stdin=asyncio.subprocess.DEVNULL,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    try:
        out, err = await asyncio.wait_for(proc.communicate(), timeout=timeout)
    finally:
        if proc.returncode is None:          # timeout or cancellation
            proc.kill()
            await proc.wait()
    return proc.returncode, out, err


def _to_float(v) -> Optional[float]:
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def _parse_fps(rate: Optional[str]) -> Optional[float]:
    if not rate or "/" not in rate:
        return _to_float(rate)
    num, den = rate.split("/", 1)
    n, d = _to_float(num), _to_float(den)
    if n is None or not d:
        return None
    return round(n / d, 2)


def _net_opts(timeout_seconds: float, user_agent: str, proxy_url: str) -> list[str]:
    return ["-protocol_whitelist", _PROTOCOLS,
            "-format_whitelist", _FORMATS,
            "-http_proxy", proxy_url,
            "-user_agent", user_agent,
            "-rw_timeout", str(int(timeout_seconds * 1_000_000))]


async def probe_stream(
    url: str,
    *,
    sample_seconds: float = 8.0,
    timeout_seconds: float = 20.0,
    user_agent: str = "IPTV-Intelligence/1.0",
    proxy_url: str,
    policy: NetworkPolicy = NetworkPolicy(),
) -> ProbeResult:
    """Measure one stream. Returns a ProbeResult with real values or an error.

    `proxy_url` must be a running EgressProxy: it enforces `policy` on every
    connection. The check here only gives a clear message before launching.
    """
    result = ProbeResult(url=url)
    try:
        _, host, port = parse_http_url(url)
        await asyncio.get_running_loop().run_in_executor(
            None, resolve_checked, host, port, policy)
    except SSRFError as e:
        # Refused by our policy, so it says nothing about the source's quality.
        result.error = f"Not tested: {e}"
        return result
    except FetchError as e:
        result.status = TestStatus.TEST_FAILED
        result.error = str(e)
        return result

    net = _net_opts(timeout_seconds, user_agent, proxy_url)
    env = _child_env(proxy_url)
    ffprobe_cmd = [
        "ffprobe", "-v", "error",
        *net,
        "-print_format", "json",
        "-show_format", "-show_streams",
        "-i", url,
    ]

    # 1) ffprobe for container/codecs/resolution + time-to-first-response
    t0 = time.monotonic()
    try:
        rc, out, err = await _run(ffprobe_cmd, timeout=timeout_seconds, env=env)
    except asyncio.TimeoutError:
        result.status = TestStatus.TEST_FAILED
        result.error = f"ffprobe timed out after {timeout_seconds}s"
        return result
    except FileNotFoundError:
        result.status = TestStatus.TEST_FAILED
        result.error = "ffprobe not found on PATH"
        return result

    ttff = round(time.monotonic() - t0, 3)

    if rc != 0:
        result.status = TestStatus.TEST_FAILED
        result.error = redact_text(err.decode("utf-8", "replace").strip() or "ffprobe failed")[:300]
        return result

    try:
        data = json.loads(out.decode("utf-8", "replace") or "{}")
    except json.JSONDecodeError:
        result.status = TestStatus.TEST_FAILED
        result.error = "could not parse ffprobe output"
        return result

    result.status = TestStatus.SOURCE_REACHABLE
    result.time_to_first_frame_s = ttff

    fmt = data.get("format", {})
    result.container = fmt.get("format_name")
    fmt_bitrate = _to_float(fmt.get("bit_rate"))
    if fmt_bitrate:
        result.avg_bitrate_kbps = round(fmt_bitrate / 1000, 1)

    for s in data.get("streams", []):
        codec_type = s.get("codec_type")
        if codec_type == "video" and result.video_codec is None:
            result.video_codec = s.get("codec_name")
            result.width = s.get("width")
            result.height = s.get("height")
            result.fps = _parse_fps(s.get("avg_frame_rate") or s.get("r_frame_rate"))
            if result.avg_bitrate_kbps is None:
                vb = _to_float(s.get("bit_rate"))
                if vb:
                    result.avg_bitrate_kbps = round(vb / 1000, 1)
        elif codec_type == "audio" and result.audio_codec is None:
            result.audio_codec = s.get("codec_name")

    # 2) Short ffmpeg read to confirm playable frames + catch decode errors.
    #    This gives a real "stream tested" result rather than just "reachable".
    ffmpeg_cmd = [
        "ffmpeg", "-nostdin", "-v", "error",
        *net,
        "-t", str(sample_seconds),
        "-i", url,
        "-f", "null", "-",
    ]
    try:
        rc2, _, err2 = await _run(ffmpeg_cmd, timeout=timeout_seconds + sample_seconds,
                                  env=env)
        err_text = err2.decode("utf-8", "replace")
        # Count decode/read errors as a rough stability signal.
        error_lines = [ln for ln in err_text.splitlines() if ln.strip()]
        result.playback_errors = len(error_lines)
        # Heuristic buffering proxy: explicit timeouts / reconnects in stderr.
        result.buffering_events = sum(
            1 for ln in error_lines
            if "timed out" in ln.lower() or "reconnect" in ln.lower()
        )
        if rc2 == 0:
            result.status = TestStatus.STREAM_TESTED
        elif result.width:
            # ffprobe saw a valid video stream but the read sample failed:
            # reachable and described, but not a confirmed clean playback.
            result.status = TestStatus.SOURCE_REACHABLE
            result.error = redact_text(err_text.strip() or "ffmpeg read failed")[:300]
        else:
            result.status = TestStatus.TEST_FAILED
            result.error = redact_text(err_text.strip() or "ffmpeg read failed")[:300]
    except asyncio.TimeoutError:
        # Reachable and probed, but could not sustain a read sample.
        result.playback_errors = result.playback_errors or 0
        result.status = TestStatus.SOURCE_REACHABLE
        result.error = "stream read sample timed out"

    return result
