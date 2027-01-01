# Changelog

All notable changes to IPTV Intelligence.

## [Unreleased]

### Added
- An opt-in, read-only **portal health check** for a URL you own or are
  authorized to test (Import → "Portal health check"). It reports DNS
  resolution, TLS validity, HTTP status, latency and redirect behaviour, and
  classifies the result (reachable / auth required / access denied / service
  error / unreachable / unknown). `GET /api/online`, `POST /api/portal/health`.
- It reuses the existing SSRF protection (resolve once, pin the vetted IP, block
  private / loopback / link-local / metadata; every redirect hop revalidated),
  and the result is masked — a redacted URL and host only, never a credential.
- A **batch** portal health check (`POST /api/portal/health/batch`, one URL per
  line) with a low, configurable concurrency and a hard cap on how many URLs a
  batch may hold, so it stays a diagnostic and never a scanner.
- An `online` section in `config.yaml`, **off by default**: no URL is contacted
  for a health check until it is explicitly enabled.
- The offline inventory parser now also extracts each record's **country** and
  **server timezone** (from TXT, JSON and CSV dumps), keeping every record
  separate and the MAC masked. Extraction is still offline only — it is not
  proof that a subscription is active, reachable, or that its channels work.
- A **Channel Intelligence** tab. For an imported playlist it reports totals,
  distinct names, duplicate groups, channels missing a logo or metadata, and the
  distribution by category / group / country / language (`GET
  /api/sources/{id}/intelligence`). Logos and `tvg-id` are now persisted on
  import (an additive, automatic SQLite migration — no existing data is touched).
- An opt-in, bounded **availability test** for a playlist's channels, off by
  default (`channel_test.enabled`). Each stream is classified **Available /
  Unavailable / Authentication required / Timeout / Unknown**. An HTTP success is
  **never** treated as proof a channel plays: media is confirmed only when a
  lightweight FFprobe reads real container/codec metadata (no content is
  downloaded or retained). Low default concurrency (2), a hard cap on URLs
  tested, a retry limit, live progress and cancellation — never continuous.
  `POST /api/sources/{id}/availability`, SSE at `/api/avjobs/{id}/events`.
- A **playlist comparison** (`POST /api/compare/playlists`): new / removed /
  metadata-changed / duplicate channels between two imported lists, plus
  availability changes when both were tested. The Channels tab exports the table
  (metadata + availability) as **CSV or JSON with no stream URLs**, so no
  credential can leave in a report.

### Scope
- The health check and the channel availability test are generic read-only URL
  reachability diagnostics only. They speak no portal/Stalker protocol, send no
  MAC, perform no authentication, and a success status is never treated as proof
  the IPTV service works. Availability reuses the same SSRF protection (resolve
  once, pin the vetted IP, revalidate every redirect hop); FFprobe runs through
  the egress proxy so its connections are policed too. No stream is decrypted and
  no DRM is touched. Portal / Stalker / MAC authentication, MAC generation and
  MAC enumeration all remain out of scope.

## [0.4.0] — 2026-12-31

Compare subscriptions channel by channel, watch for drops, and keep history
fresh. Scores and weights are unchanged, so results stay comparable with 0.3.0.

### Updating from 0.3.0
- No migration. Everything added here is read-only or off by default.
- Periodic monitoring is **off** unless you set `monitor.enabled: true` in
  `config.yaml`; see the new `monitor:` block there for the bounds.

