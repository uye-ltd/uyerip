# uyerip

Download music from Tidal.

Built on Typer, Rich, structlog, and Pydantic Settings, with strict typing and import-linter layer contracts.

## Features

- Typer app with global `--verbose`, `--output-format text|json`, `--version`, and `--authors` options; JSON on stdout and diagnostics on stderr; piped stdin support; shell completion commands
- A `services/` layer for use cases; `ServiceError` subclasses map to stderr messages and exit codes; import-linter contracts keep services independent of Typer, Rich, and settings
- One Pydantic `Settings` with nested `UYERIP_*` sections read from the environment, `.env`, and a TOML file, a test that keeps `.env.example` in sync, and a generated configuration page
- structlog logging to stderr (console or JSON) and a rotating JSON log file with UTC timestamps
- Strict MyPy with the Pydantic plugin, Ruff, pytest in parallel and random order with a 95% branch coverage gate, poethepoet tasks, pre-commit hooks, Commitizen
- CI on Ubuntu and macOS with a lowest-dependency test job, package build with a wheel smoke test, strict docs build, pip-audit, and trivy; actions pinned to commit SHAs; ProperDocs on GitHub Pages after CI passes on a release tag

## Stack

- **[Typer](https://typer.tiangolo.com/)** — CLI framework
- **[Rich](https://rich.readthedocs.io/)** — terminal output and progress bars
- **[structlog](https://www.structlog.org/)** — structured logging with context binding; dev console output or JSON for aggregators
- **[Pydantic Settings](https://docs.pydantic.dev/latest/concepts/pydantic_settings/)** — environment-based configuration
- **[uv](https://docs.astral.sh/uv/)** — package management
- **[Ruff](https://docs.astral.sh/ruff/)** — linting and formatting
- **[MyPy](https://mypy.readthedocs.io/)** — strict type checking
- **[pytest](https://docs.pytest.org/)** + **[pytest-xdist](https://github.com/pytest-dev/pytest-xdist)** + **[pytest-randomly](https://github.com/pytest-dev/pytest-randomly)** — parallel tests in random order with coverage enforcement
- **[import-linter](https://import-linter.readthedocs.io/)** — layer boundary contracts
- **[poethepoet](https://poethepoet.natn.io/)** — task runner
- **[commitizen](https://commitizen-tools.github.io/commitizen/)** — Conventional Commits + automated versioning and CHANGELOG
- **[ProperDocs](https://properdocs.org/)** + **[Material for MkDocs](https://squidfunk.github.io/mkdocs-material/)** — documentation site

## Requirements

- Python 3.14+
- uv

## Getting Started

```bash
uv sync --all-groups --locked

uv run uyerip --help

uv run pre-commit install
```

## Development

Run development tasks with [poethepoet](https://poethepoet.natn.io/):

```bash
uv run poe check       # format check, lint, import contracts, type check, tests with coverage
uv run poe quick       # lint, import contracts, type check
uv run poe fmt
uv run poe test-fast
uv run poe test-live   # tests/integration, may use the network; needs --live and reads .env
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

## Docs

```bash
uv run --group docs properdocs serve
uv run --group docs properdocs build --strict
```

Source is in `docs/`. ProperDocs generates the API reference from public docstrings. The release workflow deploys the site to GitHub Pages.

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

`UYERIP_TIDAL__CLIENT_ID` and `UYERIP_TIDAL__CLIENT_SECRET` are optional overrides of the built-in device-flow client credentials. They are secrets: keep them in `.env` or the environment, never in version control.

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
    │   ├── context.py       # AppContext stored in ctx.obj
    │   ├── errors.py        # ServiceError → stderr message and exit code
    │   ├── callbacks/       # eager option callbacks (--version, --authors)
    │   └── commands/
    │       └── completion.py # shell completion sub-app
    ├── adapters/            # external systems (Tidal API, files, tagging, SQLite, ffmpeg)
    │   └── tidal/
    ├── config/              # Settings sections and the TOML source
    ├── runtime/             # composition root shared by all interfaces
    ├── services/            # use cases and ServiceError; no Typer, Rich, or settings
    └── utils/
        ├── console.py       # singleton Rich Console
        ├── log.py           # structlog setup (ConsoleRenderer dev / JSON prod)
        ├── output.py        # OutputFormat enum, render_output(), echo_json()
        ├── stdin.py         # is_stdin_piped(), read_stdin_if_piped(), iter_stdin_lines()
        ├── meta.py          # distribution metadata at runtime
        ├── format.py        # Rich Theme
        ├── emoji.py         # Emoji StrEnum
        ├── progress.py      # Rich Progress bar factory
        └── misc.py          # find_project_root()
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
