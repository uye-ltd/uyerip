# Notes

## Build Backend

`uv_build` loads the `uyerip` package from `src/`:

```toml
[tool.uv.build-backend]
module-name = "uyerip"
module-root = "src"
```

## Package Metadata at Runtime

`uyerip.utils.meta` reads the installed distribution's name, version, and dependencies. Editable `uv_build` installs omit `top_level.txt`, so `Meta.load_from_installed_package()` resolves the distribution through `direct_url.json` before using `packages_distributions()`.

## structlog Integration

`uyerip.utils.log` connects [structlog](https://www.structlog.org/) to stdlib logging through `ProcessorFormatter`:

- `get_logger()` creates first-party loggers; third-party stdlib loggers use the same handlers.
- Console logs use Rich-style output or JSON when `UYERIP_LOG__FORMAT=json`.
- File logs use JSON in the user log directory; `UYERIP_LOG__DIR` overrides the directory.
- `setup_logging(console=False)` disables console output; `extra=FILE_ONLY` keeps a single record out of the console.
- `setup_logging()` without arguments uses the `LogSettings` defaults and does not read the environment; `main()` passes the loaded settings.
- Timestamps are ISO 8601 in UTC.
- `structlog.contextvars.bind_contextvars()` adds fields to subsequent logs in the current context.

`main()` calls `setup_logging()`. Before setup, structlog writes to stderr to keep JSON command output on stdout valid.

## Output Format Pattern

Commands read the `AppContext` stored by the root callback and call `render_output()`:

```python
app_context = get_app_context(ctx)
render_output(
    {"key": value},
    app_context.output_format,
    text_render=lambda: app_context.console.print(...),
)
```

JSON output goes to stdout; diagnostics go to stderr. In text mode, `render_output()` uses `text_render` when provided and the Rich console otherwise.

## Stdin Piping Pattern

`read_stdin_if_piped()` returns `None` for a TTY and the piped content without trailing line breaks, so `echo hi | uyerip ...` matches `uyerip ... hi`. `read_stdin()` returns stdin unchanged:

```python
result = run_use_case(argument if argument is not None else read_stdin_if_piped())
```

`CliRunner` provides non-TTY stdin in tests, even when no input is passed, so a use case must reject the resulting empty string with `InvalidInputError`.

## Documentation Toolchain

The site is built with [ProperDocs](https://properdocs.org/), a maintained continuation of MkDocs 1.x that reads the same configuration (`properdocs.yml`) and runs MkDocs themes and plugins unchanged. MkDocs 2.0 drops the plugin and theme system, and Material for MkDocs requires `mkdocs<2`, so the `mkdocs` package stays on 1.x as a library dependency of the plugins. Running `properdocs` instead of `mkdocs` also avoids the MkDocs 2.0 warnings printed by Material and the plugins.

[Zensical](https://zensical.org/), the successor to Material for MkDocs, does not support `mkdocs-gen-files` yet; the API reference and configuration pages depend on it.

## Commitizen & Versioning

[Commitizen](https://commitizen-tools.github.io/commitizen/) reads Conventional Commit messages to select the next version and update `CHANGELOG.md`. Its settings are in `pyproject.toml`:

```toml
version_provider = "uv"
update_changelog_on_bump = true
major_version_zero = true
```

The `commit-msg` hook checks Conventional Commit format.
