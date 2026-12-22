from pathlib import Path
from typing import Any

import typer

from uyerip.cli.context import get_app_context
from uyerip.config import Settings
from uyerip.config.settings import config_file_path
from uyerip.runtime.journal import journal_dir
from uyerip.utils.output import render_output

app = typer.Typer(help="Show the effective configuration and file locations.")


@app.command("show")
def show(ctx: typer.Context) -> None:
    """Show the effective settings; secrets are masked."""
    app_context = get_app_context(ctx)
    data = app_context.settings.model_dump(mode="json")

    render_output(
        data,
        app_context.output_format,
        text_render=lambda: typer.echo("\n".join(flatten(data))),
    )


@app.command("path")
def path(ctx: typer.Context) -> None:
    """Show where settings, the sessions, and logs live."""
    app_context = get_app_context(ctx)
    locations = locate(app_context.settings)

    render_output(
        locations,
        app_context.output_format,
        text_render=lambda: typer.echo(
            "\n".join(f"{name}: {where}" for name, where in locations.items())
        ),
    )


def flatten(data: dict[str, Any], prefix: str = "") -> list[str]:
    """Render nested settings as `section.key = value` lines."""
    lines: list[str] = []
    for key, value in data.items():
        name = f"{prefix}{key}"
        if isinstance(value, dict):
            lines.extend(flatten(value, f"{name}."))
        else:
            lines.append(f"{name} = {value}")
    return lines


def locate(settings: Settings) -> dict[str, str]:
    """Map each configuration or data file to its resolved path."""
    return {
        "config_file": str(config_file_path()),
        "env_file": str(Path.cwd() / ".env"),
        "session_file": str(settings.tidal.resolved_session_file),
        "spotify_session_file": str(settings.spotify.resolved_session_file),
        "download_logs": str(journal_dir(settings.log)),
        "log_dir": str(settings.log.resolved_dir),
        "log_file": str(settings.log.resolved_dir / settings.log.file_name),
    }
