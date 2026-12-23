# Architecture

Commands are thin: they read input, call a use case through the runtime, and render its result. Use cases do not know about Typer, Rich, or configuration. The core (services, adapters, runtime) is independent of the CLI, so another interface, such as a queue worker (for example RabbitMQ), can sit next to `cli` and reuse it. No such interface exists yet.

| Layer | Location | Responsibility | May import |
| --- | --- | --- | --- |
| Services | `uyerip/services/` | Domain models, ports (Protocols), use cases, and `ServiceError` subclasses | Services and the standard library |
| Adapters | `uyerip/adapters/` | Implementations of service ports: Tidal and Spotify APIs, files, tagging, ffmpeg | Services, utilities, configuration, and third-party libraries |
| Runtime | `uyerip/runtime/` | Composition root shared by all interfaces: settings, adapters, use cases | Adapters, services, utilities, configuration |
| CLI | `uyerip/cli/` | Typer apps, options, `AppContext`, error reporting, output | Runtime, services, utilities, configuration |
| Configuration | `uyerip/config/` | `Settings` with defaults in code, loaded from `UYERIP_*` and `.env` | Pydantic and the standard library |
| Utilities | `uyerip/utils/` | Console, logging, output, stdin, metadata helpers | Configuration and third-party libraries |
| Entry point | `uyerip/main.py` | Validate configuration, set up logging, run the app | All layers |

### Rules

- Layers, from top to bottom: entry point, CLI, runtime, adapters, utilities and services (independent of each other), configuration. A layer may import layers below it. The CLI accesses adapters through the runtime.
- Services import no other layer and none of Typer, Click, Rich, structlog, Pydantic, Pydantic Settings, platformdirs, httpx, mutagen, Pillow, or cryptography. They also cannot import `os`, `fcntl`, `ctypes`, `tempfile`, `shutil`, `subprocess`, `socket`, or `sqlite3`. Use `LibraryStore` for library I/O.
- Runtime imports none of Typer, Click, Rich, or `uyerip.cli`. Adapters also do not import `uyerip.runtime`. Generic adapters (HTTP, transfer, files, ffmpeg, tagging, library store, and session store) do not depend on the Tidal or Spotify adapter, and these two are independent of each other.
- A future interface package (for example `workers`) sits beside `cli`, imports the runtime, and never imports `cli`.
- A module or package whose name starts with `_` is imported only by modules in the same package and its subpackages.
- Only `load_settings()`, called from `main` and the root callback, reads the environment and `.env`. Other code receives settings as arguments, such as `setup_logging(settings.log)`.
- Every package with more than one module has an exhaustive `layers` contract: a new module must be added to it.
- Packages installed only as transitive dependencies are not imported directly.
- Scripts in `docs/` import only the modules they document, such as `uyerip.config.settings`.

import-linter checks the layers (exhaustively per package), the third-party packages of each layer, and direct imports of transitive dependencies with `uv run poe lint-imports`; the contracts are in `pyproject.toml`. Import-linter also checks direct CLI imports of adapters and direct imports of `services._serial` from outside services. Code review checks other private imports and calls to filesystem methods on `Path`, which services use for pure path manipulation.

## An invocation through the layers

1. `main()` loads `Settings` and configures logging from `settings.log`. Invalid configuration or an unusable log directory is printed to stderr without a traceback and exits with code 2. It then configures the console from `settings.console`.
2. The root callback in `cli/app.py` stores an `AppContext` (settings, console, output format, runtime factory) in `ctx.obj`. Commands read it with `get_app_context(ctx)`.
3. A command resolves its input (arguments, `-i FILE`, piped stdin) and builds the options with `resolve_options(settings, overrides)`. Input errors end here with exit code 2.
4. `run_command()` opens `build_runtime(settings)` inside `asyncio.run` and calls the command's `work(runtime, cancel)`. The runtime wires adapters into the use case and records real download attempts in a request journal. Ctrl-C cancels the task; with `graceful=True` (`download`, `retry`), the first Ctrl-C sets the cancel token and the second cancels the task.
5. The use case returns a result or raises a `ServiceError` subclass for an expected failure.
6. The command renders the result with `render_output()` or `render_run()`: JSON on stdout for `--output-format json`, Rich text otherwise. Progress bars and prompts go to stderr.
7. For downloads, `require_complete(report)` then turns failed tracks into exit code 3 and a cancelled run into 130.

The download use case reads embedded ownership tags to identify files it can skip or replace. The runtime exposes those records through `history list` and uses request journals to replay a request through `retry`.

The download pipeline uses `LibraryStore` to stage audio before updating existing files and recovers interrupted chronological numbering per folder. A storage failure in one output folder leaves other folders eligible to continue.

Tracks of one folder download in parallel. The pipeline holds the folder lock only to choose the output file and, after the audio is fetched or converted, tagged, and verified, to publish it. Before publishing it checks again for a matching file, picks another name if the chosen one was taken, and fails if a file to replace or a local conversion source changed. Outputs with a sequence number are the exception: they are processed one at a time under the lock, because the number is part of the ownership tag. Jobs with the same planned path in one run wait for each other before taking a download slot, so a repeated track is fetched once. Staged files older than 24 hours are removed when a download next locks their folder.

Publishing to a new path uses an atomic operation that preserves any existing destination. On Linux and macOS, the file adapter can use a native rename with the same guarantee when the filesystem does not support hard links.

## Errors and exit codes

