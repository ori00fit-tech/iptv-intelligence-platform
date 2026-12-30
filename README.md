# IPTV Intelligence `v0.2.0`

A **local-first** IPTV and streaming-quality analysis platform. It imports
playlists you own or are authorized to test, measures real stream quality with
**FFmpeg/FFprobe**, ranks sources with a transparent weighted score, and shows
everything in a dark web dashboard — with **live benchmark progress** — that you
can open from your computer **and your phone** on the same network.

See [CHANGELOG.md](CHANGELOG.md) for what's new in 0.2.0.

> **Scope & ethics.** This tool does **not** connect to, authenticate against,
> or enumerate shared Stalker/portal + MAC subscription lists. It benchmarks
> streams you own or are explicitly authorized to test. It never fabricates
> measurements. Passwords, tokens, stream paths and MAC addresses are removed
> from the API, dashboard, logs and reports. Imported stream URLs **are** kept
> in the local database, unencrypted for now, because benchmarks need them. The offline inventory feature only parses a text list
> you already have and shows it **masked** — it performs no network access.

---

## Features

| Area | What it does |
|------|--------------|
| Import | Parses extended **M3U/M3U8** playlists (paste, file, or **URL**); deduplicates by URL |
| Secure URL import | Fetches authorized http/https playlists with **SSRF protection** (blocks loopback/private/link-local/metadata), size + timeout caps, redirect revalidation, no credential logging |
| Categorize | Classifies channels by **content type, country, language** (Sports, Football, Movies, Series, Documentaries, News, Kids, Arabic, Moroccan, French, English, International) |
| Benchmark | FFprobe + short FFmpeg read per stream: **time-to-first-frame, bitrate, resolution, fps, codecs, playback errors, buffering** |
| Live progress | **Real-time SSE** per-channel events with **pause / resume / cancel** and a progress bar |
| Concurrency | Async engine with **strict concurrency limit, timeouts, retries**; configurable sample size |
| Ranking | **Weighted 0–100 score**; sources missing critical metrics are marked `INCOMPLETE` (no fabricated score); best overall / sports / movies-series / Arabic / fastest / most stable |
| Dashboard | Responsive dark UI (**desktop + phone**) with tabs, search/sort, **run history** and side-by-side **comparison** |
| Offline inventory | Masked, network-free parsing of a portal/MAC dump (record count, duplicate portals, expiry status) |
| Export | **CSV, JSON, PDF** reports — no secrets included |

## Result states (never fabricated)

`NOT_TESTED` · `SOURCE_REACHABLE` · `STREAM_TESTED` · `EXPIRED` · `TEST_FAILED` · `INCOMPLETE`

---

## Requirements

- **Python 3.11+**
- **FFmpeg / FFprobe** on your `PATH`
  - macOS: `brew install ffmpeg`
  - Ubuntu/Debian: `sudo apt install ffmpeg`
  - Windows: download from ffmpeg.org and add `bin` to `PATH`

## Install & run

```bash
cd iptv-intelligence
python -m venv .venv && source .venv/bin/activate      # Windows: .venv\Scripts\activate
pip install -r requirements.txt
python run.py
```

Then open:

- On this computer: **http://localhost:8000**
- From your phone (same Wi-Fi): **http://<your-computer-LAN-IP>:8000**
  (find it with `ipconfig` on Windows or `ip addr` / `ifconfig` on macOS/Linux)

Every device, including this computer, must be paired once with the PIN printed
in the terminal. A PIN works for one device; the next one is then printed.

## Security notes

- Sessions last 30 days, or 7 days without use. Revoke a device in the
  **Devices** tab, or all of them with `python run.py --revoke-all-devices`.
- Traffic is plain HTTP unless you set `ssl_certfile` and `ssl_keyfile`. On
  Wi-Fi you do not trust, others could capture the PIN or session cookie.
- Do not expose the port to the internet or forward it on your router.
- Private addresses are blocked for imports and streams. To test your own LAN
  server, list its exact `IP:port` under `network` in `config.yaml`.
- Only `http`/`https` streams are tested (not RTMP, RTSP or UDP), and system
  proxy settings are ignored, so that every connection can be checked.

A sample playlist of public test streams is in `samples/sample.m3u`.

## Configuration

Edit `config.yaml` — server host/port, benchmark concurrency/timeouts/sample
size, and scoring weights (validated to sum to 1.0 on startup).

## Scoring weights (default)

| Component | Weight |
|-----------|--------|
| Source reliability (reachable ratio) | 15% |
| Stream startup (time to first frame) | 20% |
| Average bitrate | 20% |
| Resolution | 15% |
| Stability (playback errors) | 20% |
| Content & language coverage | 10% |

If any critical metric (startup, bitrate, resolution, stability) is missing,
the source is `INCOMPLETE` and receives **no** score.

## API

| Method | Path | Purpose |
|--------|------|---------|
| GET | `/api/dashboard` | Summary + ranked sources |
| GET | `/api/sources` | List imported sources |
| POST | `/api/sources/import` | Import playlist (`label`, `playlist_text` or `file`) |
| POST | `/api/sources/import_url` | Import from URL (`label`, `url`) — SSRF-protected |
| POST | `/api/sources/{id}/benchmark` | Start a **live** benchmark job → returns `job_id` |
| POST | `/api/sources/{id}/benchmark/sync` | Blocking benchmark (no live progress) |
| GET | `/api/jobs/{id}` | Job snapshot (+ result when finished) |
| GET | `/api/jobs/{id}/events` | **SSE** live event stream |
| POST | `/api/jobs/{id}/pause\|resume\|cancel` | Control a running job |
| GET | `/api/sources/{id}/channels` | Channels for a source |
| GET | `/api/sources/{id}/history` | Past benchmark runs |
| DELETE | `/api/sources/{id}` | Remove a source |
| POST | `/api/inventory` | Offline masked inventory (`text` or `file`) |
| GET | `/api/export?format=csv\|json\|pdf` | Download report |

## Project layout

```
iptv-intelligence/
├─ app/
│  ├─ main.py            FastAPI app + routes
│  ├─ service.py         import → categorize → benchmark → score → persist
│  ├─ jobs.py            live benchmark job manager + SSE fan-out
│  ├─ config.py          config load + validation + logging
│  ├─ database.py        SQLite persistence (sources, channels, runs)
│  ├─ models.py          data models + result states
│  ├─ categorize.py      content/country/language classification
│  ├─ export.py          CSV / JSON / PDF
│  ├─ net/
│  │  └─ safe_fetch.py   SSRF-hardened URL fetcher
│  ├─ parsers/
│  │  ├─ m3u.py          playlist parser + dedup
│  │  └─ inventory.py    OFFLINE masked portal/MAC inventory (no network)
│  ├─ analysis/
│  │  ├─ probe.py        FFprobe/FFmpeg stream measurement
│  │  ├─ benchmark.py    async engine + JobControl (pause/resume/cancel)
│  │  └─ scoring.py      weighted ranking + INCOMPLETE gate
│  └─ static/            responsive dark dashboard (index.html, style.css, app.js)
├─ tests/                pytest suite
├─ samples/              sample.m3u (public test streams)
├─ config.yaml
├─ requirements.txt
├─ CHANGELOG.md
└─ run.py
```

## Tests

```bash
pip install -r requirements-dev.txt
python -m pytest -q
```

## Notes on responsible use

Use IPTV Intelligence only with streams you own or are authorized to access
(your own servers, licensed feeds, public test streams, or sources a provider
has given you permission to test). It is a quality-assurance and monitoring
tool, not an access or credential-validation tool.
