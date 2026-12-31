# Changelog

All notable changes to IPTV Intelligence.

## [Unreleased] — 0.2.1 phase 1: security

### Security
- Device pairing with a single-use PIN; expiring, revocable sessions.
- Host, Origin and Sec-Fetch-Site validation; Content-Security-Policy.
- Every FFmpeg connection goes through a local policy-enforcing proxy, which
  covers redirects, playlist entries and DNS rebinding. Local files, other
  protocols and option injection are refused.
- URL import connects to the address it checked, with an overall deadline.
- Stored XSS fixed. Credentials removed from API, SSE, logs and exports.
- Upload limit, CSV formula protection, owner-only database and log files.

### Changed
- All API routes except `/api/health` and login need a paired session.
- Private targets need an exact `IP:port` in `config.yaml`. Non-HTTP streams are
  reported as `NOT_TESTED`. `/docs` is disabled.

### Fixed
- `python-multipart` was missing, so a clean install could not start.
- SSE viewers could miss events sent while history was being replayed.

## [Unreleased] — 0.2.1 phase 5: automation

### Added
- GitHub Actions: tests on Python 3.11 to 3.13 (Linux) and 3.13 (Windows), a weekly
  dependency vulnerability check, and a release ZIP that is started before upload.
- `tools/build_zip.py` builds the same ZIP bytes from the same commit anywhere.

### Fixed
- The app did not stop while a browser was connected over HTTPS.

## [Unreleased] — 0.2.1 phase 4: data protection

### Added
- Stored stream URLs and other text containing credentials are encrypted. The key
  file lives outside the project folder. A missing or wrong key stops the app.
- Existing databases are encrypted at the first start, after a verified safety copy.
- Passphrase-protected backup and restore, in the Settings tab and with
  `--backup`, `--restore` and `--decrypt-backup`.

### Changed
- New dependency: `cryptography`. The Devices tab is now called Settings.

## [Unreleased] — 0.2.1 phase 3: historical data

### Changed
- v0.2.0 results are labelled `LEGACY_UNTRUSTED` and left out of rankings. The
  stored rows are not modified; the label is derived when reading.
- Removing a source now archives it, with confirmation. Permanent deletion is a
  separate step on archived sources.
- The database refuses any modification of a stored result.
- History shows all results, not just the latest 20.

## [Unreleased] — 0.2.1 phase 2: benchmark accuracy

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
- Channels whose URLs differ only in letter case were merged.

### Changed
- Each channel is played 3 times and spread is reported. `retries` is replaced by
  `repeats`; a failed attempt now counts.
- One channel is tested at a time by default, and one benchmark at a time.
- The sample is spread over the playlist instead of taking its first channels.
- Cancel stops the running channel at once.
- Scores are not comparable with those of v0.2.0.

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
