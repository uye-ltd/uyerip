from collections.abc import Sequence
from typing import Annotated, Any

import typer
from rich.markup import escape
from rich.table import Table

from uyerip.cli.context import AppContext, get_app_context
from uyerip.cli.execution import run_command
from uyerip.runtime import Runtime
from uyerip.services.models import DownloadRecord
from uyerip.services.ports import CancelToken
from uyerip.utils.output import render_output

app = typer.Typer(help="Inspect and edit the download history.")


@app.command("list")
def list_history(
    ctx: typer.Context,
    limit: Annotated[
        int | None, typer.Option("--limit", "-n", help="Show only the newest N downloads.")
    ] = None,
) -> None:
    """List downloaded tracks, newest first."""
    app_context = get_app_context(ctx)

    async def work(runtime: Runtime, _cancel: CancelToken) -> Sequence[DownloadRecord]:
        return await runtime.history(limit)

    records = run_command(app_context, work)

    render_output(
        [record_dict(record) for record in records],
        app_context.output_format,
        text_render=lambda: render_records(app_context, records),
    )


@app.command("forget")
def forget(
    ctx: typer.Context,
    track_ids: Annotated[list[str], typer.Argument(help="Track IDs to remove from the history.")],
) -> None:
    """Remove tracks from the history so they download again."""
    app_context = get_app_context(ctx)

    async def work(runtime: Runtime, _cancel: CancelToken) -> int:
        return await runtime.forget(track_ids)

    count = run_command(app_context, work)

    render_output(
        {"forgotten": count},
        app_context.output_format,
        text_render=lambda: app_context.console.print(f"Removed {count} tracks from the history."),
    )


def record_dict(record: DownloadRecord) -> dict[str, Any]:
    """Convert a record to a JSON-compatible dict."""
    return {
        "track_id": record.track_id,
        "path": str(record.path),
        "quality": record.quality.value,
        "bit_depth": record.bit_depth,
        "sample_rate": record.sample_rate,
        "isrc": record.isrc,
        "album_id": record.album_id,
        "extra_paths": [str(path) for path in record.extra_paths],
        "downloaded_at": record.downloaded_at.isoformat(),
    }


def render_records(app_context: AppContext, records: Sequence[DownloadRecord]) -> None:
    """Print records as a table, or a message when there are none."""
    if not records:
        app_context.console.print("The history is empty.")
        return
    table = Table(show_header=True, header_style="bold")
    for column in ("Track", "Quality", "Downloaded", "Path"):
        table.add_column(column, overflow="fold")
    for record in records:
        table.add_row(
            record.track_id,
            record.quality.value,
            f"{record.downloaded_at:%Y-%m-%d %H:%M}",
            escape(str(record.path)),
        )
    app_context.console.print(table)
