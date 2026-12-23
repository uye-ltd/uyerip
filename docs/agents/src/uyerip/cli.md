# CLI

- `cli` holds the Typer apps and is the only layer besides `main` that loads settings. Commands are thin adapters: read input, call the runtime, render the result. See [the invocation flow](../../../architecture.md#an-invocation-through-the-layers).
- `src/uyerip/main.py` is the `uyerip` console script (`uyerip.main:main`): it loads `Settings` and calls `setup_logging(settings.log)` (invalid configuration or an unusable log directory prints a message and exits with code 2), then `configure_console(settings.console)`, then `app()`.
- `cli/app.py` defines the root Typer app, registers `download`, `retry`, and `search` (plain commands) and the groups `auth`, `spotify`, `history`, `config`, and `completion`, and declares the global options (`--version`, `--authors`, `--verbose`, `--output-format`). The root callback stores an `AppContext` (`cli/context.py`: settings, console, output format, runtime factory) in `ctx.obj`; commands read it with `get_app_context(ctx)`. `--verbose` lowers the root logger and its handlers to `DEBUG`.
- `cli/callbacks/` holds eager option callbacks that print metadata and exit.
- `cli/commands/` holds one module per command or group. Each group file creates its own Typer sub-app; `download` and `search` export a function that `app.py` registers with `app.command(name)(function)`. Command modules do not import each other (import-linter contract).
- Shared modules: `execution.py` (`run_command`), `input.py` (`collect_refs`), `options.py` (option types shared by `download` and `retry`), `reporting.py` (`RichProgressSink`, report table, `run_with_progress`, `render_run`).
- Commands do not catch `ServiceError`. `ServiceErrorGroup` (`cli/errors.py`, the `cls` of the root app) maps errors in one place: it logs the error with `extra=FILE_ONLY`, prints `Error: ...` to stderr once (a JSON object with `--output-format json`), and exits with the error's `exit_code`. Other exceptions propagate with their traceback.
- Commands log through `get_logger()` from `uyerip.utils.log` and render output with `render_output()`; see the [utilities guide](utils.md).

## Calling the runtime

- A command builds its arguments (references with `collect_refs`, options with `OptionOverrides` and `resolve_options`) before any I/O, so input errors exit with code 2 without opening a runtime.
- `run_command(app_context, work)` runs `async def work(runtime, cancel)` in `asyncio.run` inside `app_context.runtime_factory(settings)` (an async context manager). The first SIGINT cancels the task. With `graceful=True` (only `download` and `retry`), the first SIGINT sets the `CancelToken` and the second cancels the task. Both end as `RunCancelledError` (130): a cancelled `RunReport` goes through `require_complete`, a task cancellation raises directly. Without signal support `KeyboardInterrupt` maps to the same error.
- `run_with_progress` binds `request_id` with `structlog.contextvars` and passes a `RichProgressSink` to the run. The bars draw on a stderr console and only for text output on a non-quiet terminal; JSON output and pipes never get them.
- `download` and `retry` print the report (table, or JSON on stdout) first, then call `require_complete(report)`: failed tracks exit 3, a cancelled run exits 130.
- `auth status` and `spotify status` always exit 0 and show the state; use `-f json` in scripts.
- `spotify login` prints the authorization URL to stderr. `spotify status` and `logout` work without a client ID; `login` without one exits 11.
- `search --refs` prints `kind:id` lines for `download`; it conflicts with `--output-format json`.

## Testing commands

- The seam is `AppContext.runtime_factory`. The root callback passes `build_runtime` imported into `cli/app.py`, so tests replace it with `monkeypatch.setattr("uyerip.cli.app.build_runtime", lambda settings: fake)`.
- `FakeRuntime` in `tests/cli/conftest.py` subclasses `Runtime`, overrides its operations with canned values, and records calls; the `fake` fixture installs it. Set its attributes (`report`, `hits`, `status`, `error`, `on_execute`) per test.
- Test argument parsing, output, and exit codes with `CliRunner` in `tests/cli/`; see the [test guide](../../tests.md). Ctrl-C tests send SIGINT to the test process from `FakeRuntime.on_execute`.
- When changing global options or commands, update README (Usage) and the docs.
