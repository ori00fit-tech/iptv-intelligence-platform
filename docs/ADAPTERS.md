# Source adapters

A source adapter turns a reference you provide into a list of channels, which
the rest of the app then de-duplicates, categorizes, stores and benchmarks. The
registry lives in `app/sources/`.

## Scope rule (hard limit)

Adapters are for **stream sources you own or are authorized to test**. No
adapter may connect to, authenticate against, or enumerate a third-party IPTV
portal, nor validate or activate a MAC / Stalker subscription. Adding such an
adapter would change the project's stated scope (see the README) and requires a
README scope change **plus documented external authorization** before it could
be merged. The registry only accepts the kinds below, and a test pins that set.

## Adapters

| Kind | What it does | Network at import | Limits |
|------|--------------|-------------------|--------|
| `m3u` | Parses an M3U/M3U8 playlist you paste or upload | none | text only |
| `m3u_url` | Fetches an authorized M3U URL, then parses it | SSRF-protected fetch | http/https only |
| `direct` | Records one stream URL as a single channel | none | http/https; contacted only at test time |

Each adapter delegates to the existing parser (`parsers/m3u.py`) and the
SSRF-protected fetcher (`service.fetch_playlist` → `net/safe_fetch.py`); it does
not reimplement them. The store step, scoring and the benchmark engine are
shared and unchanged.

## Adding an authorized adapter

1. Implement the `SourceAdapter` protocol (`kind`, `limits()`, `async load()`),
   delegating to shared code; never contact a portal or handle a MAC.
2. Add its `kind` to `AUTHORIZED_KINDS` in `app/sources/base.py` and `register()` it.
3. Add unit tests, a redaction test (no credential leaks), and update the
   registry test.
