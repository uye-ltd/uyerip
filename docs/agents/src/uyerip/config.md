# Configuration

- `src/uyerip/config/settings.py` defines `Settings` (Pydantic `BaseSettings`, prefix `UYERIP_`, nested delimiter `__`) with defaults in code and one `BaseModel` section per prefix: console, log, tidal, spotify, downloads, naming, layout, playlists, artist, artwork, metadata, conversion (`UYERIP_<SECTION>__*`).
- Priority is init kwargs, environment, `.env`, TOML file, defaults, set in `Settings.settings_customise_sources`. The TOML path comes from `config_file_path()` (`UYERIP_CONFIG_FILE`, else `config.toml` in the platform user config directory); a missing file is ignored. `UYERIP_CONFIG_FILE` is not a settings field and is documented in README only.
- Only `load_settings()` reads the environment and `.env`; empty values use defaults. `main` and the root callback call it; `setup_logging()`, `configure_console()`, and `build_console()` take a section instead of reading the environment themselves.
- `config` imports only Pydantic, Pydantic Settings, platformdirs, and the standard library; it imports no other layer.
- Every setting needs a `Field(description=...)` and a line in `.env.example`; tests in `tests/config/` enforce both. The docs configuration page is generated from `Settings`; see the [docs guide](../../docs.md).
- When changing settings, update `.env.example`, README, and the docs.
- A setting that holds a credential is a `SecretStr` and gets step-by-step instructions in a README "Credentials" section in the same change.
- Name templates are validated at load against the allowed-field constants in `settings.py` (`ALBUM_FIELDS`, `TRACK_FIELDS`, `PLAYLIST_FIELDS`); services render names with their own code and do not import them.
- Tests: the autouse fixture points `UYERIP_CONFIG_FILE` at a missing temporary file so the developer's real config is never read.
