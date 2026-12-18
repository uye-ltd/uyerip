# Runtime

- `runtime` is the composition root shared by every interface: it builds adapters from `Settings` and wires them into the `services` use cases.
- It imports `adapters`, `services`, `utils`, and `config`. It must not import `typer`, `click`, `rich`, or `uyerip.cli`. import-linter enforces this.
- It owns the lifecycle of shared resources (HTTP client, database, session store) and releases them on exit.
- It takes progress and cancellation through ports (`ProgressSink`, `CancelToken`), so the CLI and a future worker, such as a RabbitMQ consumer, use the same entry points.
- It does not read the environment; `load_settings()` is called by the interface and the settings are passed in.
