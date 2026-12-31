"""Measurements checked against streams whose true values are known."""
import asyncio
import json
import socket
import subprocess
import time

import pytest

from app.analysis.benchmark import JobControl, benchmark_stream, pick_sample
from app.analysis.probe import combine_trials, probe_stream, run_trial
from app.analysis.scoring import channel_stability, score_source
from app.analysis.trace import Packet, Trial, media_timeline, simulate_player
from app.config import BenchmarkConfig, load_config
from app.models import Channel, ProbeResult, SourceResult, TestStatus
from app.net.policy import NetworkPolicy
from app.parsers.m3u import deduplicate, parse_m3u_text

CFG = BenchmarkConfig(sample_seconds=8, timeout_seconds=10, repeats=1)


def trial(url, cfg=CFG):
    port = int(url.split(":")[2].split("/")[0])
    return asyncio.run(run_trial(
        url, cfg, NetworkPolicy.from_config(True, [f"127.0.0.1:{port}"])))


@pytest.fixture(scope="module")
def media(tmp_path_factory):
    """8 s of 640x360 video as 2 s HLS segments and as one TS file."""
    d = tmp_path_factory.mktemp("media")
    subprocess.run(
        ["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "testsrc2=size=640x360:rate=25",
         "-f", "lavfi", "-i", "sine", "-t", "8", "-c:v", "libx264", "-preset", "ultrafast",
         "-g", "50", "-keyint_min", "50", "-sc_threshold", "0", "-c:a", "aac", "all.ts"],
        cwd=d, check=True, timeout=60)
    subprocess.run(["ffmpeg", "-v", "error", "-i", "all.ts", "-c", "copy", "-f", "hls",
                    "-hls_time", "2", "-hls_list_size", "0", "s.m3u8"], cwd=d, check=True, timeout=60)
    subprocess.run(["ffmpeg", "-v", "error", "-i", "all.ts", "-vn", "-c", "copy", "audio.ts"],
                   cwd=d, check=True, timeout=60)
    out = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "packet=size", "-of", "json",
                          "all.ts"], cwd=d, check=True, capture_output=True, text=True).stdout
    size = sum(int(p["size"]) for p in json.loads(out)["packets"])
    return d, size * 8 / 8 / 1000              # true audio+video kbps


def delayed(path, seconds):
    def route(h):
        time.sleep(seconds)
        data = path.read_bytes()
        h.send_response(200)
        h.send_header("Content-Length", str(len(data)))
        h.end_headers()
        h.wfile.write(data)
    return route


def paced(path, speed, stop_after=1.0):
    """Send a TS file like a live channel: each packet leaves at the time given
    by its own timestamp, divided by `speed`."""
    out = subprocess.run(["ffprobe", "-v", "quiet", "-show_entries", "packet=dts_time,pos",
                          "-of", "json", str(path)], check=True, capture_output=True, text=True)
    packets = [(float(p["dts_time"]), int(p["pos"]))
               for p in json.loads(out.stdout)["packets"] if "pos" in p and "dts_time" in p]
    start = min(t for t, _ in packets)
    schedule = sorted((t - start, pos) for t, pos in packets)

    def route(h):
        data = path.read_bytes()
        end = int(len(data) * stop_after)
        h.send_response(200)
        h.end_headers()
        t0, sent = time.monotonic(), 0
        for media_time, pos in schedule:
            time.sleep(max(0.0, t0 + media_time / speed - time.monotonic()))
            if sent < pos <= end:
                h.wfile.write(data[sent:pos])
                sent = pos
        h.wfile.write(data[sent:end])
    return route


# --- bitrate ---

def test_hls_bitrate_matches_the_real_value(serve, media):
    """v0.2.0 reported 0.1 kbps for a stream like this."""
    folder, true_kbps = media
    t = trial(serve(folder=folder).base + "/s.m3u8")
    assert t.complete and t.error is None
    assert t.bitrate_kbps == pytest.approx(true_kbps, rel=0.03)
    assert (t.width, t.height, t.video_codec, t.audio_codec) == (640, 360, "h264", "aac")
    assert t.fps == pytest.approx(25, rel=0.02)
    assert (t.stalls, t.stall_ratio, t.interruptions, t.decode_errors) == (0, 0.0, 0, 0)


