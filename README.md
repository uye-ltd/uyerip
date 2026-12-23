# uyerip

Command-line downloader for Tidal that also accepts Spotify links. It resolves tracks, albums, playlists, mixes, artists, and favorites, downloads them in the best quality your account allows, tags them (cover, credits, lyrics, ReplayGain), uses embedded ownership tags to skip matching downloads, and supports MP3 output.

## Features

- Download from URLs, `kind:id` references, `favorites:*`, or a list piped from `search --refs`
- Download the same music from Tidal by Spotify track, album, artist, and playlist links, matched by ISRC and UPC
- Qualities `LOW`, `HIGH`, `LOSSLESS` with fallback to a lower one when a track lacks the requested one
- Tagged audio with embedded lyrics and credits, plus embedded and saved covers
- Failure isolation: one failed track does not stop the run. `retry REQUEST_ID` replays a retained request
- Retries with backoff, rate limiting, and timeouts for every request; graceful Ctrl-C
- Native audio, MP3, or both FLAC and MP3
- Text output with progress bars, or JSON on stdout (`-f json`) for scripts
- A core (services, adapters, runtime) that is independent of the CLI, so other interfaces can reuse it

## Requirements

- Linux or macOS
- Python 3.14+
- [uv](https://docs.astral.sh/uv/)
- A Tidal account with a subscription
- For Spotify links, your own [Spotify app](#spotify)
- [ffmpeg](https://ffmpeg.org/) on `PATH` or configured with `UYERIP_CONVERSION__FFMPEG_PATH`

## Install

```bash
git clone <repo-url>
cd uyerip
uv sync --locked
uv run uyerip --help
```

For development, use `uv sync --all-groups --locked` and `uv run pre-commit install`.

## Quick start

```bash
uv run uyerip auth login          # open the printed link, confirm the code
uv run uyerip download https://tidal.com/browse/album/123456 --dry-run
uv run uyerip download https://tidal.com/browse/album/123456
```

Files go to `~/Music/uyerip` unless `-o DIR` or `UYERIP_DOWNLOADS__FOLDER` says otherwise.

## Development

Run development tasks with [poethepoet](https://poethepoet.natn.io/):

```bash
uv run poe check       # format check, lint, import contracts, type check, tests with coverage
uv run poe quick       # lint, import contracts, type check
uv run poe fmt
uv run poe test-fast
uv run poe test-live   # tests/integration against real services; needs a session, see below
uv run poe docs
uv run poe audit
```

Claude Code hooks in `.claude/` format and autofix the Python file just edited and run `poe quick` at the end of a turn when Python files changed. Personal overrides go in `.claude/settings.local.json`, which is git-ignored.

Or run the tools directly:

```bash
uv run pytest
uv run pytest tests/path/to/test.py
uv build
```

### Live tests

`tests/integration/` talks to Tidal and Spotify and is collected only with `--live`. It needs a stored session (`uyerip auth login`); without one, the tests skip. Downloads go to a temporary folder, never to your music folder. IDs come from the environment or `.env`; a test whose ID is unset skips.

| Variable | Used for |
|----------|----------|
| `UYERIP_LIVE_ALBUM_ID` | Dry-run planning and the album credits probe |
| `UYERIP_LIVE_TRACK_ID` | One LOW-quality download, its skip on a second run, and the lyrics probe |
| `UYERIP_LIVE_MIX_ID` | The mix items probe |
| `UYERIP_LIVE_SPOTIFY_TRACK_ID`, `_ALBUM_ID` | Dry-run matching; every item must be found |
| `UYERIP_LIVE_SPOTIFY_ARTIST_ID`, `_PLAYLIST_ID` | Dry-run matching; some items may be unmatched |

The Spotify tests also need `UYERIP_SPOTIFY__CLIENT_ID` and `UYERIP_SPOTIFY__CLIENT_SECRET`. A large artist or playlist can exceed the test timeout.

```bash
UYERIP_LIVE_ALBUM_ID=... UYERIP_LIVE_TRACK_ID=... UYERIP_LIVE_MIX_ID=... uv run poe test-live
```

The mix items, favorites, album credits, and lyrics probes skip with a message when the account or region does not offer the data.

## Docs

```bash
uv run --group docs properdocs serve
uv run --group docs properdocs build --strict
```

Source is in `docs/`. ProperDocs generates the API reference from public docstrings. The release workflow deploys the site to GitHub Pages.

## Usage

Place global flags (`-f json`, `-V`) before the subcommand. `-f json` prints JSON on stdout; progress bars, login prompts, and errors go to stderr.

### download

```bash
uyerip download https://tidal.com/browse/album/123456 tidal.com/track/42 playlist:0b7c1c0e-5f7a-4b7e-9d4e-2a6f5b2c1d3e
uyerip download album:123456 --quality HIGH -o ~/Music/tidal
uyerip download -i refs.txt              # one reference per line; `#` comments and blank lines are skipped
cat refs.txt | uyerip download           # stdin is read when there are no arguments and no -i
uyerip download 123456 --type album      # kind of bare numeric IDs (default: track)
uyerip download album:123456 --dry-run   # planned paths only
uyerip download album:123456 --force
uyerip download playlist:... --playlist-layout library --original-album --no-renumber
uyerip download track:123456 --flac
uyerip download track:123456 --mp3
uyerip download album:123456 --flac --mp3 v:2
uyerip -f json download album:123456 > report.json
uyerip download https://open.spotify.com/album/6dVIqQ8qmQ5GBnJ9shOYGE   # see "Spotify links"
```

References are Tidal URLs (`tidal.com/browse/...`, `listen.tidal.com/...`, a trailing `/u`), `kind:id` (`track`, `album`, `playlist`, `mix`, `artist`), `favorites:tracks|albums|playlists`, bare playlist UUIDs, and bare numeric IDs.

| Option | Effect |
|--------|--------|
| `-i`, `--input FILE` | Read references from a file; `-` reads stdin |
| `--type KIND` | Kind of bare numeric IDs |
| `-q`, `--quality` | `LOW`, `HIGH`, or `LOSSLESS`, with no fallback: a track that Tidal does not grant at this quality fails. Without it, the `tidal.quality` setting applies and lower qualities are tried |
| `-o`, `--output-dir` | Download root |
| `--force` | Refresh matching files already on disk |
| `--playlist-layout folder\|library` | Tracks in the playlist folder, or in their album folders |
| `--playlist-as-album` / `--original-album` | Tag playlist tracks with the playlist name as the album (folder layout) |
| `--renumber` / `--no-renumber` | Number playlist tracks by position (folder layout) |
| `--flac` | Require a lossless stream and keep the FLAC |
| `--mp3 [c:BITRATE\|v:QUALITY]` | Save MP3, at 320 kbps CBR by default. Add `--flac` to keep both audio files |
| `--match-by-title` / `--no-match-by-title` | Search Tidal by title when no ISRC or UPC matches a Spotify item |
| `--dry-run` | Show the planned paths without downloading |

Defaults come from the settings (see [Configuration](#configuration)). Options override them for one run. The final table or JSON report (`-f json`) lists each reported output path and any warnings or failure reasons.

During `download` and `retry`, press Ctrl-C once to stop gracefully: running tracks are cancelled, temporary files removed, and the partial report printed (exit code 130). A second Ctrl-C cancels at once. Other commands stop on the first Ctrl-C with the same exit code.

#### Spotify links

Set up a [Spotify app](#spotify) first. `download` accepts `open.spotify.com` track, album, artist, and playlist URLs and the matching `spotify:kind:id` URIs, also mixed with Tidal references. Audio and tags come from Tidal; Spotify only says what to download. Podcasts, Liked Songs, and `spotify.link` short links are not supported.

| Link | What is downloaded |
|------|--------------------|
| Track | The Tidal track with the same ISRC, preferably on the same album |
| Album | The Tidal album with the same UPC, or the one that contains the same recordings |
| Artist | The artist's Tidal discography, with the `UYERIP_ARTIST__*` filters |
| Playlist | Every track, numbered by its Spotify position |

A login is needed only for your own private playlists (`uyerip spotify login`). Tracks, albums, artists, and public playlists are read with the client ID and secret. Spotify may limit an app to the contents of its user's own playlists; other playlists are then read from the embed page, as below.

Spotify does not give the contents of some playlists, among them its editorial ones. uyerip then reads the public embed page, which lists at most 100 tracks: a longer playlist downloads its first 100 and reports the rest as a failed item. To get all of them, add the tracks to a new playlist of your own in Spotify, run `uyerip spotify login`, and download that playlist. The embed page is undocumented and can stop working.

**Unmatched items.** Some music is not on Tidal, or is there under another ISRC or UPC. Such an item is reported as failed with its identifier, the other items are downloaded, and the exit code is 3. In a playlist, its position stays empty. Local files cannot be matched.

**Matching by title.** `--match-by-title` (or `UYERIP_SPOTIFY__MATCH_BY_TITLE=true`) searches Tidal when the identifier finds nothing. A track must have the same title, a shared artist, and a duration within 2 seconds; an album the same title, a shared artist, and the same number of tracks. Each such match has a warning in the report: check it. Without the option nothing is matched by name.

Use `--dry-run` to see the matches before downloading. A large playlist takes a while: every track needs several Tidal requests, limited by `UYERIP_DOWNLOADS__REQUESTS_PER_MINUTE`.

#### Download layout

Albums and EPs go under `Album Artist/Year - Album/01. Title.ext`. Albums without a year use the album title alone. Multi-disc albums get `Disc N` folders by default. Single releases in the library use `Album Artist/Singles/01. Title.ext`. New entries take the next number in the folder. Set `layout.singles_numbering = "chronological"` to reorder owned files by release date. A later run recovers an interrupted reorder for that folder.

Direct track references and `favorites:tracks` use `Artist - Title.ext` in the download root.

- `folder` (default) puts playlist tracks in one playlist folder. Use `--no-renumber` to keep album track numbers and `--original-album` to keep original album tags.
- `library` places playlist tracks with their releases. Both layouts produce audio files without a playlist sidecar.

#### Output formats

The default saves audio in the delivered stream format. Without `-q`, a track that is unavailable at the `tidal.quality` setting falls back to a lower quality, so lossless falls back from FLAC to M4A. `--flac` requires a FLAC stream. `--mp3` writes MP3 only, and `--flac --mp3` saves both. `--mp3 c:256` sets a constant bitrate of 256 kbps. `--mp3 v:2` uses LAME variable bitrate at quality level 2 (0 is highest, 9 is lowest). Both forms also accept an equals sign, as in `--mp3=c:256`.

ffmpeg is required for every real download. Dry runs can plan paths without it. Lyrics are embedded in audio tags when available and enabled.

With `artwork.embed` enabled, cover art is embedded in the audio, including under custom layouts. With `artwork.save` enabled, a separate JPEG (`cover.jpg` by default) is saved only in the built-in release folder. Existing cover files are preserved even with `--force`.

A matching, verified original can supply a missing MP3 locally. A direct track that Tidal no longer lists can still be confirmed on disk when its ownership and requested placement can be verified, including under a custom layout.

### search

```bash
uyerip search album "dark side of the moon" --limit 5
uyerip search artist "pink floyd"
uyerip -f json search track "money"
uyerip search album "dark side" --refs | uyerip download   # one kind:id per line
```

Kinds are `track`, `album`, `artist`, and `playlist`. The table shows the ID, title, artist, year or quality, and URL. `--refs` cannot be combined with `-f json`.

### auth

```bash
uyerip auth login [--open]      # prints a URL and a code on stderr, then waits for approval
uyerip auth import-desktop      # macOS: use the signed-in Tidal Desktop app's session
uyerip auth status              # always exits 0; shows whether a session is stored
uyerip auth logout
```

### spotify

```bash
uyerip spotify login [--open]    # prints a URL on stderr, then waits for the redirect
uyerip spotify status            # shows whether a login is stored and when it expires
uyerip spotify logout
```

The login uses a callback on `127.0.0.1`, so the browser must run on the same machine or forward that port.

### history and retry

```bash
uyerip history list -o ~/Music/tidal --limit 20
uyerip retry REQUEST_ID
uyerip retry REQUEST_ID -o ~/Music/tidal --force
uyerip retry REQUEST_ID --dry-run
```

`history list` scans the download root for audio files with embedded uyerip ownership tags and shows them newest first. It defaults to `downloads.folder`. The library reflects files currently on disk.

Use the request ID from the download report to replay the original references and options. A retry gets a new ID and normally skips matching files already on disk. Use `-o` to change the destination, `--force` to refresh matching files, or `--dry-run` to plan paths. A forced refresh prepares the replacement before changing existing audio. Request journals are kept under the log directory for 30 days by default. Set `log.download_retention_days` to change that duration and use `uyerip config path` to locate the journals.

### config

```bash
uyerip config show                  # effective settings; secrets are masked
uyerip -f json config show
uyerip config path                  # config file, .env, Tidal and Spotify session files, log directory, download logs
```

### Troubleshooting

- Exit code 4, "Not logged in" or a rejected session: run `uyerip auth login` again. Tokens refresh on their own; a revoked refresh token needs a new login.
- HTTP 429 or slow runs: uyerip retries with backoff and honors `Retry-After`. Lower `UYERIP_DOWNLOADS__MAX_CONCURRENT` or `UYERIP_DOWNLOADS__REQUESTS_PER_MINUTE`.
- Exit code 6 means ffmpeg is missing. Install it or set `UYERIP_CONVERSION__FFMPEG_PATH`.
- Exit code 11 means Spotify is not configured or the login is missing or expired: set the app credentials or run `uyerip spotify login`.
- Exit code 3 means some tracks failed. The report lists the reasons and the request ID for `uyerip retry`. A track that Tidal refuses to play (401 subStatus 4005 on every quality) fails on its own when other tracks can be played.
- Exit code 9, "Tidal refused playback" (401 subStatus 4005): no track could be played or was found on disk, so the session's OAuth client may not play streams. The run stops after 10 refused tracks. Sessions made with an older uyerip used a client Tidal no longer lets stream: run `uyerip auth login` again. Otherwise run `uyerip auth import-desktop`, or set `UYERIP_TIDAL__CLIENT_ID` and `UYERIP_TIDAL__CLIENT_SECRET` and run `uyerip auth login` again.
- `uyerip --verbose ...` raises the log level; `uyerip config path` shows the log directory.

### Exit codes

| Code | Meaning |
|------|---------|
| 0 | Success |
| 1 | Other expected failure |
| 2 | Invalid input, invalid configuration, or a usage error |
| 3 | Some tracks failed (the others completed) |
| 4 | Not logged in or the session was rejected |
| 5 | Tidal API request failed or returned an unexpected response |
| 6 | ffmpeg missing |
| 7 | An audio file could not be tagged or converted |
| 8 | A library storage or download journal operation failed |
| 9 | Tidal refused playback for the session's client |
| 10 | Spotify request failed or returned an unexpected response |
| 11 | Spotify is not configured, or the login is missing or expired |
| 130 | Cancelled with Ctrl-C |

With `-f json`, errors are JSON objects on stderr and stdout stays empty (a `download` that fails partway still prints its report).

## Global CLI Flags

The root app exposes flags available to every subcommand:

| Flag | Short | Default | Effect |
|------|-------|---------|--------|
| `--verbose` | `-V` | off | Sets log level to DEBUG at runtime |
| `--output-format` | `-f` | `text` | `text` (Rich) or `json` (machine-readable) |
| `--version` | `-v` | — | Print version and dependency list, then exit |
| `--authors` | `-A` | — | Print author contacts, then exit |

JSON output is written to stdout; diagnostics are written to stderr.

```bash
uyerip --verbose completion show
uyerip --output-format json <command>
```

## Shell Completion

```bash
uyerip completion install
uyerip completion install --shell zsh
uyerip completion show
```

Or directly via the built-in Typer flags:

```bash
uyerip --install-completion
uyerip --show-completion
```

## Versioning & Changelog

This project uses [Conventional Commits](https://www.conventionalcommits.org/) enforced by a `commit-msg` pre-commit hook.

```bash
uv run cz bump

uv run cz changelog --dry-run
```

Bump type is inferred automatically: `fix:` → patch, `feat:` → minor, `feat!:` / `BREAKING CHANGE` → major.

## Credentials

Tidal access uses an OAuth session, not keys in `.env`. Tokens are stored in the session file (`UYERIP_TIDAL__SESSION_FILE`; by default `tidal-session.json` in the platform user data directory, mode 0600).

1. Run `uyerip auth login`. It prints a link and a code (device-code OAuth).
2. Open the link in a browser, sign in to Tidal, and confirm the code.
3. The command stores the access and refresh tokens in the session file; they refresh automatically.

On macOS, `uyerip auth import-desktop` instead reads the session of an already signed-in Tidal Desktop app.

`UYERIP_TIDAL__CLIENT_ID` and `UYERIP_TIDAL__CLIENT_SECRET` are optional overrides of the built-in device-flow client credentials (the client from tiddl, which streams up to LOSSLESS 16-bit/44.1 kHz). They are secrets: keep them in `.env` or the environment, never in version control.

### Spotify

[Spotify links](#spotify-links) need your own Spotify app. Without one, everything else works.

1. Open the [Spotify developer dashboard](https://developer.spotify.com/dashboard), sign in, and create an app that uses the Web API.
2. Add the redirect URI `http://127.0.0.1:8888/callback` to the app. With another `UYERIP_SPOTIFY__CALLBACK_PORT`, use that port in the URI.
3. Copy the client ID and client secret from the app settings into `.env` or the environment as `UYERIP_SPOTIFY__CLIENT_ID` and `UYERIP_SPOTIFY__CLIENT_SECRET`. Keep them out of version control.
4. Optionally run `uyerip spotify login` to read your own private playlists. The tokens are stored in `UYERIP_SPOTIFY__SESSION_FILE` (by default `spotify-session.json` in the platform user data directory, mode 0600). Spotify asks for a new login after six months.

## Configuration

`uyerip.config.Settings` defines defaults in code. Sources, highest priority first: command-line flags (where a command offers them), `UYERIP_*` environment variables, `.env`, the TOML file, defaults. Sections are nested with `__`:

| Prefix | Controls |
|--------|----------|
| `UYERIP_CONSOLE__*` | Rich console (width, colors, markup, quiet mode) |
| `UYERIP_LOG__*` | Log levels, console renderer, log directory, file rotation, request journal retention |
| `UYERIP_TIDAL__*` | Quality, session file, credential overrides, country code |
| `UYERIP_SPOTIFY__*` | Spotify app credentials, session file, matching by title, login port |
| `UYERIP_DOWNLOADS__*` | Download folder, concurrency, rate limit, timeouts, retries, existing-file verification |
| `UYERIP_NAMING__*` | Legacy naming templates and filename sanitization |
| `UYERIP_LAYOUT__*` | Relative path templates, rules, and Singles numbering |
| `UYERIP_PLAYLISTS__*` | Playlist layout and numbering |
| `UYERIP_ARTIST__*` | Discography filters |
| `UYERIP_ARTWORK__*` | Cover embedding and saving |
| `UYERIP_METADATA__*` | Lyrics, credits, ReplayGain, excluded tags |
| `UYERIP_CONVERSION__FFMPEG_PATH` | ffmpeg executable |

By default, uyerip decodes existing files with ffmpeg before skipping them. Set
`UYERIP_DOWNLOADS__VERIFY_EXISTING=false` to skip decoding when the file is regular
and its embedded ownership tags match. Fresh downloads and files being renumbered
still undergo verification.

```env
UYERIP_LOG__LEVEL=DEBUG
UYERIP_TIDAL__QUALITY=HIGH
UYERIP_DOWNLOADS__MAX_CONCURRENT=4
```

The TOML file is `config.toml` in the platform user config directory (for example `~/Library/Application Support/uyerip/config.toml` on macOS, `~/.config/uyerip/config.toml` on Linux). Set `UYERIP_CONFIG_FILE` to use another path; a missing file is ignored. Section names match the prefixes above:

```toml
[tidal]
quality = "LOSSLESS"

[downloads]
folder = "~/Music/uyerip"
max_concurrent = 4

[layout]
track = "{albumartist}/{album}/{tracknumber:02d}. {title}"
singles_numbering = "append"

[[layout.rules]]
when = { source = "artist", release_type = "single" }
track = "{albumartist}/Singles/{sequence:02d}. {title}"

[[layout.rules]]
when = { source = "playlist", playlist_layout = "folder" }
track = "{playlist}/{playlist_position:02d}. {artist} - {title}"

[conversion]
ffmpeg_path = "ffmpeg"
```

Rules run in order. The first rule whose `when` fields all match supplies the path. Otherwise uyerip uses `layout.track`, or the built-in layout when that setting is omitted. Rules accept `source` (reference kinds such as `album` and `favorites:tracks`), `release_type` (lowercase, such as `single`), `playlist_layout` (`folder` or `library`), `multi_disc` (boolean), `quality` (`LOW`, `HIGH`, `LOSSLESS`), `ext` (lowercase without the dot), and `codec` (uppercase, such as `FLAC` or `MP3`).

Path templates use slash-separated relative components. uyerip appends the output extension. Templates can use track, album, and playlist fields, plus `{ext}`, `{playlist_position}`, and `{sequence}`. Put `{sequence:02d}` at the start of the filename followed by a separator, as in the example. Explicit legacy templates in `naming` or an explicit `downloads.singles_in_album_folder` retain the legacy layout unless a `layout.track` or layout rule is configured.

Name templates use `str.format` fields and are validated at load. `UYERIP_LOG__FILE_NAME` and `UYERIP_ARTWORK__FILE_NAME` are basenames only. `UYERIP_METADATA__EXCLUDE_TAGS` is a JSON list.

See `.env.example` and the generated configuration page in the documentation site.

## Project Structure

```
.claude/                     # Claude Code hooks and settings
docs/
├── agents/                  # per-area instructions for coding agents
└── plans/                   # local staged plans (git-ignored)
src/
└── uyerip/
    ├── main.py              # entry point
    ├── cli/
    │   ├── app.py           # root Typer app (--verbose, --output-format, --version, --authors)
    │   ├── context.py       # AppContext (settings, console, output format, runtime factory)
    │   ├── errors.py        # ServiceError → stderr message and exit code
    │   ├── execution.py     # run a command's async work; Ctrl-C handling
    │   ├── input.py         # references from arguments, a file, or stdin
    │   ├── options.py       # option definitions shared by download and retry
    │   ├── reporting.py     # Rich progress sink and report rendering
    │   ├── callbacks/       # eager option callbacks (--version, --authors)
    │   └── commands/        # download, search, auth, spotify, history, retry, config, completion
    ├── adapters/            # external systems (Tidal, Spotify, library and session storage, tagging, ffmpeg)
    │   ├── spotify/
    │   └── tidal/
    ├── config/              # Settings sections and the TOML source
    ├── runtime/             # composition root shared by all interfaces: Runtime, options, journals, cancel token
    ├── services/            # use cases and ServiceError; no Typer, Rich, or settings
    └── utils/
        ├── console.py       # singleton Rich Console, configured by main
        ├── log.py           # structlog setup (ConsoleRenderer dev / JSON prod)
        ├── output.py        # OutputFormat enum, render_output(), echo_json()
        ├── stdin.py         # is_stdin_piped(), read_stdin_if_piped()
        ├── meta.py          # distribution metadata at runtime
        ├── format.py        # Rich Theme
        └── progress.py      # Rich Progress bar factory
tests/                       # mirrors the package; integration/ holds opt-in --live tests
```

## CI/CD

`.github/workflows/ci.yml` runs on every push/PR to `main` and `dev`. Actions are pinned to commit SHAs.

| Job | What it does |
|-----|-------------|
| `quality` | ruff format check, ruff lint, import-linter contracts, strict mypy |
| `test` | parallel tests in random order on Ubuntu and macOS, 95% branch coverage enforced |
| `lowest` | tests against the lowest allowed direct dependencies |
| `build` | package build and wheel smoke test (`py.typed`, import from site-packages, `--version`), `properdocs build --strict`, pip-audit, trivy filesystem scan (CRITICAL/HIGH) |

Dependabot opens weekly grouped PRs for uv dependencies, GitHub Actions, and pre-commit hooks.

`.github/workflows/release.yml` runs on version tags (`v*`) or via `workflow_dispatch`. It runs CI first, then:

| Job | What it does |
|-----|-------------|
| `docs` | builds the docs with ProperDocs and deploys it to GitHub Pages via GitHub Actions (version tags only) |

The workflow does not publish the package to PyPI. Set Pages Source to **GitHub Actions** and allow `v*` tags in the `github-pages` environment for tag-triggered deployments.

## Author

Igor Lashkov — rwrotson@yandex.ru
