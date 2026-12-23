# Utilities

- `utils` may import `config` and third-party packages, never `cli` or `services`.

| Module | Purpose |
|--------|---------|
| `utils/console.py` | Singleton Rich `Console` with theming; `configure_console(settings)` sets it from `ConsoleSettings`, `get_console()` falls back to the defaults without reading the environment; `build_console(settings, stderr=True)` builds a stderr console for progress bars |
| `utils/log.py` | structlog setup; console and file handlers configured from `LogSettings` |
| `utils/output.py` | `OutputFormat` enum; `render_output()`, `echo_json()`, and `error_json()` helpers |
| `utils/stdin.py` | `is_stdin_piped()`, `read_stdin_if_piped()` |
| `utils/meta.py` | Reads distribution metadata at runtime; scans `direct_url.json` for editable-install compat |
| `utils/format.py` | Rich `Theme` with `info`/`warning`/`danger` styles |
| `utils/progress.py` | Rich `Progress` bar that takes the console as an argument |

- `get_project_meta()` caches its result; `get_console()` returns the console set by `configure_console()` (called from `main`) or one built from default `ConsoleSettings`; tests call `reset_console()`.
- JSON output goes to stdout through `render_output()`/`echo_json()`; diagnostics go to stderr. See the [output and stdin notes](../../../notes.md#output-format-pattern).

## Logging

- `setup_logging()` configures structlog bridged through stdlib via `ProcessorFormatter`: a stderr handler (`ConsoleRenderer`, or JSON with `UYERIP_LOG__FORMAT=json`) and a rotating JSON file handler in the configured or platform user log directory. The stderr handler looks up `sys.stderr` on each write, so records follow Rich's redirection while progress bars are live. Without arguments it uses `LogSettings` defaults and never reads the environment.
- Console tracebacks omit local variables, which can hold tokens.
- First-party code logs through `get_logger()` from `uyerip.utils.log` (`services` use stdlib `logging`), so early logs go to stderr; third-party stdlib loggers share the same handler chain. Use a constant message and pass values as keyword fields. Do not call `structlog.configure()` or `logging.basicConfig()` elsewhere.
- The `httpx` and `httpcore` loggers stay at `WARNING`, also under `--verbose`, because they log full request URLs, including signed audio URLs.
- `setup_logging(console=False)` installs a marked `NullHandler` instead of the stderr handler so `logging.lastResort` stays silent. Records logged with `extra=FILE_ONLY` skip the console handler and still reach the file handler; use it for errors the CLI prints itself.
- Calling `setup_logging()` again replaces only its own handlers; if creating a handler fails, the previous configuration stays.
- Before `setup_logging()` is called (for example in tests), structlog writes to stderr so it never pollutes stdout.
- `structlog.contextvars.bind_contextvars(key=value)` attaches context to every subsequent log line. See [the logging section](../../../architecture.md#logging) and the [structlog notes](../../../notes.md#structlog-integration).