def test_slow_delivery_does_not_change_the_bitrate(serve, media):
    folder, true_kbps = media
    t = trial(serve({"/s1.ts": delayed(folder / "s1.ts", 1.5)}, folder).base + "/s.m3u8")
    assert t.bitrate_kbps == pytest.approx(true_kbps, rel=0.03)


# --- startup / latency ---

def test_startup_includes_media_delay_but_latency_does_not(serve, media):
    folder, _ = media
    fast = trial(serve(folder=folder).base + "/s.m3u8")
    slow = trial(serve({"/s0.ts": delayed(folder / "s0.ts", 1.0)}, folder).base + "/s.m3u8")
    assert slow.startup_s - fast.startup_s == pytest.approx(1.0, abs=0.25)
    assert fast.connect_s < 0.1 and slow.connect_s < 0.1


def test_connection_latency_is_measured(serve, media, monkeypatch):
    folder, _ = media
    real = socket.getaddrinfo

    def slow_dns(*a, **k):
        time.sleep(0.4)
        return real(*a, **k)
    base = serve(folder=folder).base
    monkeypatch.setattr(socket, "getaddrinfo", slow_dns)
    t = trial(base + "/s.m3u8")
    assert t.connect_s == pytest.approx(0.4, abs=0.15)
    assert t.startup_s > t.connect_s


# --- buffering ---

def test_known_stall_is_measured(serve, media):
    """4 s are buffered, then the next segment takes 5.5 s: a 1.5 s stall."""
    folder, _ = media
    t = trial(serve({"/s2.ts": delayed(folder / "s2.ts", 5.5)}, folder).base + "/s.m3u8")
    assert t.stalls == 1
    assert t.stall_ratio == pytest.approx(1.5 / (1.5 + 8), abs=0.03)
    assert t.recoveries == 1                               # it resumed after the stall
    assert 0.8 < t.longest_stall_s < 2.5                   # the one stall, ~1.5 s


@pytest.mark.parametrize("speed,stalls", [(1.0, False), (0.6, True)])
def test_live_pacing(serve, media, speed, stalls):
    folder, _ = media
    t = trial(serve({"/live": paced(folder / "all.ts", speed)}).base + "/live")
    if stalls:                              # 8 s of media needs about 13.3 s
        assert t.stalls >= 1 and 0.2 < t.stall_ratio < 0.45
        assert t.recoveries >= 1 and t.longest_stall_s > 0   # it kept recovering
        assert t.startup_s < 2.5             # not the 8 s FFmpeg takes by default
    else:
        assert (t.stalls, t.stall_ratio) == (0, 0.0)
        assert (t.recoveries, t.longest_stall_s) == (0, 0.0)
        assert t.startup_s < 1.0


def test_simulated_player_edge_cases():
    burst = [(0.0, 2.0), (0.1, 8.0)]
    assert simulate_player(burst, 0.1, True, 2) == (0, 0.0, 0.0, 0)
    # Only 1 s arrives, then nothing for 6 s: starts at 2, dry at 3, resumes at 6.
    s = simulate_player([(0.0, 1.0), (6.0, 9.0)], 6.0, True, 2)
    assert s.count == 1 and s.ratio == pytest.approx(3 / (3 + 9), abs=0.001)
    assert s.recoveries == 1 and s.longest_s == pytest.approx(3.0, abs=0.001)  # recovered at t=6
    # The stream dries up after 2 s and is abandoned at t=10.
    s = simulate_player([(0.0, 2.0)], 10.0, False, 2)
    assert s.count == 1 and s.ratio == pytest.approx(8 / 10)
    assert s.recoveries == 0 and s.longest_s == pytest.approx(8.0)  # never recovered




# --- interruptions / errors ---

def test_missing_segment_is_an_interruption(serve, media):
    folder, true_kbps = media
    t = trial(serve({"/s1.ts": (404, {}, b"")}, folder).base + "/s.m3u8")
    assert t.interruptions == 1
    assert t.bitrate_kbps == pytest.approx(true_kbps, rel=0.1)


def test_corrupt_media_gives_decode_errors(serve, media):
    folder, _ = media
    data = bytearray((folder / "s1.ts").read_bytes())
    for i in range(40, len(data) - 188, 188 * 7):
        data[i:i + 100] = b"\xaa" * 100
    t = trial(serve({"/s1.ts": (200, {}, bytes(data))}, folder).base + "/s.m3u8")
    assert t.decode_errors > 0


