"""Stream measurement with one FFmpeg process, hence one connection, per trial.

FFmpeg copies the compressed packets to stdout as they arrive (size, timestamp)
and decodes the same packets, logging each decoded frame on stderr. That gives:

  connection latency  DNS + TCP connect, timed by the egress proxy
  startup             first network request -> first decoded video frame
  bitrate             audio+video packet bytes / seconds of media received
  stalls              the packet arrivals replayed through a simulated player
  interruptions       holes in the media timeline, or a broken transfer
  decode errors       reported after the first frame (joining mid-stream always
                      produces some before it)

Nothing is taken from playlist or container claims. What cannot be measured
stays None, with a reason, and is shown as UNKNOWN.
"""
from __future__ import annotations

import asyncio
import os
import re
import shutil
import time
from statistics import fmean, median
from typing import Awaitable, Callable, Optional

from ..config import BenchmarkConfig
from ..models import ProbeResult, TestStatus
from ..net.egress import EgressProxy
from ..net.policy import FetchError, NetworkPolicy, SSRFError, resolve_checked
from ..net.safe_fetch import parse_http_url
from ..redact import redact_text
from .trace import Packet, Trial, media_timeline, simulate_player, summarize

# FFmpeg must never open local files, pipes or raw sockets on behalf of a
# playlist. "httpproxy" carries https through the egress proxy.
_PROTOCOLS = "http,https,httpproxy,tcp,tls,crypto"
_FORMATS = ("hls,dash,mpegts,mpeg,mov,mp4,flv,live_flv,matroska,webm,aac,mp3,"
            "ac3,eac3,ogg,asf,webvtt")

_LOG_RE = re.compile(r"^(?:\[(?P<who>[^\]@]+?)(?: @ [^\]]+)?\] )?\[(?P<level>\w+)\] ?(?P<msg>.*)$")
_BENCH_RE = re.compile(r"utime=([\d.]+)s stime=([\d.]+)s rtime=([\d.]+)s")
_INPUT_RE = re.compile(r"Input #0, (.+?), from ")
_SIZE_RE = re.compile(r"\bs:(\d+)x(\d+)")
_NETWORK = {"http", "https", "httpproxy", "tcp", "tls", "hls"}
# With FFmpeg this busy, a stall may be this computer's fault.
_CPU_LIMIT = 0.7
_MAX_LINE = 1 << 20


FFMPEG_MISSING = ("FFmpeg was not found on this computer, so nothing can be tested. "
                  "Install it, then restart the app.")

# What FFmpeg says when a stream cannot be opened, and what it means for the user.
_REASONS = [
    ("401 Unauthorized", "Login refused (401). The username or password is wrong or has expired."),
    ("403 Forbidden", "Access refused (403). The subscription may have expired, be blocked, or "
                      "allow fewer connections."),
    ("404 Not Found", "Not found (404). The channel no longer exists at this address."),
    ("429 Too Many", "Too many requests or connections (429)."),
    ("4XX Client Error", "The server refused the request (4xx). Some providers do this when too "
                         "many connections are open."),
    ("5XX Server Error", "The server reported an internal error (5xx)."),
    ("ertificate", "The server's HTTPS certificate is not valid."),
    ("Invalid data found", "The server answered, but not with playable video. Expired links "
                           "often return a web page instead."),
]


def explain(message: str) -> str:
    return next((text for sign, text in _REASONS if sign in message), message)


def _child_env(proxy_url: str) -> dict[str, str]:
    env = {k: v for k, v in os.environ.items()
           if not k.lower().endswith("_proxy") and k != "FFREPORT"}
    env["http_proxy"] = proxy_url
    return env


def _net_opts(timeout_seconds: float, user_agent: str, proxy_url: str) -> list[str]:
    return ["-protocol_whitelist", _PROTOCOLS,
            "-format_whitelist", _FORMATS,
            "-http_proxy", proxy_url,
            "-user_agent", user_agent,
            "-rw_timeout", str(int(timeout_seconds * 1_000_000))]


