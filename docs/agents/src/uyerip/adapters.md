# Adapters

- `adapters` implements the ports defined in `services` for external systems: the Tidal API (`adapters/tidal/`), file download, tagging, artwork, SQLite, ffmpeg, and the session store.
- It may import `services` (models, ports, errors), `utils` (for `get_logger`), `config` (settings sections passed as arguments), and third-party libraries such as `httpx`, `mutagen`, `PIL`, `cryptography`, and `pydantic`.
- It must not import `typer`, `click`, `rich`, `uyerip.cli`, or `uyerip.runtime`. import-linter enforces this.
- Pydantic response models stay inside adapters and are mapped to `services` dataclasses; they do not leak into use cases.
- Adapters do not read the environment. The runtime passes settings in.
- Tests use `httpx.MockTransport` and local fixtures; they never use the network.