def test_short_or_silent_streams_are_unknown_not_zero(serve, media):
    folder, _ = media
    srv = serve({"/cut": paced(folder / "all.ts", 20, stop_after=0.25),
                 "/hang": delayed(folder / "all.ts", 4)}, folder)
    cut = trial(srv.base + "/cut")
    assert cut.bitrate_kbps is cut.stalls is cut.decode_errors is None
    assert not cut.complete and "received" in cut.unknown["bitrate"]
    hang = trial(srv.base + "/hang", BenchmarkConfig(sample_seconds=2, timeout_seconds=1, repeats=1))
    assert hang.stalls is hang.decode_errors is hang.startup_s is None
    assert "no media received" in hang.error


@pytest.mark.parametrize("path,source", [("/channel", "s.m3u8"), ("/x.m3u8", "all.ts")])
def test_misleading_url_extension(serve, media, path, source):
    folder, true_kbps = media
    route = (200, {"Content-Type": "application/vnd.apple.mpegurl"} if source == "s.m3u8" else {},
             (folder / source).read_bytes())
    t = trial(serve({path: route}, folder).base + path)
    assert t.complete and t.bitrate_kbps == pytest.approx(true_kbps, rel=0.03)


def test_audio_only_channel(serve, media):
    t = trial(serve(folder=media[0]).base + "/audio.ts")
    assert t.complete and t.bitrate_kbps > 0 and t.audio_codec == "aac"
    assert t.startup_s is t.height is None
    assert t.unknown["resolution"] == "audio-only channel"


def test_stalls_are_unknown_when_this_computer_is_the_bottleneck(serve, media, monkeypatch):
    import app.analysis.probe as probe
    monkeypatch.setattr(probe, "_CPU_LIMIT", 0.0)
    folder, _ = media
    t = trial(serve({"/s2.ts": delayed(folder / "s2.ts", 5.5)}, folder).base + "/s.m3u8")
    assert t.stalls is None and "too busy" in t.unknown["stability"]


def test_joining_in_the_middle_of_a_long_gop(serve, media, tmp_path):
    """Live joins rarely land on a keyframe. The undecodable lead-in must not
    count as errors, and size and audio must still be found."""
    subprocess.run(
        ["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "testsrc2=size=640x360:rate=25",
         "-f", "lavfi", "-i", "sine", "-t", "14", "-c:v", "libx264", "-preset", "ultrafast",
         "-g", "100", "-sc_threshold", "0", "-c:a", "aac", "g.ts"],
        cwd=tmp_path, check=True, timeout=60)
    data = (tmp_path / "g.ts").read_bytes()
    cut = len(data) // 14 // 188 * 188                       # about 1 s in
    (tmp_path / "mid.ts").write_bytes(data[cut:])
    live = trial(serve({"/ch": paced(tmp_path / "mid.ts", 1)}).base + "/ch")
    assert live.startup_s == pytest.approx(3.0, abs=0.7)     # when the keyframe arrives
    assert (live.height, live.decode_errors, live.stalls) == (360, 0, 0)
    assert live.media_s > 7.5            # media before the keyframe counts too
    # FFmpeg holds the copied lead-in until a keyframe, so the wait for usable
    # media (ttfb) dominates and decoding the first frame is quick.
    assert live.decode_delay_s < 1.0
    assert live.ttfb_s > 1.5
    assert live.ttfb_s + live.decode_delay_s == pytest.approx(live.startup_s, abs=0.01)
    t = trial(serve(folder=tmp_path).base + "/mid.ts")
    assert t.complete and t.height == 360 and t.audio_codec == "aac"
    assert (t.decode_errors, t.interruptions, t.stalls) == (0, 0, 0)


def test_media_timeline_gaps_and_resets():
    def pk(dts):
        return Packet(0.0, dts, 0.04, 1)
    steady = [i * 0.04 for i in range(50)]
    tl, gaps = media_timeline([pk(d) for d in steady + [d + 6 for d in steady]])
    assert gaps == 1 and tl[-1][1] == pytest.approx(4.0)
    tl, gaps = media_timeline([pk(d + 100) for d in steady] + [pk(d) for d in steady])
    assert gaps == 0 and tl[-1][1] == pytest.approx(4.0)


