import logging
from typing import Annotated

from typer import Context, Option, Typer

from uyerip.cli.callbacks import meta as meta_callbacks
from uyerip.cli.commands import (
    auth_app,
    completion_app,
    config_app,
    download,
    history_app,
    retry,
    search,
    spotify_app,
)
from uyerip.cli.context import AppContext
from uyerip.cli.errors import ServiceErrorGroup
from uyerip.cli.options import AudioOutputCommand
from uyerip.config import load_settings
from uyerip.runtime import build_runtime
from uyerip.utils.console import get_console
from uyerip.utils.output import OutputFormat

app = Typer(cls=ServiceErrorGroup)
app.command("download", cls=AudioOutputCommand)(download)
app.command("retry")(retry)
app.command("search")(search)
app.add_typer(auth_app, name="auth")
app.add_typer(spotify_app, name="spotify")
app.add_typer(history_app, name="history")
app.add_typer(config_app, name="config")
app.add_typer(completion_app, name="completion")


@app.callback()
def main(
    ctx: Context,
    version: Annotated[  # noqa: ARG001
        bool,
        Option(
            "--version",
            "-v",
            help="Show the application's version and exit.",
            callback=meta_callbacks.version_cb,
            is_eager=True,
        ),
    ] = False,
    authors: Annotated[  # noqa: ARG001
        bool,
        Option(
            "--authors",
            "-A",
            help="Show the application's authors contacts and exit.",
            callback=meta_callbacks.authors_cb,
            is_eager=True,
        ),
    ] = False,
    verbose: Annotated[
        bool,
        Option(
            "--verbose",
            "-V",
            help="Enable verbose (DEBUG) logging.",
        ),
    ] = False,
    output_format: Annotated[
        OutputFormat,
        Option(
            "--output-format",
            "-f",
            help="Output format.",
        ),
    ] = OutputFormat.text,
) -> None:
    """Create the invocation context and set the logging level for CLI commands."""
    ctx.obj = AppContext(
        settings=load_settings(),
        console=get_console(),
        output_format=output_format,
        runtime_factory=build_runtime,
    )
    if verbose:
        root = logging.getLogger()
        root.setLevel(logging.DEBUG)
        for handler in root.handlers:
            handler.setLevel(logging.DEBUG)
