# IPTV Intelligence `v0.2.1`

A **local-first** IPTV and streaming-quality analysis platform. It imports
playlists you own or are authorized to test, measures real stream quality with
**FFmpeg/FFprobe**, ranks sources with a transparent weighted score, and shows
everything in a dark web dashboard — with **live benchmark progress** — that you
can open from your computer **and your phone** on the same network.

[Installation on Windows, Linux and use from Android](docs/INSTALL.md) ·
[Secure use on your Wi-Fi](docs/NETWORK.md) · [Changes](CHANGELOG.md)

> **Scope & ethics.** This tool does **not** connect to, authenticate against,
> or enumerate shared Stalker/portal + MAC subscription lists. It benchmarks
> streams you own or are explicitly authorized to test. It never fabricates
> measurements. Passwords, tokens, stream paths and MAC addresses are removed
> from the API, dashboard, logs and reports. Imported stream URLs **are** kept
> in the local database, encrypted, because benchmarks need them.
> The offline inventory feature only parses a text list you already have and shows it **masked** — it performs no network access.

---

## Features

| Area | What it does |
|------|--------------|
| Import | Parses extended **M3U/M3U8** playlists (paste, file, or **URL**); deduplicates by URL |
| Secure URL import | Fetches authorized http/https playlists with **SSRF protection** (blocks loopback/private/link-local/metadata), size + timeout caps, redirect revalidation, no credential logging |
| Categorize | Classifies channels by **content type, country, language** (Sports, Football, Movies, Series, Documentaries, News, Kids, Arabic, Moroccan, French, English, International) |
| Benchmark | Plays each stream several times with FFmpeg: **connection latency, time to first frame, real bitrate, resolution, stalls, interruptions, decode errors** |
| Live progress | **Real-time SSE** per-channel events with **pause / resume / cancel** and a progress bar |
| Concurrency | **Strict concurrency limit, timeouts, repeats**; sample spread over the whole playlist |
| Ranking | **Weighted 0–100 score**; sources without enough measurements are marked `INCOMPLETE` (no fabricated score); best overall / sports / movies-series / Arabic / fastest / most stable |
| Dashboard | Responsive dark UI (**desktop + phone**) with tabs, search/sort, **run history** and side-by-side **comparison** |
| Offline inventory | Masked, network-free parsing of a portal/MAC dump (record count, duplicate portals, expiry status) |
| Export | **CSV, JSON, PDF** reports — no secrets included |

## Result states (never fabricated)

`NOT_TESTED` · `SOURCE_REACHABLE` · `STREAM_TESTED` · `EXPIRED` · `TEST_FAILED` · `INCOMPLETE` · `LEGACY_UNTRUSTED`

---

## Requirements

- **Python 3.11+**
- **FFmpeg** on your `PATH`
- A computer with Linux or Windows. macOS should work but is not tested.

Recent FFmpeg versions refuse `https://` streams with an invalid certificate, older
ones (such as 6.1) play them. Compare sources with the same FFmpeg version.

## Install & run

Step-by-step instructions, including the phone and updating from v0.2.0, are in
[docs/INSTALL.md](docs/INSTALL.md). In short:

```bash
python -m venv .venv && source .venv/bin/activate      # Windows: .venv\Scripts\activate
pip install -r requirements.txt
python run.py
```

The window then shows the addresses for this computer and for your phone, and a PIN.
Every device, including this computer, is paired once with a PIN. A PIN works for
one device; the next one is then printed.

## Security notes

- Sessions last 30 days, or 7 days without use. Revoke a device in the
  **Settings** tab, or all of them with `python run.py --revoke-all-devices`.
- Traffic is plain HTTP unless you set up HTTPS ([how](docs/NETWORK.md)). On Wi-Fi
  you do not trust, others could capture the PIN or session cookie.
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
| Source reliability (share of repeats that played) | 15% |
| Stream startup (time to first frame) | 20% |
| Average bitrate | 20% |
| Resolution | 15% |
| Stability (worst of stalls, interruptions, decode errors) | 20% |
| Content & language coverage | 10% |

A score needs startup, bitrate, resolution **and** stability on at least 70% of
the sampled channels, and on at least 3 channels (or all of them, for smaller
playlists). Otherwise the source is `INCOMPLETE` and gets **no** score.

## How it measures

Each channel is played 3 times for 8 seconds, over one connection at a time.

| Metric | Meaning |
|--------|---------|
| Connect | DNS lookup + TCP connection. Says nothing about stream quality |
| Startup | First request to first *decoded* video frame; median of the repeats |
| Bitrate | Audio + video bytes received / seconds of media; not a declared value |
| Stalled % | Share of time a simulated player with a 2 s buffer would be frozen |
| Interruptions | Missing media or a broken transfer, per repeat |
| Errors | Decoder errors after the first frame, per repeat |