# --- repeats ---

def good(**kw):
    return Trial(**{**dict(media_s=8, startup_s=1.0, bitrate_kbps=5000, height=720, width=1280,
                           connect_s=.1, stalls=0, stall_ratio=0.0, longest_stall_s=0.0,
                           recoveries=0, interruptions=0, decode_errors=0, complete=True), **kw})


def test_repeats_are_combined():
    cfg = BenchmarkConfig(repeats=3, min_valid_repeats=2)
    r = ProbeResult(url="x")
    combine_trials(r, [good(startup_s=1.0),
                       good(startup_s=9.0, stalls=3, stall_ratio=.3, longest_stall_s=2.0,
                            recoveries=2),
                       good(startup_s=1.2)], cfg)
    assert r.time_to_first_frame_s == 1.2                    # median ignores one outlier
    assert r.stats["startup_s"] == {"n": 3, "median": 1.2, "min": 1.0, "max": 9.0, "stdev": 4.562}
    assert r.rebuffer_ratio == pytest.approx(0.1)            # but a stall still counts
    assert r.longest_stall_s == 2.0                          # the worst single stall, not averaged
    assert r.recoveries == pytest.approx(2 / 3, abs=1e-3)    # averaged across repeats
    assert (r.status, r.repeats_ok) == (TestStatus.STREAM_TESTED, 3)


def test_too_few_valid_repeats_is_unknown():
    cfg = BenchmarkConfig(repeats=3, min_valid_repeats=2)
    r = ProbeResult(url="x")
    combine_trials(r, [good(), Trial(error="x"), Trial(error="boom")], cfg)
    assert r.status == TestStatus.SOURCE_REACHABLE
    assert r.avg_bitrate_kbps is r.rebuffer_ratio is r.time_to_first_frame_s is None
    assert r.unknown["bitrate"] == "measured in 1 of 3 repeats, 2 needed"


def test_repeats_really_play_the_stream_again(serve, media):
    srv = serve(folder=media[0])
    cfg = BenchmarkConfig(sample_seconds=4, timeout_seconds=8, repeats=3, repeat_pause_seconds=0)
    r = asyncio.run(probe_stream(srv.base + "/s.m3u8", cfg,
                                 NetworkPolicy.from_config(True, [f"127.0.0.1:{srv.port}"])))
    assert srv.hits.count("/s.m3u8") == 3
    assert r.repeats_ok == 3 and r.stats["bitrate_kbps"]["n"] == 3


def test_cancel_stops_a_running_probe_at_once(serve):
    srv = serve({"/hang": lambda h: time.sleep(5)})
    control = JobControl()

    async def run():
        async def emit(ev):
            if ev["type"] == "channel_start":
                asyncio.get_running_loop().call_later(0.5, control.cancel)
        return await benchmark_stream(
            [Channel(name="c", url=srv.base + "/hang")], CFG, control, emit,
            policy=NetworkPolicy.from_config(True, [f"127.0.0.1:{srv.port}"]))
    t0 = time.monotonic()
    assert asyncio.run(run()) == []
    assert time.monotonic() - t0 < 2


# --- scoring gate ---

def channel(**kw):
    return ProbeResult(**{**dict(
        url="x", status=TestStatus.STREAM_TESTED, time_to_first_frame_s=1.0,
        avg_bitrate_kbps=8000, height=1080, rebuffer_ratio=0.0, interruptions=0,
        playback_errors=0, repeats_done=3, repeats_ok=3), **kw})


def score(probes, total=500):
    return score_source(SourceResult("s", "s", channels_total=total), probes,
                        load_config("config.yaml").scoring)


def test_no_score_from_one_good_channel_in_ten():
    """v0.2.0 gave 90/100 here."""
    out = score([channel()] + [channel(avg_bitrate_kbps=None, height=None)] * 9)
    assert (out.status, out.score) == (TestStatus.INCOMPLETE, None)
    assert out.coverage["ratio"] == 0.1 and "1 of 10" in out.notes[0]