The root app uses `ServiceErrorGroup` (`cli/errors.py`). It catches `ServiceError` raised by any command, writes the message to stderr, and exits with the error's `exit_code`. With `--output-format json` the message is a JSON object, so stdout stays empty:

```json
{"error": {"type": "InvalidInputError", "message": "argument required (or pipe input via stdin)"}}
```

| Error | Exit code |
| --- | --- |
| `ServiceError` | 1 |
| `InvalidInputError` | 2, the same as Click usage errors |
| `DownloadIncompleteError` (some tracks failed) | 3 |
| `AuthRequiredError` | 4 |
| `TidalApiError` | 5 |
| `ToolMissingError` (ffmpeg) | 6 |
| `MediaError` (tagging or conversion failed) | 7 |
| `StorageError` (library storage) and its subclass `JournalError` (request journal) | 8 |
| `PlaybackDeniedError` (client not allowed to play streams) | 9 |
| `SpotifyApiError` | 10 |
| `SpotifyAuthRequiredError` (Spotify not configured or login expired) | 11 |
| `RunCancelledError` (cancelled by the user) | 130 |

`NotFoundError` and `NotStreamableError` (exit code 1) are per-track errors: the download use case records them as a failed `TrackOutcome` and continues the run. `TidalApiError`, `SpotifyApiError`, and `SpotifyAuthRequiredError` raised while resolving are recorded the same way, so Tidal references continue when Spotify is not configured. A Spotify item without a match on Tidal is a `NotFoundError`. A track without a valid path (its name template cannot be rendered, or its folder leaves the download root) is also a failed outcome with `InvalidInputError`. `AssetNotReadyError` (a `NotStreamableError` for Tidal's 401 subStatus 4005) is also per-track and falls back to a lower quality; when it occurs on every quality of a streamable track, that track fails with `AssetNotReadyError`. While a run has not proven playback (no stream was returned and no track was already on disk), the use case raises `PlaybackDeniedError` (a subclass of `AuthRequiredError`) instead: at once after 10 such tracks, or at the end of a run that was not cancelled. `AuthRequiredError`, `PlaybackDeniedError`, and `ToolMissingError` abort a run. A cancelled run returns a partial `RunReport` with `cancelled` set; `require_complete(report)` turns it into `RunCancelledError` (130) and failed tracks into `DownloadIncompleteError` (3).

Add a subclass with its own `exit_code` for each new kind of expected failure. Unexpected exceptions are not caught and keep their traceback. `ServiceErrorGroup` also logs the error with its traceback to the log file only (`extra=FILE_ONLY`), so the message appears on the console once.

## Logging

`uyerip.utils.log.setup_logging()` configures logging for one process:

1. Without arguments it uses the `LogSettings` defaults; it never reads the environment.
2. It creates all handlers first; if one fails, the previous configuration stays in place.
3. It replaces the handlers it created before and keeps all others.
4. It adds a stderr handler (console or JSON) and a rotating JSON file handler. With `console=False` it adds a no-op handler instead of the stderr handler, so `logging.lastResort` does not print either.
5. It configures structlog to render through the same stdlib handlers, so structlog and stdlib records share one format.
6. It sets the `httpx` and `httpcore` loggers to `WARNING`, because they log request URLs, including signed audio URLs.

A record logged with `extra=FILE_ONLY` skips the console handler and still reaches the file handler. Use cases do not log the errors they raise; the CLI reports them. They log unexpected errors that they handle, through stdlib `logging` with the traceback: `download` to the file only, because the report shows the failed track, and `worker` as a normal record for a rejected job.

## Adding a command

- Put the use case and its result type in `services/`. Raise a `ServiceError` subclass instead of calling `typer.Exit`.
- Expose the use case as a `Runtime` method (`runtime/runtime.py`).
- Add a command in `cli/commands/`: read `AppContext`, call the runtime through `run_command()`, render the result. Register the command or group in `cli/app.py` and add the module to the command-modules contract in `pyproject.toml`.
- Test the use case directly in `tests/services/`, the `Runtime` method in `tests/runtime/`, and the argument parsing, output, and exit codes with `CliRunner` and a fake runtime in `tests/cli/`.

## Future interfaces

A queue worker (for example RabbitMQ) is a new package beside `cli` that imports the runtime and never `cli`; add it to the layer contracts. The ports it needs exist in `services/ports.py`; the broker client itself is not implemented.

- `JobSource`: an async iterator of `JobHandle`s. A handle exposes `request` (a `DownloadRequest`; build it in the adapter with `Runtime.request_from_dict(message_body)`, which raises `InvalidInputError` for a bad payload), `ack()`, and `nack(requeue=...)`.
- `ReportSink`: `publish(report)` sends the `RunReport` (`report.to_dict()`) to a reply queue.
- `services.worker.serve(jobs, execute, reports, cancel, clock)` loops over the source using `lambda request: runtime.execute(request, sink, cancel)` as `execute`. It acks completed runs (even with failed tracks) and unreadable requests, requeues transient errors, journal failures (`JournalError`), and cancelled runs, and rejects playback denial (`PlaybackDeniedError`) and unexpected errors without requeue. Failed publish, ack, and nack calls increment `WorkerStats.transport_errors` and the worker continues to the next job. A publish failure triggers requeue. Errors retrieving jobs from the source propagate.
- The worker owns the `Runtime` (`async with build_runtime(load_settings())`), a `CancelToken` set on SIGTERM, and a `ProgressSink` (a no-op or a logging sink).
