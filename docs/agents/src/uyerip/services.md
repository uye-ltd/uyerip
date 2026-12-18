# Services

- `services` holds use cases, their result types, and the `ServiceError` hierarchy. It imports only the standard library and other `services` modules: never Typer, Click, Rich, structlog, Pydantic Settings, platformdirs, `uyerip.cli`, `uyerip.config`, or `uyerip.utils`. import-linter enforces this.
- Modules, from top to bottom (an exhaustive import-linter `layers` contract): `ports` (Protocols that adapters and interfaces implement), `jobs` (`DownloadOptions`, `DownloadRequest`, progress events), `naming` and `refs` (pure path and reference functions), `models` (frozen dataclasses and enums), `_serial` (dict validation for `from_dict`), `errors`. Add a new module to the contract in `pyproject.toml`.
- Domain types are frozen, slotted dataclasses. Types that cross an interface boundary (`DownloadRequest`, `RunReport`, `TrackOutcome`, events) have `to_dict`/`from_dict` with a `schema_version`; `from_dict` raises `InvalidInputError` on bad input.
- `naming.ALBUM_FIELDS`, `TRACK_FIELDS`, and `PLAYLIST_FIELDS` must equal the constants in `config/settings.py`; a test checks it. Option dataclasses mirror settings sections and their defaults; the runtime builds them from settings.
- Use cases take plain values (or settings sections passed by the caller) as arguments and return a result; they do not print or read the environment.
- Expected failures raise a `ServiceError` subclass with its own `exit_code` class attribute instead of `typer.Exit`. `InvalidInputError` exits with 2, the same as Click usage errors. Add the new error to [the error table](../../../architecture.md#errors-and-exit-codes).
- Use cases do not log the errors they raise; `ServiceErrorGroup` reports them.
- To add a use case: put it in `src/uyerip/services/`, test it directly in `tests/services/`, and expose it through a command; see the [CLI guide](cli.md).
