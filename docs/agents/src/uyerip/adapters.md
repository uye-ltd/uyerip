# Adapters

- `adapters` implements the ports defined in `services` for external systems: the Tidal API (`adapters/tidal/`), file download, tagging, artwork, SQLite, ffmpeg, and the session store.
- It may import `services` (models, ports, errors), `utils` (for `get_logger`), `config` (settings sections passed as arguments), and third-party libraries such as `httpx`, `mutagen`, `PIL`, `cryptography`, and `pydantic`.
- It must not import `typer`, `click`, `rich`, `uyerip.cli`, or `uyerip.runtime`. import-linter enforces this.
- Pydantic response models stay inside adapters and are mapped to `services` dataclasses; they do not leak into use cases.
- Adapters do not read the environment. The runtime passes settings in.
- Tests use `httpx.MockTransport` and local fixtures; they never use the network.
- Modules, from top to bottom (exhaustive import-linter `layers` contracts; add new modules to them in `pyproject.toml`):
  - `adapters`: `tidal | session_store` (independent of each other).
  - `adapters.tidal`: `auth | catalog | session | streams` > `http` > `crypto | desktop | limiter | schemas`.
- `tidal/http.py`: `build_client()` creates the shared `httpx.AsyncClient`; `TidalHttp` retries 429, 5xx, and network errors (`RetryPolicy`, honoring `Retry-After`) and applies the `TokenBucket` limiter; `TidalApi` adds `countryCode` and the bearer token, refreshes once on 401 through its `Credentials`, and maps 404 to `NotFoundError` and other errors to `TidalApiError`.
- `tidal/session.py`: `TidalSessionManager` is the `Credentials` of `TidalApi`. It loads the session from the `SessionStore`, refreshes it shortly before expiry or after a 401 while holding the store's file lock, and saves it.
- `tidal/crypto.py`: `decrypt_key_id()` turns a manifest `keyId` into `StreamInfo.encryption_key`; `make_decryptor()` decrypts the stream incrementally.
- Never log tokens, keys, or `Authorization` headers. Log with constant messages and keyword fields.
- Inject clocks, sleeps, and transports so tests run without waiting or network.
