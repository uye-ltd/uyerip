from collections.abc import Sequence
from typing import Annotated, Any

import typer
from rich.markup import escape
from rich.table import Table

from uyerip.cli.context import AppContext, get_app_context
from uyerip.cli.execution import run_command
from uyerip.cli.options import (
    AudioOutputCommand,
    ConvertOption,
    DryRunOption,
    FlacOutputOption,
    KeepOriginalOption,
    Mp3Option,
    Mp3OutputOption,
    OutputDirOption,
    QualityOption,
    conversion_mode,
)
from uyerip.cli.reporting import render_run, run_with_progress
from uyerip.runtime import OptionOverrides, Runtime, new_request_id, resolve_options
from uyerip.services.download import require_complete
from uyerip.services.models import FailureRecord, ItemKind, RunReport
from uyerip.services.ports import CancelToken
from uyerip.services.refs import parse_refs
from uyerip.utils.output import render_output

app = typer.Typer(help="List, retry, or clear failed downloads.")


@app.command("list")
def list_failed(ctx: typer.Context) -> None:
    """List references whose download failed, newest first."""
    app_context = get_app_context(ctx)

    async def work(runtime: Runtime, _cancel: CancelToken) -> Sequence[FailureRecord]:
        return await runtime.failures()

    records = run_command(app_context, work)

    render_output(
        [record_dict(record) for record in records],
        app_context.output_format,
        text_render=lambda: render_records(app_context, records),
    )


@app.command("retry", cls=AudioOutputCommand)
def retry(  # noqa: PLR0913 - one parameter per command-line option
    ctx: typer.Context,
    *,
    quality: QualityOption = None,
    output_dir: OutputDirOption = None,
    convert: ConvertOption = None,
    keep_original: KeepOriginalOption = None,
    mp3_320: Mp3Option = False,
    flac: FlacOutputOption = False,
    mp3: Mp3OutputOption = None,
    dry_run: DryRunOption = False,
) -> None:
    """Download every failed reference again; those that succeed leave the list."""
    app_context = get_app_context(ctx)
    options = resolve_options(
        app_context.settings,
        OptionOverrides(
            quality=quality,
            output_dir=None if output_dir is None else output_dir.expanduser(),
            convert=convert,
            conversion_mode=conversion_mode(keep_original),
            mp3_preset=mp3_320,
            flac=flac,
            mp3=mp3,
            dry_run=True if dry_run else None,
        ),
    )

    async def work(runtime: Runtime, cancel: CancelToken) -> RunReport:
        request_id = new_request_id()
        return await run_with_progress(
            app_context,
            request_id,
            lambda sink: runtime.retry_failed(options, sink, cancel, request_id),
        )

    report = run_command(app_context, work)

    render_run(app_context, report)
    require_complete(report)


@app.command("clear")
def clear(
    ctx: typer.Context,
    refs: Annotated[
        list[str] | None,
        typer.Argument(help="References to remove from the list; all when omitted."),
    ] = None,
) -> None:
    """Remove failures from the list without downloading."""
    app_context = get_app_context(ctx)
    parsed = parse_refs(refs, ItemKind.TRACK) if refs else None

    async def work(runtime: Runtime, _cancel: CancelToken) -> int:
        return await runtime.clear_failures(parsed)

    count = run_command(app_context, work)

    render_output(
        {"cleared": count},
        app_context.output_format,
        text_render=lambda: app_context.console.print(f"Cleared {count} failures."),
    )


def record_dict(record: FailureRecord) -> dict[str, Any]:
    """Convert a record to a JSON-compatible dict."""
    return {
        "ref": str(record.ref),
        "reason": record.reason,
        "attempts": record.attempts,
        "last_failed_at": record.last_failed_at.isoformat(),
    }


def render_records(app_context: AppContext, records: Sequence[FailureRecord]) -> None:
    """Print records as a table, or a message when there are none."""
    if not records:
        app_context.console.print("No failed downloads.")
        return
    table = Table(show_header=True, header_style="bold")
    for column in ("Reference", "Attempts", "Last failed", "Reason"):
        table.add_column(column, overflow="fold")
    for record in records:
        table.add_row(
            str(record.ref),
            str(record.attempts),
            f"{record.last_failed_at:%Y-%m-%d %H:%M}",
            escape(record.reason),
        )
    app_context.console.print(table)
