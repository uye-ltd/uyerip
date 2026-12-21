# Runtime

- `runtime` is the composition root shared by every interface: it builds adapters from `Settings` and wires them into the `services` use cases.
- It imports `adapters`, `services`, `utils`, and `config`. It must not import `typer`, `click`, `rich`, or `uyerip.cli`. import-linter enforces this.
- It owns the lifecycle of shared resources (HTTP client and session store) and releases them on exit.
- It takes progress and cancellation through ports (`ProgressSink`, `CancelToken`), so the CLI and a future worker, such as a RabbitMQ consumer, use the same entry points.
- It does not read the environment; `load_settings()` is called by the interface and the settings are passed in.

## Modules

| Module | Purpose |
| --- | --- |
| `runtime/runtime.py` | `Runtime` (async context manager) and `build_runtime(settings, *, client=None, clock=None)` |
| `runtime/options.py` | `default_options(settings)`, `OptionOverrides`, `resolve_options(settings, overrides)` |
| `runtime/journal.py` | Record download attempts and reload retained requests |
| `runtime/control.py` | `SystemClock`, `EventCancelToken`, `new_request_id()` |

- `Runtime` creates the HTTP client (timeouts from `downloads`), and the Tidal adapters lazily, on first use, and closes them in `__aexit__`; the session store (with its file lock) is created in `__init__`. The Spotify session store is also created there. The Spotify adapters are built lazily with their own rate limiter and only with a client ID: without one `DownloadPorts.spotify` is None and Spotify references fail as items. Without a client secret everything is read with the user's login. A Tidal-only run makes no Spotify request and reads no Spotify session. The clock reaches `TidalAuth`, `TidalSessionManager`, and `adapters.transfer.RetryPolicy`. `auth status`, `logout`, `spotify status`, and `spotify logout` need none of them. A client passed to `build_runtime` is used and not closed (tests inject `httpx.MockTransport`).
- Operations: `execute`, `retry_request`, `search`, `history`, `start_login`, `wait_for_login`, `import_desktop`, `auth_status`, `logout`, `spotify_login`, `spotify_status`, `spotify_logout`, plus `default_options()`, `options(overrides)`, `new_request(refs, options)`, and `request_from_dict(data)` (missing options take the settings' values; for queue messages).
- `execute()` records real attempts in the log directory. `retry_request()` rebuilds a retained request with a fresh ID. Each execution gets a fresh library store, so publication probes are cached for that run. `history()` passes a library store to the history use case to scan the download root for embedded ownership tags.
- An unset CLI override keeps the configured default. `--flac` and `--mp3` select the requested audio outputs.
- A new interface (for example a RabbitMQ consumer) builds `Settings` itself, opens `build_runtime(settings)`, and implements `JobSource`, `ReportSink`, `ProgressSink`, and `CancelToken`; `services.worker.serve` takes `lambda request: runtime.execute(request, sink, cancel)` as its executor.
