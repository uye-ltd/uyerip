from collections.abc import Sequence
from typing import Annotated, Any

import typer
from rich.markup import escape
from rich.table import Table

from uyerip.cli.context import AppContext, get_app_context
from uyerip.cli.execution import run_command
from uyerip.cli.options import OutputDirOption
from uyerip.runtime import Runtime
from uyerip.services.history import HistoryEntry
from uyerip.services.ports import CancelToken
from uyerip.utils.output import render_output

app = typer.Typer(help="Inspect tagged downloads.")


@app.command("list")
def list_history(
    ctx: typer.Context,
    output_dir: OutputDirOption = None,
    limit: Annotated[
        int | None, typer.Option("--limit", "-n", min=1, help="Show only the newest N downloads.")
    ] = None,
) -> None:
    """List downloaded tracks, newest first."""
    app_context = get_app_context(ctx)

    async def work(runtime: Runtime, _cancel: CancelToken) -> Sequence[HistoryEntry]:
        return await runtime.history(
            limit, output_dir=None if output_dir is None else output_dir.expanduser()
        )

    records = run_command(app_context, work)

    render_output(
        [record_dict(record) for record in records],
        app_context.output_format,
        text_render=lambda: render_records(app_context, records),
    )


def record_dict(record: HistoryEntry) -> dict[str, Any]:
    """Convert a tagged file to a JSON-compatible dict."""
    identity = record.identity
    return {
        "track_id": identity.track_id,
        "album_id": identity.album_id,
        "release_type": identity.release_type.value,
        "release_date": None
        if identity.release_date is None
        else identity.release_date.isoformat(),
        "source": identity.source,
        "saved_at": identity.saved_at.isoformat(),
        "quality": identity.quality.value,
        "role": identity.role,
        "numbered": identity.numbered,
        "codec": identity.codec,
        "profile": identity.profile,
        "placement": identity.placement,
        "bit_depth": identity.bit_depth,
        "sample_rate": identity.sample_rate,
        "isrc": identity.isrc,
        "path": str(record.path),
    }


def render_records(app_context: AppContext, records: Sequence[HistoryEntry]) -> None:
    """Print records as a table, or a message when there are none."""
    if not records:
        app_context.console.print("The history is empty.")
        return
    table = Table(show_header=True, header_style="bold")
    for column in ("Track", "Quality", "Role", "Saved", "Path"):
        table.add_column(column, overflow="fold")
    for record in records:
        table.add_row(
            record.identity.track_id,
            record.identity.quality.value,
            escape(record.identity.role),
            f"{record.identity.saved_at:%Y-%m-%d %H:%M}",
            escape(str(record.path)),
        )
    app_context.console.print(table)
