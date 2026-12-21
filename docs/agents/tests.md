# Tests

- `tests/` mirrors the package (`adapters/`, `cli/`, `config/`, `runtime/`, `services/`, `utils/`, `test_main.py`). Test use cases directly in `tests/services/`, and argument parsing, output, and exit codes with `CliRunner` in `tests/cli/`.
- Tests run in parallel (pytest-xdist) and in random order (pytest-randomly); warnings are errors and each test has a 30-second timeout. `poe test` enforces 95% branch coverage. Reproduce an order-dependent failure with `uv run pytest -p randomly --randomly-seed=<seed>` (the seed is printed at the top of the run).
- Autouse fixtures in `tests/conftest.py` remove `UYERIP_*` variables, run each test in a temporary working directory (so a local `.env` is not read), restore logging and structlog configuration, and clear the cached console. Tests must not depend on process-wide state or on each other.
- pytest adds its own capture handlers to the root logger, so assert on the application's handlers only.
- Use-case tests share fakes of every port from `tests/services/fakes.py` (`Harness` builds `DownloadPorts`); `tests/` is a package, so import them as `tests.services.fakes`.
- Test functions and fixtures need type annotations (mypy strict covers `tests/`) but no docstrings.
- Run a focused file or `-k` selection before the full suite.
- When tests need an external program, check for it once in `pytest_configure` (`tests/conftest.py`) and raise `pytest.UsageError` with one clear message.
- Tests never use the network: pytest-socket disables sockets (Unix sockets stay allowed for xdist). Only `tests/integration/` may use it, with `@pytest.mark.enable_socket`.
- `tests/integration/` is collected only with `--live` (`tests/conftest.py`), so `poe test` and `poe check` skip it. Run it with `uv run poe test-live` (serial, fixed order, reads an optional `.env`).
- Typer renders help and errors with Rich ANSI styling; compare `Text.from_ansi(result.output).plain` (from `rich.text`) instead of raw output when asserting option names or rendered messages.
- pytest-asyncio runs in `auto` mode: `async def` tests and fixtures need no marker.
- Adapter tests use `httpx.MockTransport` and hand-written, sanitized JSON in `tests/fixtures/` (fake IDs and tokens only). `tests/adapters/tidal/conftest.py` provides `load_fixture`, `make_http`, and `make_api`; `tests/adapters/spotify/conftest.py` provides `load_fixture` and `make_http`.
- Audio fixtures (0.1 s of silence: FLAC, M4A, MP3, Opus, Vorbis) are in `tests/fixtures/audio/`; copy them to `tmp_path` with the `audio_copy` fixture before writing tags. `make_tags` in `tests/adapters/conftest.py` builds a populated `TrackTags`.
- ffmpeg is optional for the suite: conversion arguments and process handling are tested with a fake `spawn`, and tests that run the real program use `@pytest.mark.skipif(shutil.which("ffmpeg") is None, reason=...)`. With `UYERIP_REQUIRE_FFMPEG=1`, pytest fails at startup if ffmpeg is missing.
- Runtime tests (`tests/runtime/`) build a real `Runtime` with an `httpx.AsyncClient` over `httpx.MockTransport` passed to `build_runtime(settings, client=...)` and temporary session and database paths. Build `Settings` for tests with `Settings.model_validate({...})`.
- CLI tests install `FakeRuntime` (`tests/cli/conftest.py`) through the `fake` fixture, which monkeypatches `uyerip.cli.app.build_runtime`; see the [CLI guide](src/uyerip/cli.md#testing-commands).
