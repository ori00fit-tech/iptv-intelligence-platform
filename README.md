# IPTV Intelligence `v0.4.0`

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
> from the API, dashboard, logs and reports. The one exception is the playlist of
> the best channels, which a player could not use otherwise; it is made only after
> you confirm. Imported stream URLs **are** kept
> in the local database, encrypted, because benchmarks need them.
> The offline inventory feature only parses a text list you already have and shows it **masked** — it performs no network access.

---

## Features

| Area | What it does |
|------|--------------|
| Import | Parses extended **M3U/M3U8** playlists (paste, file, or **URL**); deduplicates by URL |
| Secure URL import | Fetches authorized http/https playlists with **SSRF protection** (blocks loopback/private/link-local/metadata), size + timeout caps, redirect revalidation, no credential logging |
| Categorize | Classifies channels by **content type, country, language** (Sports, Football, Movies, Series, Documentaries, News, Kids, Arabic, Moroccan, French, English, International) |
| Benchmark | Plays each stream several times with FFmpeg: **connection latency, time to first frame** (split into TTFB + decode delay), **real bitrate, resolution, stalls** (count, ratio, worst stall, recoveries)**, interruptions, decode errors** |
| Live progress | **Real-time SSE** per-channel events with **pause / resume / cancel** and a progress bar |
| Concurrency | **Strict concurrency limit, timeouts, repeats**; sample spread over the whole playlist |
| Ranking | **Weighted 0–100 score**; sources without enough measurements are marked `INCOMPLETE` (no fabricated score); best overall / sports / movies-series / Arabic / fastest / most stable |
| Channels | Test one channel, a category, favorites, a search or what was never tested; a **score with a confidence level** for each channel |
| Versions | The HD, 4K and backup versions of a channel from all sources side by side, with **the best one and why** |
| Over time | Better, worse, slower or faster than before, and weak hours, only when it is unlikely to be chance |
| Cross-source | **Best source for each shared channel** — which subscription serves it best, the spread between them, and who serves the most channels best |
| Alerts | Flags sources whose **quality or availability has dropped** from their own history, using the same permutation test (never on too little history) |
| Monitoring | **Optional** periodic re-benchmarking (off by default), bounded so it never floods the network or crowds out a manual run |
| History digest | Per-source summary: run count, **availability**, latest/best/worst/average score, span and trend |
| Playlist updates | Give a source its newer playlist without losing its history |
| Dashboard | Responsive dark UI (**desktop + phone**), **keyboard-accessible tabs** (WAI-ARIA), with search/sort, **run history**, alerts and side-by-side **comparison** |
| Offline inventory | Masked, network-free parsing of a portal/MAC dump (per-record portal, IP, country, server timezone, expiry; record count, duplicate portals/MACs, expiry status) |
| Portal health check | **Opt-in, read-only** reachability check of a URL you authorize — DNS, TLS, HTTP status, latency and redirects, classified (reachable / auth required / access denied / service error / unreachable / unknown). Not a portal/Stalker/MAC checker; a success status is never proof the service works. Off until enabled in `config.yaml` |
| Channel Intelligence | Per-playlist dashboard: totals, distinct names, **duplicates**, channels missing a **logo/metadata**, distribution by **category / group / country / language**; channel table with **search, filters, sort, pagination** |
| Availability test | **Opt-in, bounded** per-channel check — **Available / Unavailable / Auth required / Timeout / Unknown**. An HTTP 200 is **never** proof of playback; media is confirmed only by a lightweight **FFprobe** metadata read (nothing downloaded or kept). Low concurrency, URL cap, retry limit, live progress, cancel. Off until enabled in `config.yaml` |
| Playlist comparison | Diff two imported playlists — **new / removed / metadata-changed / duplicate** channels, and availability changes when both were tested |
| Export | **CSV, JSON, PDF** reports — no secrets included. **M3U** of the best channels — **contains your credentials** |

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

## Channel scores

| Component | Weight |
|-----------|--------|
| Stability | 40% |
| Stream startup | 25% |
| Resolution | 20% |
| Average bitrate | 15% |

The result is multiplied by the share of attempts that played. It uses the newest
20 tests of the last 30 days. Settings: `scoring.channel` in `config.yaml`.

| Confidence | Needs |
|------------|-------|
| no score | fewer than 2 tests, or missing measurements |
| low | 2 tests |
| medium | 3 tests, at least an hour apart |
| high | 6 tests, at least an hour apart, one of them in the last 7 days |

- Results of chosen channels never change the source's own score, since hand-picked
  channels say nothing about the rest.
- Versions of a channel are found by name. Names that only might be the same, such
  as `AR| News 1` and `News 1`, are a question to you. Every answer can be undone.
- When versions are ordered, 5 points are taken off a low-confidence score and 2 off
  a medium one.
- "Over time" compares the last 7 days with up to 90 days before, and needs tests at
  4 separate times in each. A change must be at least 10 points, or 0.5 s and 25%
  for startup.
