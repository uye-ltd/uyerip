# Changelog

All notable changes to this project will be documented in this file.

## v0.3.1 (2026-12-23)

### Fix

- **download**: report the quality on disk for skipped tracks
- **cli**: stop commands on the first Ctrl-C
- **download**: fail only the denied track and log unexpected errors
- **log**: keep tokens and expected failures out of console tracebacks

### Perf

- **download**: request credits only when they are needed

## v0.3.0 (2026-12-22)

### Feat

- **cli**: download by Spotify links and manage the Spotify login
- **spotify**: read the catalog and playlists and log in with PKCE
- **tidal**: look up tracks and albums by ISRC and UPC
- **services**: resolve Spotify references by ISRC and UPC

### Fix

- **cli**: show the Spotify session file in config path
- keep symbol-titled albums and refresh expired desktop sessions
- **services**: fail only the track that has no valid path
- keep signed URLs out of logs and report configuration and session errors
- **services**: tell users to download the copy of a truncated playlist

### Refactor

- **services**: share the skip reason and staging prefix
- **services**: move cover art out of the download run

### Perf

- **services**: index folder listings by name
- **services**: download the tracks of one folder in parallel

## v0.2.0 (2026-12-21)

### Feat

- **downloads**: allow skipping existing file verification
- manage verified downloads as a self-describing library
- **cli**: add FLAC and MP3 output flags

### Fix

- preserve numbering semantics and require ffmpeg in Linux CI
- resolve playlist metadata in batches
- filter internal library files and batch history reads
- **worker**: isolate job transport failures
- **auth**: serialize session mutations and recover corrupt logout
- correct download scheduling, cover retries, and worker rejection
- resume numbering and reuse verified local audio
- report partial downloads and requeue journal failures
- confine cover art to built-in release folders
- publish and recover audio without clobbering files

### Refactor

- **download**: cache local library inspection per run
- put library storage behind an async port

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