A value that could not be measured in at least 2 repeats is `UNKNOWN`, never 0.

Limits: results include your own network, so compare sources from the same place
at a similar time. Eight seconds cannot show problems that appear after minutes.
FFmpeg starts differently from a TV app, so use startup to compare sources, not
as the exact wait on your TV. Stalls before the first keyframe are not visible.

## Encryption and backups

- Stream URLs, and any other stored text containing credentials, are encrypted
  with AES-256-GCM. Channel names, categories and scores are not.
- The key is a file outside this folder, readable by your user only. Its path is
  printed when it is created: `~/.config/iptv-intelligence/secret.key` on Linux,
  `~/Library/Application Support/…` on macOS, `%APPDATA%\…` on Windows.
- This protects a copied or shared database or project folder. It does **not**
  protect against someone who can use your account on this computer.
- **If the key is lost, the saved URLs cannot be read.** Only a passphrase backup
  can bring them back, on this computer or another one.

```bash
python run.py --backup my.iptvbak      # asks for a passphrase of 10+ characters
python run.py --restore my.iptvbak     # stop the dashboard first
```

Both are also in the **Settings** tab. Over plain HTTP the passphrase crosses your
Wi-Fi unencrypted, so prefer the computer itself. **A forgotten passphrase cannot
be recovered.** Backups never include paired devices.

Restoring replaces everything, after saving the current data in `data/backups/`.
Those safety copies need this computer's key. They still contain sources you later
delete permanently, so remove old ones you no longer need.

**Upgrading from v0.2.0** encrypts the existing database at the first start, after
a safety copy has been written and checked. v0.2.0 cannot use it afterwards. To go
back, write a readable copy (not encrypted) and give it to v0.2.0 as its database:
`python run.py --decrypt-backup data/backups/before-encryption-….iptvbak old.db`
Old copies of the database and old log files are not touched: delete them yourself
if they contain credentials.

## Results from v0.2.0

They are kept exactly as stored and labelled `LEGACY_UNTRUSTED`. They appear in
the history but never in scores, rankings or "best" cards. Test the source again
to get a trusted result. Stored results can never be edited, by design.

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
| GET | `/api/sources/{id}/history?limit=&offset=` | Past results with their `trust` |
| GET | `/api/sources/{id}/history/{run}` | One past result, channel by channel |
| DELETE | `/api/sources/{id}` | Archive a source (results are kept) |
| GET | `/api/archive` | Archived sources |
| POST | `/api/archive/{id}/restore` | Restore an archived source |
| DELETE | `/api/archive/{id}` | Delete an archived source permanently |
| POST | `/api/backup` | Encrypted backup (`passphrase`) |
| POST | `/api/restore` | Replace all data (`file`, `passphrase`) |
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
│  ├─ database.py        SQLite persistence, encryption of stored credentials
│  ├─ crypto.py          field encryption + key file
│  ├─ backup.py          encrypted backups
│  ├─ auth.py            device pairing + sessions
│  ├─ security.py        Host/Origin checks, headers, body limits
│  ├─ redact.py          removes credentials from every output
│  ├─ models.py          data models + result states
│  ├─ categorize.py      content/country/language classification
│  ├─ export.py          CSV / JSON / PDF
│  ├─ net/
│  │  ├─ policy.py       which addresses may be contacted
│  │  ├─ egress.py       local proxy that checks every FFmpeg connection
│  │  └─ safe_fetch.py   SSRF-hardened URL fetcher
│  ├─ parsers/
│  │  ├─ m3u.py          playlist parser + dedup
│  │  └─ inventory.py    OFFLINE masked portal/MAC inventory (no network)
│  ├─ analysis/
│  │  ├─ probe.py        plays a stream with FFmpeg and combines repeats
│  │  ├─ trace.py        packet trace -> bitrate, gaps, stalls
│  │  ├─ benchmark.py    async engine + JobControl (pause/resume/cancel)
│  │  └─ scoring.py      weighted ranking + INCOMPLETE gate
│  └─ static/            responsive dark dashboard (index.html, style.css, app.js)
├─ docs/                 installation, network security
├─ tests/                pytest suite
├─ tools/                release ZIP, dependency check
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
python tools/build_zip.py     # release ZIP of the last commit, in dist/
```

## Notes on responsible use

Use IPTV Intelligence only with streams you own or are authorized to access
(your own servers, licensed feeds, public test streams, or sources a provider
has given you permission to test). It is a quality-assurance and monitoring
tool, not an access or credential-validation tool.
