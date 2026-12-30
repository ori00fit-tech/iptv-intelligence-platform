# Changelog

All notable changes to IPTV Intelligence.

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