class _Capture:
    """Collects FFmpeg's two output streams with arrival times."""
    def __init__(self) -> None:
        self.time_base: dict[int, float] = {}
        self.kind: dict[int, str] = {}
        self.codec: dict[int, str] = {}
        self.packets: dict[int, list[Packet]] = {}
        self.first_packet = asyncio.Event()
        self.first_frame_at: Optional[float] = None
        self.size: Optional[tuple[int, int]] = None
        self.container: Optional[str] = None
        self.errors: list[str] = []
        self.decode_errors = 0
        self.network_error_after_start = False
        self.cpu_ratio: Optional[float] = None

    def on_stdout(self, line: str, now: float) -> None:
        if line.startswith("#"):
            key, _, value = line[1:].partition(": ")
            name, _, idx = key.rpartition(" ")
            if not idx.isdigit():
                return
            i, value = int(idx), value.strip()
            if name == "tb":
                num, _, den = value.partition("/")
                self.time_base[i] = int(num) / int(den)
            elif name == "media_type":
                self.kind[i] = value
            elif name == "codec_id":
                self.codec[i] = value
            return
        cols = line.split(",")
        try:
            i, dts, duration, size = int(cols[0]), int(cols[1]), int(cols[3]), int(cols[4])
        except (IndexError, ValueError):
            return
        tb = self.time_base.get(i)
        if tb is None or dts < -(1 << 62):
            return
        self.packets.setdefault(i, []).append(Packet(now, dts * tb, duration * tb, size))
        self.first_packet.set()

    def on_stderr(self, line: str, now: float) -> None:
        m = _LOG_RE.match(line)
        if not m:
            return
        who, level, msg = (m["who"] or "").strip(), m["level"], m["msg"]
        if who.startswith("Parsed_showinfo"):
            if msg.lstrip().startswith("n:") and self.first_frame_at is None:
                self.first_frame_at = now
                size = _SIZE_RE.search(msg)
                if size:
                    self.size = (int(size[1]), int(size[2]))
            return
        if level == "info":
            if (b := _BENCH_RE.search(msg)) and float(b[3]) > 0:
                self.cpu_ratio = (float(b[1]) + float(b[2])) / float(b[3])
            elif self.container is None and (c := _INPUT_RE.search(msg)):
                self.container = c[1]
            return
        network = who in _NETWORK
        if level in ("error", "fatal", "panic"):
            if len(self.errors) < 20:
                self.errors.append(msg)
            if network and self.packets:
                self.network_error_after_start = True
        damaged = level in ("error", "fatal") or (level == "warning" and "corrupt" in msg.lower())
        if damaged and not network and self.first_frame_at is not None:
            self.decode_errors += 1


async def _read_lines(stream: asyncio.StreamReader,
                      handle: Callable[[str, float], None]) -> None:
    while True:
        try:
            raw = await stream.readline()
        except ValueError:                      # absurdly long line: skip it
            continue
        if not raw:
            return
        handle(raw.decode("utf-8", "replace").rstrip(), time.monotonic())


async def _stop(proc: asyncio.subprocess.Process) -> None:
    if proc.returncode is None:
        proc.kill()
        await proc.wait()


def _looks_like_raw_ts(url: str) -> bool:
    path = url.partition("?")[0].lower()
    return not path.endswith((".m3u8", ".m3u", ".mpd", ".mp4", ".mkv", ".flv", ".mov",
                              ".webm", ".avi", ".mp3", ".aac"))


async def run_trial(url: str, cfg: BenchmarkConfig, policy: NetworkPolicy) -> Trial:
    """One measurement. FFmpeg accepts the raw-MPEG-TS option for that format
    only, so a wrong guess from the URL is repeated once with the right setting."""
    raw_ts = _looks_like_raw_ts(url)
    trial, option_refused = await _play(url, cfg, policy, raw_ts)
    if option_refused or (not raw_ts and trial.container == "mpegts"):
        trial, _ = await _play(url, cfg, policy, not raw_ts)
    return trial


