from collections.abc import Sequence
from enum import StrEnum
from typing import Annotated, Any

import typer
from rich.console import Console
from rich.markup import escape
from rich.table import Table

from uyerip.cli.context import get_app_context
from uyerip.cli.execution import run_command
from uyerip.runtime import Runtime
from uyerip.services.errors import InvalidInputError
from uyerip.services.models import ItemKind, SearchHit
from uyerip.services.ports import CancelToken
from uyerip.utils.output import OutputFormat, render_output


class SearchKind(StrEnum):
    """Kinds of items the catalog search supports."""

    track = "track"
    album = "album"
    artist = "artist"
    playlist = "playlist"


def search(
    ctx: typer.Context,
    kind: Annotated[SearchKind, typer.Argument(help="Kind of item to search for.")],
    query: Annotated[str, typer.Argument(help="Search text.")],
    limit: Annotated[int, typer.Option("--limit", "-n", help="Maximum number of results.")] = 10,
    refs: Annotated[
        bool, typer.Option("--refs", help="Print one kind:id per line, for piping into `download`.")
    ] = False,
) -> None:
    """Search the Tidal catalog."""
    app_context = get_app_context(ctx)
    if refs and app_context.output_format == OutputFormat.json:
        raise InvalidInputError("--refs cannot be combined with --output-format json")

    async def work(runtime: Runtime, _cancel: CancelToken) -> Sequence[SearchHit]:
        return await runtime.search(ItemKind(kind.value), query, limit)

    hits = run_command(app_context, work)

    if refs:
        for hit in hits:
            typer.echo(str(hit.ref))
        return
    render_output(
        [hit_dict(hit) for hit in hits],
        app_context.output_format,
        text_render=lambda: render_hits(app_context.console, hits),
    )


def hit_dict(hit: SearchHit) -> dict[str, Any]:
    """Convert a hit to a JSON-compatible dict."""
    return {
        "ref": str(hit.ref),
        "kind": hit.ref.kind.value,
        "id": hit.ref.id,
        "title": hit.title,
        "subtitle": hit.subtitle,
        "year": hit.year,
        "quality": None if hit.quality is None else hit.quality.value,
        "explicit": hit.explicit,
        "url": hit.ref.url,
    }


def render_hits(console: Console, hits: Sequence[SearchHit]) -> None:
    """Print hits as a table."""
    table = Table(show_header=True, header_style="bold")
    for column in ("ID", "Title", "Artist", "Year / quality", "URL"):
        table.add_column(column, overflow="fold")
    for hit in hits:
        detail = " ".join(str(part) for part in (hit.year, hit.quality) if part)
        table.add_row(
            hit.ref.id,
            escape(hit.title),
            escape(hit.subtitle),
            detail,
            hit.ref.url or "",
        )
    console.print(table)
