# Changelog

All notable changes to this project will be documented in this file.

## v0.1.0 (2026-12-18)

### Feat

- add Tidal API client with retries, rate limiting, token refresh, catalog, stream manifests and decryption
- add device-flow login, desktop session import, and a locked session store
- add `download`, `search`, `auth`, `history`, `failed`, and `config` commands with a runtime composition root
- download from URLs, `kind:id` references, `favorites:*`, or refs piped from `search --refs`, with concurrent downloads, dry runs, and quality fallback
- tag FLAC, MP4, MP3, and OGG files with credits, ReplayGain, lyrics, and cover art
- record downloads and failures in a SQLite ledger and retry failed tracks
- convert to FLAC, ALAC, MP3, AAC, Opus, or Vorbis with ffmpeg, keeping or replacing the original
- add a serializable job API and a queue worker use case
- add download, naming, and conversion settings with a TOML source
- report denied playback once per run with exit code 9
- add live integration tests and user docs

### Fix

- send the Tidal client secret in the token form instead of Basic auth
- use the tiddl device client, which Tidal allows to stream LOSSLESS
- keep failures on dry-run retry and retry playlist tracks via their playlist
- expand `~` in paths
- fix planned quality, name reservation, and progress counts

### Perf

- resolve albums and playlist credits concurrently and bound the cover cache

### Refactor

- rename the template to `uyerip` and add adapters and runtime layers
- inject the runtime clock and console settings and remove dead code