### Added
- The best source for each shared channel (Compare → "Best source for each
  channel"): which subscription serves it best, the spread between sources, and
  which source serves the most channels best. Names only — never an address.
  `GET /api/compare`.
- Alerts for a source whose quality or availability has dropped, read from its
  own run history with the same permutation test the trend view uses, so a drop
  is reported only when it is large and unlikely to be chance. Shown on the
  dashboard; `GET /api/alerts`.
- Optional periodic re-benchmarking (`monitor:` in `config.yaml`, off by
  default). A pass re-tests only stale sources, oldest first, one at a time, and
  never while a manual benchmark runs. Its status and load limits are at
  `GET /api/monitor`.
- A per-source history digest — runs, availability, latest/best/worst/average
  score, span and trend — shown when you open a source's History;
  `GET /api/sources/{id}/summary`.
- More benchmark detail, for display and comparison without changing any score:
  startup split into TTFB and decode delay, and stalls broken into worst stall
  and recoveries. These appear in the reports and the comparison table.
- Transparency for classification: why a channel landed in its category (a
  keyword, the group title, or the default) with a confidence level, plus a few
  extra keywords that only shrink the "International" catch-all and never
  reclassify a channel that already matched.

### Changed
- The dashboard surfaces alerts and monitor status, a cross-source comparison
  and the history digest. Its section tabs now follow the WAI-ARIA tabs pattern
  (arrow-key navigation, a visible focus ring) and honour reduced-motion.

## [0.3.0] — 2026-12-31

Which version of a channel is the best one, and is it getting worse?

### Updating from 0.2.1
- A verified safety copy is saved at the first start; results are not changed.
- "Best sports", "Best Arabic" and "Best movies/series" are empty until such
  channels have been tested again.

### Added
- A source can be given a newer playlist (Import → "Update: …"). Channels are
  recognized and keep their history; channels that are gone are hidden, not deleted.
- Every measurement is linked to its channel. Results of v0.2.1 are linked when the
  channel's name is unique in its source, and otherwise left unlinked.
- Separate sports, movies/series and Arabic scores in the comparison.
- Choose what to test (Dashboard → "Channels"): one channel, a category, a kind,
  favorites, a name search, or only channels not tested yet. Such results are
  marked in the history and never change the source's own score.
- A score for each channel (Dashboard → "Channels"), from its tests of the last 30
  days: stability 40%, startup 25%, resolution 20%, bitrate 15%, times the share of
  attempts that played. It comes with a confidence level and needs at least two
  tests. Weights and limits are under `scoring.channel` in `config.yaml`.
- The versions of one channel (HD, 4K, backup, other sources) side by side, with
  the best one and the reason (Compare → "Best version of each channel"). Names
  that only might mean the same channel are asked about, never merged; every
  answer can be undone.
- Changes over time, for a channel ("Over time") and a source ("History"): better
  or worse than before, slower or faster to start, and weak hours of the day. A
  change is reported only when it is large and unlikely to be chance.
- An M3U playlist with the best version of each channel (Compare → "Create
  playlist…"). It contains the subscription's credentials, so it is made only
  after a confirmation. All other outputs stay free of them.
- Favorite channels. They survive playlist updates and are part of backups.

### Fixed
- "Best sports", "Best Arabic" and "Best movies/series" named the best source that
  *has* such channels, even if none were tested. They now use only tested channels
  of that kind, with the same minimum as any score.

### Changed
- `GET /api/sources/{id}/channels` no longer returns the (redacted) `url`.
- FastAPI 0.115 or later is needed.

## [0.2.1] — 2026-12-31

Security, trustworthy measurements and data protection. Scores are not comparable
with those of v0.2.0.

### Updating from 0.2.0
- The existing database is encrypted at the first start, after a verified safety
  copy. v0.2.0 cannot use it afterwards; see "Encryption and backups" in the README.
- Every device must be paired with a PIN.
- Old results stay in the history as `LEGACY_UNTRUSTED` and are not ranked.
- `retries` in `config.yaml` is replaced by `repeats` and ignored.

### Security
- Device pairing with a single-use PIN; expiring, revocable sessions. All API routes
  except `/api/health` and login need one. `/docs` is disabled.
- Host, Origin and Sec-Fetch-Site validation; Content-Security-Policy.
- Every FFmpeg connection goes through a local policy-enforcing proxy, which
  covers redirects, playlist entries and DNS rebinding. Local files, other
  protocols and option injection are refused.
- URL import connects to the address it checked, with an overall deadline.
- Private targets need an exact `IP:port` in `config.yaml`. Non-HTTP streams are
  reported as `NOT_TESTED`.
- Stored XSS fixed. Credentials removed from API, SSE, logs and exports.
- Stored stream URLs and other text containing credentials are encrypted. The key
  file lives outside the project folder. A missing or wrong key stops the app.
- Upload limit, CSV formula protection, owner-only database and log files.

### Added
- Passphrase-protected backup and restore, in the Settings tab and with
  `--backup`, `--restore` and `--decrypt-backup`.
- Channel-by-channel details of every past result, with the reason for a failure.
- The addresses to open on this computer and on the phone are printed at start.
- Installation and network guides in `docs/`.
- GitHub Actions: tests on Linux and Windows, a weekly dependency vulnerability
  check, and a reproducible release ZIP (`tools/build_zip.py`).

### Changed
- Each channel is played 3 times and spread is reported; a failed attempt counts.
- One channel is tested at a time by default, and one benchmark at a time.
- The sample is spread over the playlist instead of taking its first channels.
- Cancel stops the running channel at once.
- Removing a source archives it, with confirmation. Permanent deletion is a separate
  step on archived sources. A stored result can no longer be modified.
- History shows all results, not just the latest 20.
- Phones: sources are shown as cards, and a running benchmark reappears after the
  page is reopened. The Settings tab holds devices and backups.
- New dependencies: `cryptography`, `python-multipart`.

### Fixed
- HLS bitrate was read from container metadata and could be near zero. It is now
  computed from the packets received.
- "Time to first frame" was the run time of ffprobe. It now ends at the first
  decoded frame, and connection latency is reported separately.
- Buffering was guessed from log text. It is now derived from packet arrival
  times, along with interruptions and decode errors.
- Timeouts were stored as 0 errors. Unmeasured values are now UNKNOWN.
- A single measured channel could earn a source a high score. Scores now need
  minimum measurement coverage.
- Without FFmpeg, every channel was recorded as dead. A benchmark now refuses to start.
- Channels whose URLs differ only in letter case were merged.
- `python-multipart` was missing, so a clean install could not start.
- SSE viewers could miss events sent while history was being replayed.

### Known limitations
- Tested with FFmpeg 6.1 and 9.1 on synthetic streams, not with a real subscription.
- `pillow`, installed by `reportlab`, has a vulnerability without a released fix
  (CVE-2026-137940). This app does not use the affected part.

## [0.2.0] — 2026-12-30

### Added
- **Live benchmark dashboard** via Server-Sent Events. Each benchmark runs as a
  Job streaming real-time events (`job_start`, `channel_start`, `channel_done`,
  `job_done`/`job_cancelled`) with live measured bitrate, resolution and
  time-to-first-frame per channel, plus a progress bar and completed/remaining
  counts.
  - **Pause / resume / cancel** controls (`POST /api/jobs/{id}/{action}`).
  - Late-joining viewers replay buffered history, so no events are missed.
  - No progress or measurement is ever fabricated; cancelled runs store only
    what actually completed.
- **Secure M3U URL importer** (`POST /api/sources/import_url`). Fetches a
  playlist from an authorized http/https URL with SSRF protection:
  - Blocks loopback, private, link-local (incl. `169.254.169.254` cloud
    metadata), multicast, reserved and unspecified addresses, across all
    resolved A/AAAA records.
  - Rejects non-http(s) schemes; re-validates every redirect hop.
  - Hard download-size cap and timeout.
  - URL credentials/query are stripped from all log output.
- **Advanced ranking** surfaced on the dashboard: best overall, best sports,
  best movies/series, best Arabic, fastest startup, most stable.
- **Responsive mobile UI**: tabbed layout (Dashboard / Import / Compare),
  search + sort, per-source **run history**, and a side-by-side **comparison**
  view. Safe-area insets for notched phones.
- New endpoints: `GET /api/jobs/{id}`, `GET /api/jobs/{id}/events`,
  `GET /api/sources/{id}/history`, and `POST /api/sources/{id}/benchmark/sync`
  (blocking variant for scripts/tests).

### Changed
- `POST /api/sources/{id}/benchmark` now starts a live job and returns a
  `job_id` instead of blocking until completion (use `/benchmark/sync` for the
  old behaviour).
- Benchmark engine refactored around a streaming core with a cooperative
  `JobControl` (pause/resume/cancel); the simple batch API is retained.

### Fixed
- FFprobe/FFmpeg HTTP-only options (`-user_agent`, `-rw_timeout`) are now
  applied only to http(s) inputs, so local/non-HTTP streams probe correctly and
  `playback_errors` is no longer inflated on clean inputs.
- Offline inventory parser rewritten to handle dumps with blank lines between
  every field (correctly extracts portal, IP, MAC and expiry per record).

### Tests
- 21 passing (was 6). Added SSRF validator + fetch tests (happy path, size cap,
  redirect revalidation, scheme/metadata blocking), job-manager lifecycle and
  SSE-replay tests, and HTTP integration tests.

## [1.0.0] — 2026-12-30
- Initial release: M3U import, categorization, FFprobe benchmarking, weighted
  ranking with INCOMPLETE gate, dark dashboard, offline masked inventory,
  CSV/JSON/PDF export.