def test_coverage_threshold():
    dead = ProbeResult(url="x", status=TestStatus.TEST_FAILED, repeats_done=2)
    refused = ProbeResult(url="x", status=TestStatus.NOT_TESTED)
    assert score([channel()] * 7 + [dead] * 3).score is not None
    assert score([channel()] * 6 + [dead] * 4).score is None
    assert score([channel()] * 6 + [refused] * 4).score is None
    assert score([channel()] * 2).score is None              # 2 of 500 is too few
    assert score([channel()] * 2, total=2).score is not None # the whole source
    assert score([]).score is None


@pytest.mark.parametrize("missing", [
    "time_to_first_frame_s", "avg_bitrate_kbps", "height", "rebuffer_ratio", "playback_errors"])
def test_every_critical_metric_is_required(missing):
    assert score([channel(**{missing: None})] * 10).score is None


def test_bad_playback_lowers_the_score():
    assert channel_stability(channel()) == 1
    assert channel_stability(channel(rebuffer_ratio=0.05)) == pytest.approx(0.5)
    assert score([channel(rebuffer_ratio=0.1)] * 5).score < score([channel()] * 5).score - 15


# --- sampling / reporting ---

def test_sample_is_spread_and_case_sensitive_urls_are_kept():
    chans = [Channel(name=str(i), url=str(i)) for i in range(100)]
    assert [c.name for c in pick_sample(chans, 4)] == ["0", "25", "50", "75"]
    assert pick_sample(chans, None) == chans
    assert deduplicate(parse_m3u_text("http://h/AbC\nhttp://h/abc\nhttp://h/abc"))[1] == 1


def test_reports_say_unknown():
    from app import export
    row = export.to_csv([{"label": "a", "metrics": {"avg_startup_s": 0}}]).splitlines()[1]
    assert row.split(",")[7:9] == ["0", "UNKNOWN"]


# --- A3.3: wider accuracy proofs (measurement engine unchanged) ---

def _true_kbps(path, seconds=8.0):
    out = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "packet=size", "-of",
                          "json", str(path)], check=True, capture_output=True, text=True).stdout
    return sum(int(p["size"]) for p in json.loads(out)["packets"]) * 8 / seconds / 1000


@pytest.fixture(scope="module")
def vbr(tmp_path_factory):
    """8 s whose bitrate swings (still scene then busy scene), one TS file."""
    d = tmp_path_factory.mktemp("vbr")
    subprocess.run(
        ["ffmpeg", "-v", "error",
         "-f", "lavfi", "-i", "color=c=black:size=640x360:rate=25:duration=4",
         "-f", "lavfi", "-i", "testsrc2=size=640x360:rate=25:duration=4",
         "-filter_complex", "[0:v][1:v]concat=n=2:v=1[v]", "-map", "[v]",
         "-c:v", "libx264", "-preset", "ultrafast", "-crf", "18", "-g", "50", "vbr.ts"],
        cwd=d, check=True, timeout=60)
    return d, _true_kbps(d / "vbr.ts")


@pytest.fixture(scope="module")
def dash(tmp_path_factory):
    """8 s packaged as DASH (one representation, numbered segments)."""
    d = tmp_path_factory.mktemp("dash")
    subprocess.run(
        ["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "testsrc2=size=640x360:rate=25",
         "-f", "lavfi", "-i", "sine", "-t", "8", "-c:v", "libx264", "-preset", "ultrafast",
         "-g", "50", "-keyint_min", "50", "-sc_threshold", "0", "-c:a", "aac",
         "-f", "dash", "-seg_duration", "2", "-use_template", "1", "-use_timeline", "0",
         "out.mpd"], cwd=d, check=True, timeout=60)
    return d, _true_kbps(d / "out.mpd")


@pytest.fixture(scope="module")
def multi_res(tmp_path_factory):
    """An HLS playlist that switches 640x360 -> 854x480 at a clean
    EXT-X-DISCONTINUITY, the way an ABR stream changes resolution."""
    d = tmp_path_factory.mktemp("mres")
    for name, size in (("a.ts", "640x360"), ("b.ts", "854x480")):
        subprocess.run(
            ["ffmpeg", "-v", "error", "-f", "lavfi", "-i",
             f"testsrc2=size={size}:rate=25:duration=4", "-c:v", "libx264",
             "-preset", "ultrafast", "-g", "50", name], cwd=d, check=True, timeout=60)
    (d / "mres.m3u8").write_text(
        "#EXTM3U\n#EXT-X-VERSION:3\n#EXT-X-TARGETDURATION:4\n#EXT-X-MEDIA-SEQUENCE:0\n"
        "#EXTINF:4.0,\na.ts\n#EXT-X-DISCONTINUITY\n#EXTINF:4.0,\nb.ts\n#EXT-X-ENDLIST\n")
    return d