- If your own connection fails during a test, the channels are marked as failed.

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
One is also saved before each playlist update. Safety copies need this computer's key. They still contain sources you later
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
| POST | `/api/sources/import` | Import playlist (`label`, `playlist_text` or `file`), or update one (`source_id`, `confirm`) |
| POST | `/api/sources/import_url` | Import from URL (`label`, `url`) — SSRF-protected |
| POST | `/api/sources/{id}/benchmark` | Start a **live** benchmark job → returns `job_id`. Optional: `sample_size`, `select` (conditions as for channels, or `channel_id`) |
| POST | `/api/sources/{id}/benchmark/sync` | Blocking benchmark (no live progress) |
| GET | `/api/jobs/{id}` | Job snapshot (+ result when finished) |
| GET | `/api/jobs/{id}/events` | **SSE** live event stream |
| POST | `/api/jobs/{id}/pause\|resume\|cancel` | Control a running job |
| GET | `/api/sources/{id}/channels` | Channels with scores (`group`, `category`, `search`, `favorites`, `untried`, `sort=score`, `limit`, `offset`) |
| PUT | `/api/sources/{id}/channels/{channel}/favorite` | Mark a favorite (`on`) |
| PUT | `/api/sources/{id}/channels/{channel}/separate` | Take a channel out of its versions (`on`) |
| GET | `/api/sources/{id}/trend`, `/api/sources/{id}/channels/{channel}/trend` | Changes over time |
| GET | `/api/sources/{id}/summary` | History digest: runs, availability, latest/best/worst/average score, span, trend |
| GET | `/api/compare` | Best source for each shared channel (names only, no addresses) |
| GET | `/api/alerts` | Sources whose quality or availability has dropped |
| GET | `/api/monitor` | Periodic-monitoring settings, what a pass would test now, and the load limits |
| GET | `/api/versions?search=&show=all\|favorites\|similar` | Versions of each channel, best first |
| PUT | `/api/versions/answer` | Whether two names are the same channel (`pair`, `same`) |
| GET | `/api/sources/{id}/history?limit=&offset=` | Past results with their `trust` |
| GET | `/api/sources/{id}/history/{run}` | One past result, channel by channel |
| DELETE | `/api/sources/{id}` | Archive a source (results are kept) |
| GET | `/api/archive` | Archived sources |
| POST | `/api/archive/{id}/restore` | Restore an archived source |
| DELETE | `/api/archive/{id}` | Delete an archived source permanently |
| POST | `/api/backup` | Encrypted backup (`passphrase`) |
| POST | `/api/restore` | Replace all data (`file`, `passphrase`) |
| POST | `/api/inventory` | Offline masked inventory (`text` or `file`) |
| GET | `/api/online` | Whether the portal health check is enabled, and its limits |
| POST | `/api/portal/health` | Read-only reachability check of one authorized `url` (disabled until `online.enabled`) |
| POST | `/api/portal/health/batch` | Batch reachability check (`urls`, one per line) — bounded concurrency + URL cap |
| GET | `/api/channel-test` | Whether the availability test is enabled, its limits, and if FFprobe is present |
| GET | `/api/sources/{id}/intelligence` | Channel Intelligence: totals, duplicates, missing logo/metadata, distribution |
| POST | `/api/sources/{id}/availability` | Start a **bounded** availability test → `job_id` (disabled until `channel_test.enabled`); `/availability/sync` blocks |
| GET | `/api/avjobs/{id}`, `/api/avjobs/{id}/events` | Availability job snapshot / **SSE** progress |
| POST | `/api/avjobs/{id}/cancel` | Cancel a running availability test |
| POST | `/api/compare/playlists` | Diff two imported playlists (`a`, `b`) — names/metadata only, no addresses |
| GET | `/api/export?format=csv\|json\|pdf` | Download report |
| GET | `/api/export/playlist?favorites=&min_score=` | How many channels the playlist would hold |
| POST | `/api/export/playlist` | M3U **with credentials** (`confirm: true`, `favorites`, `min_score`) |

## Project layout

```
iptv-intelligence/
├─ app/
│  ├─ main.py            FastAPI app + routes
│  ├─ service.py         import → categorize → benchmark → score → persist
│  ├─ jobs.py            live benchmark job manager + SSE fan-out
│  ├─ avjobs.py          availability-test job manager + SSE fan-out
│  ├─ config.py          config load + validation + logging
│  ├─ database.py        SQLite persistence, encryption of stored credentials
│  ├─ crypto.py          field encryption + key file
│  ├─ backup.py          encrypted backups
│  ├─ auth.py            device pairing + sessions
│  ├─ security.py        Host/Origin checks, headers, body limits
│  ├─ redact.py          removes credentials from every output
│  ├─ models.py          data models + result states
│  ├─ categorize.py      content/country/language classification
│  ├─ selection.py       which channels to list or test
│  ├─ matching.py        old and new channels of an updated playlist
│  ├─ names.py           which channel, and which version, a name means
│  ├─ versions.py        versions of one channel, and the best of them
│  ├─ export.py          CSV / JSON / PDF, and the M3U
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
│  │  ├─ scoring.py      weighted ranking + INCOMPLETE gate
│  │  ├─ channels.py     score and confidence of one channel
│  │  ├─ availability.py read-only stream availability (HTTP + FFprobe metadata)
│  │  ├─ intelligence.py per-playlist stats + two-playlist comparison
│  │  └─ trends.py       changes over time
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