async def _play(url: str, cfg: BenchmarkConfig, policy: NetworkPolicy,
                raw_ts: bool) -> tuple[Trial, bool]:
    """Play `sample_seconds` of the stream once and measure it."""
    trial, cap = Trial(), _Capture()
    async with EgressProxy(policy) as proxy:
        cmd = ["ffmpeg", "-nostdin", "-hide_banner", "-nostats", "-benchmark",
               "-loglevel", "repeat+level+info",
               *_net_opts(cfg.timeout_seconds, cfg.user_agent, proxy.url),
               # Start as soon as the codecs are known. By default FFmpeg inspects
               # 5 s of a raw live stream first, which would add 5 s to the startup
               # time and hide early stalls. The upper bound covers joining a
               # channel long before its next keyframe.
               "-analyzeduration", "10000000", "-fpsprobesize", "0",
               *(["-scan_all_pmts", "0"] if raw_ts else []),
               "-t", str(cfg.sample_seconds), "-i", url,
               # -copyinkf keeps what arrives before the first keyframe. The tiny
               # interleave delta stops FFmpeg from holding packets back, which
               # would look like late delivery.
               "-sn", "-dn", "-c", "copy", "-copyinkf", "-max_interleave_delta", "1",
               "-flush_packets", "1", "-f", "framecrc", "pipe:1",
               "-sn", "-dn", "-vf", "showinfo=checksum=0", "-f", "null", "-"]
        try:
            proc = await asyncio.create_subprocess_exec(
                *cmd, env=_child_env(proxy.url), limit=_MAX_LINE,
                stdin=asyncio.subprocess.DEVNULL,
                stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
        except FileNotFoundError:
            trial.error = FFMPEG_MISSING
            return trial, False
        assert proc.stdout and proc.stderr
        launched = time.monotonic()
        readers = asyncio.gather(_read_lines(proc.stdout, cap.on_stdout),
                                 _read_lines(proc.stderr, cap.on_stderr))
        first = asyncio.create_task(cap.first_packet.wait())
        timed_out = False
        try:
            await asyncio.wait({first, readers}, timeout=cfg.timeout_seconds,
                               return_when=asyncio.FIRST_COMPLETED)
            if not first.done() and not readers.done():
                timed_out = True
            else:
                left = launched + cfg.timeout_seconds + cfg.sample_seconds - time.monotonic()
                done, _ = await asyncio.wait({readers}, timeout=max(0.1, left))
                timed_out = not done
            ended_at = time.monotonic()
        finally:
            first.cancel()
            await _stop(proc)
            readers.cancel()
            await asyncio.gather(first, readers, return_exceptions=True)
        await proc.wait()
        _evaluate(trial, cap, cfg, proxy, ended_at, timed_out)
    return trial, any("scan_all_pmts" in e for e in cap.errors)


def _evaluate(trial: Trial, cap: _Capture, cfg: BenchmarkConfig, proxy: EgressProxy,
              ended_at: float, timed_out: bool) -> None:
    trial.connect_s = proxy.connect_s
    trial.container = cap.container
    message = redact_text("; ".join(cap.errors[:3]))[:300]

    main = next((i for kind in ("video", "audio")
                 for i, k in cap.kind.items() if k == kind and cap.packets.get(i)), None)
    if main is None:
        trial.error = (f"no media received within {cfg.timeout_seconds:g}s" if timed_out
                       else proxy.refusal or explain(message) or "no media received")
        return
    has_video = cap.kind[main] == "video"
    for i, k in cap.kind.items():
        if k == "video" and trial.video_codec is None:
            trial.video_codec = cap.codec.get(i)
        elif k == "audio" and trial.audio_codec is None:
            trial.audio_codec = cap.codec.get(i)

    timeline, gaps = media_timeline(cap.packets[main])
    trial.media_s = round(timeline[-1][1], 3)
    if has_video:
        if cap.first_frame_at is not None and proxy.first_request_at is not None:
            trial.startup_s = round(cap.first_frame_at - proxy.first_request_at, 3)
            # Split that wait into waiting for media, then decoding it. The two
            # are derived from timestamps already captured; they sum to startup.
            first_packet_at = min(p.arrived for ps in cap.packets.values() for p in ps)
            trial.ttfb_s = round(max(0.0, first_packet_at - proxy.first_request_at), 3)
            trial.decode_delay_s = round(max(0.0, cap.first_frame_at - first_packet_at), 3)
        else:
            trial.unknown["startup"] = "no video frame could be decoded"
        if cap.size:
            trial.width, trial.height = cap.size
        else:
            trial.unknown["resolution"] = "no video frame could be decoded"
    else:
        trial.unknown["startup"] = trial.unknown["resolution"] = "audio-only channel"

    if trial.media_s < cfg.sample_seconds / 2:
        reason = f"only {trial.media_s:.1f}s of {cfg.sample_seconds:g}s received"
        trial.unknown.update(bitrate=reason, stability=reason)
        trial.error = reason + (f": {message}" if message else "")
        return

    size = sum(p.size for ps in cap.packets.values() for p in ps)
    trial.bitrate_kbps = round(size * 8 / trial.media_s / 1000, 1)
    if has_video:
        trial.fps = round(len(cap.packets[main]) / trial.media_s, 2)
    finished = not timed_out
    # FFmpeg prints the very last packet only when it exits, so that packet's
    # arrival time is unknown.
    arrivals = timeline[:-1] if finished and len(timeline) > 1 else timeline
    played = simulate_player(
        arrivals, ended_at, finished, min(cfg.playback_buffer_seconds, cfg.sample_seconds / 2))
    trial.stalls, trial.stall_ratio = played.count, played.ratio
    trial.longest_stall_s, trial.recoveries = played.longest_s, played.recoveries
    if trial.stalls and cap.cpu_ratio is not None and cap.cpu_ratio >= _CPU_LIMIT:
        trial.stalls = trial.stall_ratio = trial.longest_stall_s = trial.recoveries = None
        trial.unknown["stability"] = "this computer was too busy to measure stalls"
    cut = finished and trial.media_s < cfg.sample_seconds * 0.95 and cap.network_error_after_start
    trial.interruptions = gaps + int(cut)
    trial.decode_errors = cap.decode_errors
    trial.complete = not has_video or cap.first_frame_at is not None
    if not trial.complete:
        trial.error = message or "no video frame could be decoded"


def ffmpeg_missing() -> bool:
    return shutil.which("ffmpeg") is None


async def probe_stream(url: str, cfg: BenchmarkConfig,
                       policy: NetworkPolicy = NetworkPolicy()) -> ProbeResult:
    """Repeat the trial and combine the repeats into one channel result."""
    result = ProbeResult(url=url)
    try:
        _, host, port = parse_http_url(url)
        # The proxy enforces the policy on every connection; this check only
        # gives a clear message before launching anything.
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

    trials: list[Trial] = []
    for n in range(cfg.repeats):
        if n:
            await asyncio.sleep(cfg.repeat_pause_seconds)
        trials.append(await run_trial(url, cfg, policy))
        if n == 1 and not any(t.media_s for t in trials):
            break                               # dead: do not keep hammering it
    combine_trials(result, trials, cfg)
    return result


def combine_trials(result: ProbeResult, trials: list[Trial], cfg: BenchmarkConfig) -> None:
    need = min(cfg.min_valid_repeats, cfg.repeats)
    good = [t for t in trials if t.complete]
    result.repeats_done, result.repeats_ok = len(trials), len(good)
    if len(good) >= need:
        result.status = TestStatus.STREAM_TESTED
    elif any(t.media_s for t in trials):
        result.status = TestStatus.SOURCE_REACHABLE
    else:
        result.status = TestStatus.TEST_FAILED
    result.error = next((t.error for t in reversed(trials) if t.error), None)

    def collect(metric: str, attr: str, how=median) -> Optional[float]:
        values = [v for t in trials if (v := getattr(t, attr)) is not None]
        if len(values) < need:
            result.unknown[metric] = next(
                (t.unknown[metric] for t in trials if metric in t.unknown),
                f"measured in {len(values)} of {len(trials)} repeats, {need} needed")
            return None
        result.stats[attr] = summarize(values)
        return round(how(values), 4)

    result.connect_s = collect("connect", "connect_s")
    result.time_to_first_frame_s = collect("startup", "startup_s")
    result.ttfb_s = collect("startup", "ttfb_s")
    result.decode_delay_s = collect("startup", "decode_delay_s")
    result.avg_bitrate_kbps = collect("bitrate", "bitrate_kbps")
    height = collect("resolution", "height")
    if height is not None:
        shown = min((t for t in trials if t.height), key=lambda t: abs(t.height - height))
        result.width, result.height = shown.width, shown.height
    # Means, not medians: a stall in one repeat out of three must still count.
    result.buffering_events = collect("stability", "stalls", fmean)
    result.rebuffer_ratio = collect("stability", "stall_ratio", fmean)
    result.longest_stall_s = collect("stability", "longest_stall_s", max)
    result.recoveries = collect("stability", "recoveries", fmean)
    result.interruptions = collect("stability", "interruptions", fmean)
    result.playback_errors = collect("stability", "decode_errors", fmean)
    for t in trials:
        for attr in ("fps", "video_codec", "audio_codec", "container"):
            if getattr(result, attr) is None:
                setattr(result, attr, getattr(t, attr))
