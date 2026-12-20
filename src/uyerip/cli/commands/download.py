from pathlib import Path
from typing import Annotated

import typer

from uyerip.cli.context import get_app_context
from uyerip.cli.execution import run_command
from uyerip.cli.input import collect_refs
from uyerip.cli.options import (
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
from uyerip.runtime import OptionOverrides, Runtime, resolve_options
from uyerip.services.download import require_complete
from uyerip.services.models import ItemKind, PlaylistLayout, RunReport
from uyerip.services.ports import CancelToken


def download(  # noqa: PLR0913 - one parameter per command-line option
    ctx: typer.Context,
    refs: Annotated[
        list[str] | None,
        typer.Argument(help="Tidal URLs or kind:id references; stdin is read when none are given."),
    ] = None,
    *,
    input_file: Annotated[
        Path | None,
        typer.Option("--input", "-i", help="File with one reference per line; `-` reads stdin."),
    ] = None,
    kind: Annotated[
        ItemKind,
        typer.Option("--type", help="Kind of bare numeric IDs.", case_sensitive=False),
    ] = ItemKind.TRACK,
    quality: QualityOption = None,
    output_dir: OutputDirOption = None,
    force: Annotated[
        bool, typer.Option("--force", help="Download tracks that the history already lists.")
    ] = False,
    no_db: Annotated[
        bool, typer.Option("--no-db", help="Neither read nor write the history database.")
    ] = False,
    playlist_layout: Annotated[
        PlaylistLayout | None,
        typer.Option(
            "--playlist-layout",
            case_sensitive=False,
            help="`folder`: tracks in the playlist folder; `library`: in their album folders.",
        ),
    ] = None,
    playlist_as_album: Annotated[
        bool | None,
        typer.Option(
            "--playlist-as-album/--original-album",
            help="Tag playlist tracks with the playlist name as the album (folder layout).",
        ),
    ] = None,
    renumber: Annotated[
        bool | None,
        typer.Option(
            "--renumber/--no-renumber",
            help="Number playlist tracks by position (folder layout).",
        ),
    ] = None,
    convert: ConvertOption = None,
    keep_original: KeepOriginalOption = None,
    mp3_320: Mp3Option = False,
    flac: FlacOutputOption = False,
    mp3: Mp3OutputOption = None,
    dry_run: DryRunOption = False,
) -> None:
    """Download tracks, albums, playlists, mixes, artists, or favorites."""
    app_context = get_app_context(ctx)
    parsed = collect_refs(refs, input_file, kind)
    options = resolve_options(
        app_context.settings,
        OptionOverrides(
            quality=quality,
            output_dir=None if output_dir is None else output_dir.expanduser(),
            force=True if force else None,
            use_db=False if no_db else None,
            playlist_layout=playlist_layout,
            album_as_playlist=playlist_as_album,
            renumber=renumber,
            convert=convert,
            conversion_mode=conversion_mode(keep_original),
            mp3_preset=mp3_320,
            flac=flac,
            mp3=mp3,
            dry_run=True if dry_run else None,
        ),
    )

    async def work(runtime: Runtime, cancel: CancelToken) -> RunReport:
        request = runtime.new_request(parsed, options)
        return await run_with_progress(
            app_context,
            request.request_id,
            lambda sink: runtime.execute(request, sink, cancel),
        )

    report = run_command(app_context, work)

    render_run(app_context, report)
    require_complete(report)
