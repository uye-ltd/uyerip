# Runtime

- `runtime` is the composition root shared by every interface: it builds adapters from `Settings` and wires them into the `services` use cases.
- It imports `adapters`, `services`, `utils`, and `config`. It must not import `typer`, `click`, `rich`, or `uyerip.cli`. import-linter enforces this.
- It owns the lifecycle of shared resources (HTTP client, database, session store) and releases them on exit.
- It takes progress and cancellation through ports (`ProgressSink`, `CancelToken`), so the CLI and a future worker, such as a RabbitMQ consumer, use the same entry points.
- It does not read the environment; `load_settings()` is called by the interface and the settings are passed in.

## Modules

| Module | Purpose |
| --- | --- |
| `runtime/runtime.py` | `Runtime` (async context manager) and `build_runtime(settings, *, client=None, clock=None)` |
| `runtime/options.py` | `default_options(settings)`, `OptionOverrides`, `resolve_options(settings, overrides)`, `parse_conversion_spec` |
| `runtime/control.py` | `SystemClock`, `EventCancelToken`, `new_request_id()` |

- `Runtime` creates the HTTP client (timeouts from `downloads`), the Tidal adapters, and the history database lazily, on first use, and closes them in `__aexit__`; the session store (with its file lock) is created in `__init__`. The clock reaches `TidalAuth`, `TidalSessionManager`, and `RetryPolicy`. `auth status` and `logout` need none of them. A client passed to `build_runtime` is used and not closed (tests inject `httpx.MockTransport`).
- Operations: `execute`, `retry_failed`, `search`, `history`, `forget`, `failures`, `clear_failures`, `start_login`, `wait_for_login`, `import_desktop`, `auth_status`, `logout`, plus `default_options()`, `options(overrides)`, `new_request(refs, options)`, and `request_from_dict(data)` (missing options take the settings' values; for queue messages).
- The ledger is `SqliteLedger` when `database.enabled` and the request's `use_db` are set, otherwise `NullLedger`. History operations use the database whenever it is enabled.
- Overrides: `None` keeps the default. `--convert CODEC[:BITRATE]`, the MP3 320 preset (`mp3_preset`, excluded together with `convert`), and the copy/replace mode combine with the `conversion` settings; a mode without any conversion is `InvalidInputError`.
- A new interface (for example a RabbitMQ consumer) builds `Settings` itself, opens `build_runtime(settings)`, and implements `JobSource`, `ReportSink`, `ProgressSink`, and `CancelToken`; `services.worker.serve` takes `lambda request: runtime.execute(request, sink, cancel)` as its executor.
