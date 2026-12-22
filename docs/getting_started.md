# Getting Started

## Requirements

- Python 3.14+
- [uv](https://docs.astral.sh/uv/getting-started/installation/)
- A Tidal account with a subscription
- ffmpeg on `PATH` for downloads
- Optional, for Spotify links: your own Spotify app

## Installation

```bash
git clone <repo-url>
cd uyerip
uv sync --all-groups --locked
uv run pre-commit install
```

`pre-commit install` sets up three Git hooks:

- `pre-commit` — file hygiene checks, `uv lock` check, actionlint, ruff (with `--fix`), import-linter, mypy
- `commit-msg` — Conventional Commit format (Commitizen)
- `pre-push` — pytest without coverage

Ruff and mypy run from the locked project environment (`uv run --no-sync`), so hook and CI versions match.

## Running the CLI

```bash
uv run uyerip --help
uv run uyerip --version
uv run uyerip --authors
```

### First download

```bash
uv run uyerip auth login          # approve the printed URL and code in a browser
uv run uyerip auth status
uv run uyerip download https://tidal.com/browse/album/123456 --dry-run
uv run uyerip download https://tidal.com/browse/album/123456
uv run uyerip download https://tidal.com/browse/album/123456 --mp3
```

The [home page](index.md) (the README) lists every command, option, exit code, and troubleshooting hint. `uyerip config path` shows where the Tidal and Spotify sessions, download journals, and logs are stored.

### Spotify links

1. Create an app in the [Spotify developer dashboard](https://developer.spotify.com/dashboard) with the redirect URI `http://127.0.0.1:8888/callback`.
2. Set `UYERIP_SPOTIFY__CLIENT_ID` and `UYERIP_SPOTIFY__CLIENT_SECRET` in `.env`.
3. For your own private playlists, run `uyerip spotify login`.

```bash
uv run uyerip download https://open.spotify.com/album/6dVIqQ8qmQ5GBnJ9shOYGE --dry-run
uv run uyerip download https://open.spotify.com/album/6dVIqQ8qmQ5GBnJ9shOYGE
```

Items are matched by ISRC and UPC; unmatched ones are reported as failed, and `--match-by-title` searches for them by name. Editorial playlists give only their first 100 tracks. See [Spotify links](index.md#spotify-links) for details and the workaround.

### Global flags

Place global flags before the subcommand:

```bash
uv run uyerip --verbose download album:123456

uv run uyerip --output-format json search album "dark side"
```

### Shell completion

```bash
uv run uyerip completion install

uv run uyerip completion install --shell zsh

uv run uyerip completion show
```

## Development Commands

Tasks are available via [poethepoet](https://poethepoet.natn.io/) — run with `uv run poe <name>`:

```bash
uv run poe check        # fmt-check, lint, lint-imports, typecheck, test
uv run poe fmt          # ruff format .
uv run poe fmt-check    # ruff format --check .
uv run poe lint         # ruff check .
uv run poe lint-imports # import-linter layer contracts
uv run poe typecheck    # mypy (strict: src, tests, docs)
uv run poe test         # pytest (parallel, 95% branch coverage enforced)
uv run poe test-fast    # pytest without coverage, parallel, random order
uv run poe docs         # properdocs serve
uv run poe audit        # pip-audit over locked dependencies
```

Tests run in parallel and in random order. pytest-randomly prints the seed at the top of the run; reproduce an order-dependent failure with `uv run pytest -p randomly --randomly-seed=<seed>`. `poe test-fast` skips coverage; `poe check` runs the same quality and test steps as the CI `quality` and `test` jobs.

Or run the tools directly:

```bash
uv run pytest                        # full suite without coverage
uv run pytest --cov                  # with the coverage gate
uv run pytest tests/path/to/test.py  # single file
```

## Versioning & Changelog

Commit messages follow [Conventional Commits](https://www.conventionalcommits.org/) — enforced by the `commit-msg` pre-commit hook.

```bash
uv run cz bump            # bump version, update CHANGELOG, create tag
uv run cz changelog       # update CHANGELOG without bumping
uv run cz changelog --dry-run
```

Bump type is inferred from commits: `fix:` → patch · `feat:` → minor · `feat!:` / `BREAKING CHANGE:` → major.

## Adding a Command

See the [architecture guide](architecture.md) for the layers and error handling.

1. Put the use case in `src/uyerip/services/` and expose it through a `Runtime` method in `src/uyerip/runtime/runtime.py`.
2. Create the command in `src/uyerip/cli/commands/`: read `AppContext` with `get_app_context(ctx)`, build the arguments, call the runtime with `run_command(app_context, work)`, and render the result with `render_output()`:

```python
import typer

from uyerip.cli.context import get_app_context
from uyerip.cli.execution import run_command
from uyerip.runtime import Runtime
from uyerip.services.ports import CancelToken
from uyerip.utils.output import render_output

app = typer.Typer(help="Inspect downloads.")


@app.command("count")
def count_files(ctx: typer.Context) -> None:
    """Count audio files with ownership tags."""
    app_context = get_app_context(ctx)

    async def work(runtime: Runtime, _cancel: CancelToken) -> int:
        return len(await runtime.history())

    count = run_command(app_context, work)

    render_output(
        {"count": count},
        app_context.output_format,
        text_render=lambda: app_context.console.print(f"Found {count} files."),
    )
```

3. Export the sub-app from `src/uyerip/cli/commands/__init__.py`, register it with `app.add_typer(...)` in `src/uyerip/cli/app.py`, and add the module to the `CLI command modules` contract in `pyproject.toml`.

### Testing commands

Tests replace the runtime with a fake: `monkeypatch.setattr("uyerip.cli.app.build_runtime", lambda settings: fake)`, where `fake` is a `Runtime` subclass (`FakeRuntime` in `tests/cli/conftest.py`) that returns canned values.

### Stdin support

`collect_refs()` in `uyerip.cli.input` reads references from arguments, `-i FILE`, or piped stdin when neither is given. For other commands, use `read_stdin_if_piped()` from `uyerip.utils.stdin` and let the use case reject empty input.

## Configuration

Behaviour can be overridden via environment variables or a `.env` file. Sections are nested with `__`:

| Prefix | Controls |
|--------|----------|
| `UYERIP_TIDAL__*` | Stream quality, session file, client credentials, country |
| `UYERIP_SPOTIFY__*` | Spotify app credentials, session file, matching by title, login port |
| `UYERIP_DOWNLOADS__*` | Download folder, concurrency, rate limit, timeouts, retries |
| `UYERIP_NAMING__*`, `UYERIP_LAYOUT__*`, `UYERIP_PLAYLISTS__*`, `UYERIP_ARTIST__*` | File name templates, playlist layout, discography filters |
| `UYERIP_ARTWORK__*`, `UYERIP_METADATA__*` | Cover art, lyrics, credits, ReplayGain, excluded tags |
| `UYERIP_CONVERSION__FFMPEG_PATH` | ffmpeg executable |
| `UYERIP_CONSOLE__*` | Rich console (width, colors, markup, quiet mode) |
| `UYERIP_LOG__*` | Log levels, console renderer, log directory, file rotation |

```env
UYERIP_LOG__LEVEL=DEBUG
UYERIP_LOG__FORMAT=json
UYERIP_CONSOLE__WIDTH=120
```

All variables are listed on the [configuration page](configuration.md).