def test_variable_bitrate_is_measured_not_declared(serve, vbr):
    folder, true_kbps = vbr
    t = trial(serve(folder=folder).base + "/vbr.ts")
    assert t.complete and t.error is None
    assert t.bitrate_kbps == pytest.approx(true_kbps, rel=0.05)   # from real bytes, not a header


def test_dash_stream_is_measured(serve, dash):
    folder, true_kbps = dash
    t = trial(serve(folder=folder).base + "/out.mpd")
    assert t.complete and t.error is None
    assert t.container and "dash" in t.container.lower()
    assert (t.width, t.height) == (640, 360)
    assert t.bitrate_kbps == pytest.approx(true_kbps, rel=0.06)


def test_resolution_change_mid_stream_is_handled(serve, multi_res):
    t = trial(serve(folder=multi_res).base + "/mres.m3u8")
    assert t.complete and t.error is None
    assert t.height == 360                           # the first decoded frame; documented
    assert t.media_s > 7.0                           # measurement keeps going past the switch
    assert t.stalls == 0 and t.interruptions == 0    # a clean switch is not a break
    assert (t.decode_errors or 0) <= 4               # at most a brief glitch as the decoder resets


def test_corrupted_middle_is_reported_honestly(serve, media):
    folder, true_kbps = media
    raw = bytearray((folder / "all.ts").read_bytes())
    for i in range(len(raw) // 2, len(raw) // 2 + 4000):   # damage a chunk in the middle
        raw[i] ^= 0xFF

    def route(h):
        h.send_response(200)
        h.send_header("Content-Length", str(len(raw)))
        h.end_headers()
        h.wfile.write(bytes(raw))

    t = trial(serve({"/bad.ts": route}).base + "/bad.ts")
    assert t.complete                                 # video still decodes
    assert (t.decode_errors or 0) > 0 or (t.interruptions or 0) > 0   # damage is reported
    assert t.bitrate_kbps is None or t.bitrate_kbps > 0              # never fabricated


# --- A3.1: startup broken into waiting (TTFB) and decoding ---

def test_startup_splits_into_ttfb_and_decode(serve, media):
    folder, _ = media
    t = trial(serve({"/s.m3u8": delayed(folder / "s.m3u8", 1.0)}, folder).base + "/s.m3u8")
    assert t.complete and t.startup_s is not None
    assert t.ttfb_s + t.decode_delay_s == pytest.approx(t.startup_s, abs=0.01)  # sum to startup
    assert t.ttfb_s >= 0.9                       # the 1 s before any media is TTFB, not decoding
    assert 0 <= t.decode_delay_s < 0.8           # decoding the first frame is the small remainder
    assert t.ttfb_s >= (t.connect_s or 0)        # connecting is part of the wait for the first byte


def test_startup_breakdown_is_unknown_for_audio_only(serve, media):
    folder, _ = media
    t = trial(serve(folder=folder).base + "/audio.ts")
    assert t.complete and t.startup_s is None
    assert t.ttfb_s is None and t.decode_delay_s is None


def test_startup_breakdown_is_combined():
    cfg = BenchmarkConfig(repeats=2, min_valid_repeats=2, sample_seconds=4)
    common = dict(media_s=4, complete=True, bitrate_kbps=1000, stalls=0, stall_ratio=0.0,
                  interruptions=0, decode_errors=0, width=640, height=360)
    ts = [Trial(startup_s=1.0, ttfb_s=0.7, decode_delay_s=0.3, **common),
          Trial(startup_s=1.2, ttfb_s=0.9, decode_delay_s=0.3, **common)]
    r = ProbeResult(url="x")
    combine_trials(r, ts, cfg)
    assert r.ttfb_s == pytest.approx(0.8) and r.decode_delay_s == pytest.approx(0.3)
    assert r.stats["ttfb_s"]["median"] == pytest.approx(0.8)
