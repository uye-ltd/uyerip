# uyerip

Command-line downloader for Tidal. It resolves tracks, albums, playlists, mixes, artists, and favorites, downloads them in the best quality your account allows, tags them (cover, credits, lyrics, ReplayGain), keeps a history so repeated runs skip finished tracks, and can convert files with ffmpeg.

## Features

- Download from URLs, `kind:id` references, `favorites:*`, or a list piped from `search --refs`
- Qualities `LOW`, `HIGH`, `LOSSLESS` with fallback to a lower one when a track lacks the requested one
- Tagging for FLAC, MP4, MP3, and Ogg; embedded and saved covers; `.lrc` lyrics; credits
- Failure isolation: one failed track does not stop the run; `failed retry` replays the failures
- Retries with backoff, rate limiting, and timeouts for every request; graceful Ctrl-C
- Conversion to FLAC, ALAC, MP3, AAC, Opus, or Vorbis, next to the original or replacing it
- Text output with progress bars, or JSON on stdout (`-f json`) for scripts
- A core (services, adapters, runtime) that is independent of the CLI, so other interfaces can reuse it

## Requirements

- Python 3.14+
- [uv](https://docs.astral.sh/uv/)
- A Tidal account with a subscription
- Optional: [ffmpeg](https://ffmpeg.org/) on `PATH` (or `UYERIP_CONVERSION__FFMPEG_PATH`) for `--convert` and `-m`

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
uv run poe test-live   # tests/integration against real Tidal; needs a session, see below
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

`tests/integration/` talks to Tidal and is collected only with `--live`. It needs a stored session (`uyerip auth login`); without one, the tests skip. Downloads go to a temporary folder and database, never to your music folder. IDs come from the environment or `.env`; a test whose ID is unset skips.

| Variable | Used for |
|----------|----------|
| `UYERIP_LIVE_ALBUM_ID` | Dry-run planning and the album credits probe |
| `UYERIP_LIVE_TRACK_ID` | One LOW-quality download, its skip on a second run, and the lyrics probe |
| `UYERIP_LIVE_MIX_ID` | The mix items probe |

```bash
UYERIP_LIVE_ALBUM_ID=... UYERIP_LIVE_TRACK_ID=... UYERIP_LIVE_MIX_ID=... uv run poe test-live
```

Probes of endpoints that have not been verified against the live API (mix items, favorites, album credits, lyrics) skip with a message when the account or region does not offer them.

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
uyerip download album:123456 --force --no-db
uyerip download playlist:... --playlist-layout library --original-album --no-renumber
uyerip download track:123456 --flac
uyerip download track:123456 --mp3
uyerip download album:123456 --flac --mp3 v:2
uyerip download album:123456 --convert opus:192 --replace-original
uyerip download album:123456 -m          # FLAC plus an MP3 320 copy
uyerip -f json download album:123456 > report.json
```

References are Tidal URLs (`tidal.com/browse/...`, `listen.tidal.com/...`, a trailing `/u`), `kind:id` (`track`, `album`, `playlist`, `mix`, `artist`), `favorites:tracks|albums|playlists`, bare playlist UUIDs, and bare numeric IDs.

| Option | Effect |
|--------|--------|
| `-i`, `--input FILE` | Read references from a file; `-` reads stdin |
| `--type KIND` | Kind of bare numeric IDs |
| `-q`, `--quality` | `LOW`, `HIGH`, or `LOSSLESS`; lower qualities are tried when a track lacks the requested one |
| `-o`, `--output-dir` | Download root |
| `--force` | Download tracks that the history already lists |
| `--no-db` | Neither read nor write the history database |
| `--playlist-layout folder\|library` | Tracks in the playlist folder, or in their album folders |
| `--playlist-as-album` / `--original-album` | Tag playlist tracks with the playlist name as the album (folder layout) |
| `--renumber` / `--no-renumber` | Number playlist tracks by position (folder layout) |
| `--flac` | Require a lossless stream and keep the FLAC |
| `--mp3 [c:BITRATE\|v:QUALITY]` | Save MP3, at 320 kbps CBR by default. Add `--flac` to keep both audio files |
| `--convert CODEC[:BITRATE]` | Convert with ffmpeg: FLAC, ALAC, MP3, AAC, OPUS, VORBIS |
| `--keep-original` / `--replace-original` | Keep the original next to the conversion, or delete it after the converted file is verified |
| `-m`, `--mp3-320` | Preset: an MP3 320 kbps copy; cannot be combined with `--convert` |
| `--dry-run` | Show the planned paths without downloading |

Defaults come from the settings (see [Configuration](#configuration)); options override them for one run. The run ends with a summary table, or with the report as JSON for `-f json`.

Press Ctrl-C once to stop gracefully: running tracks are cancelled, temporary files removed, and the partial report printed (exit code 130). A second Ctrl-C cancels at once.

#### Playlist layouts

- `folder` (default): tracks sit in one playlist folder, numbered by position (`--no-renumber` keeps album track numbers) and, unless `--original-album` is set, tagged with the playlist name as the album.
- `library`: tracks go to their own album folders as for album downloads, and a `.m3u8` file lists them (`UYERIP_PLAYLISTS__WRITE_M3U8`).

#### Conversion

`--mp3 c:256` sets a constant bitrate of 256 kbps. `--mp3 v:2` uses LAME variable bitrate at quality level 2 (0 is highest, 9 is lowest). Both options also accept an equals sign, as in `--mp3=c:256`. MP3 conversion requires ffmpeg. In MP3-only mode the source is removed after verification and kept if conversion fails.

`--flac` fails individual tracks without an available FLAC stream. Downloads without `--flac` follow the requested stream quality and can fall back to M4A. The format flags choose the output codec, bitrate, and whether to keep the source for one run. They conflict with `--convert`, `-m`, `--keep-original`, and `--replace-original`. CBR conversion can adjust the sample rate to preserve the requested bitrate. Use `--force` to download a track already in history in another format.

`--convert CODEC[:BITRATE]` runs ffmpeg after each track is tagged. By default the converted file is written next to the original (`conversion.mode = "copy"`; `conversion.copy_suffix`, at most 32 bytes, is added to the name when both files have the same extension, for example FLAC to FLAC). With `--replace-original` the original is deleted only after the converted file is verified (the output is checked before the original is removed); if conversion fails, the original stays. `-m` is the preset for an MP3 320 kbps copy. Converted files keep the tags and cover. A missing ffmpeg ends the run with exit code 6.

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

### history and failed

```bash
uyerip history list --limit 20
uyerip history forget 123 456       # download these tracks again next time
uyerip failed list
uyerip failed retry [-q QUALITY] [-o DIR] [--flac] [--mp3 [c:BITRATE|v:QUALITY]] [--dry-run]
uyerip failed clear [REF...]        # all failures when no reference is given
```

`failed retry` downloads every recorded failure again; references that succeed leave the list. It accepts the same conversion options as `download`. Both commands read the SQLite history (`UYERIP_DATABASE__*`); with `UYERIP_DATABASE__ENABLED=false` they are empty.

### config

```bash
uyerip config show                  # effective settings; secrets are masked
uyerip -f json config show
uyerip config path                  # config file, .env, session file, database, log directory
```

### Troubleshooting

- Exit code 4, "Not logged in" or a rejected session: run `uyerip auth login` again. Tokens refresh on their own; a revoked refresh token needs a new login.
- HTTP 429 or slow runs: uyerip retries with backoff and honors `Retry-After`. Lower `UYERIP_DOWNLOADS__MAX_CONCURRENT` or `UYERIP_DOWNLOADS__REQUESTS_PER_MINUTE`.
- Exit code 6, ffmpeg missing: install ffmpeg or set `UYERIP_CONVERSION__FFMPEG_PATH`; downloads without conversion do not need it.
- Exit code 3: some tracks failed. `uyerip failed list` shows why; `uyerip failed retry` tries them again.
- Exit code 9, "Asset is not ready for playback" (401 subStatus 4005): the session's OAuth client may not play streams. Sessions made with an older uyerip used a client Tidal no longer lets stream: run `uyerip auth login` again. Otherwise run `uyerip auth import-desktop`, or set `UYERIP_TIDAL__CLIENT_ID` and `UYERIP_TIDAL__CLIENT_SECRET` and run `uyerip auth login` again.
- `uyerip --verbose ...` raises the log level; `uyerip config path` shows the log directory.

### Exit codes

| Code | Meaning |
|------|---------|
| 0 | Success |
| 1 | Other expected failure |
| 2 | Invalid input, invalid configuration, or a usage error |
| 3 | Some tracks failed (the others completed) |
| 4 | Not logged in or the session was rejected |
| 5 | Tidal API error after retries |
| 6 | ffmpeg missing (conversion requested) |
| 7 | An audio file could not be tagged or converted |
| 8 | The history database cannot be opened |
| 9 | Tidal refused playback for the session's client |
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

## Configuration

`uyerip.config.Settings` defines defaults in code. Sources, highest priority first: command-line flags (where a command offers them), `UYERIP_*` environment variables, `.env`, the TOML file, defaults. Sections are nested with `__`:

| Prefix | Controls |
|--------|----------|
| `UYERIP_CONSOLE__*` | Rich console (width, colors, markup, quiet mode) |
| `UYERIP_LOG__*` | Log levels, console renderer, log directory, file rotation |
| `UYERIP_TIDAL__*` | Quality, session file, credential overrides, country code |
| `UYERIP_DOWNLOADS__*` | Download folder, concurrency, rate limit, timeouts, retries |
| `UYERIP_NAMING__*` | Folder and file name templates |
| `UYERIP_PLAYLISTS__*` | Playlist layout, numbering, `.m3u8` |
| `UYERIP_ARTIST__*` | Discography filters |
| `UYERIP_ARTWORK__*` | Cover embedding and saving |
| `UYERIP_METADATA__*` | Lyrics, credits, ReplayGain, excluded tags |
| `UYERIP_DATABASE__*` | Download history database |
| `UYERIP_CONVERSION__*` | ffmpeg conversion |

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

[naming]
album_folder = "{albumartist} - {year} - {album}"

[conversion]
enabled = true
codec = "MP3"
mode = "copy"
copy_suffix = " [320]"
```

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
    │   ├── options.py       # option definitions shared by download and failed retry
    │   ├── reporting.py     # Rich progress sink and report rendering
    │   ├── callbacks/       # eager option callbacks (--version, --authors)
    │   └── commands/        # download, search, auth, history, failed, config, completion
    ├── adapters/            # external systems (Tidal API, files, tagging, SQLite, ffmpeg)
    │   └── tidal/
    ├── config/              # Settings sections and the TOML source
    ├── runtime/             # composition root shared by all interfaces: Runtime, options, cancel token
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
