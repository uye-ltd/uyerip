from collections.abc import Callable
from dataclasses import dataclass

import typer
from rich.console import Console

from uyerip.config import Settings
from uyerip.runtime import Runtime
from uyerip.utils.output import OutputFormat

type RuntimeFactory = Callable[[Settings], Runtime]


@dataclass(frozen=True, slots=True)
class AppContext:
    """Hold the settings, console, output format, and runtime factory of one CLI invocation."""

    settings: Settings
    console: Console
    output_format: OutputFormat
    runtime_factory: RuntimeFactory


def get_app_context(ctx: typer.Context) -> AppContext:
    """Return the context created by the root callback."""
    app_context = ctx.find_object(AppContext)
    if app_context is None:
        raise RuntimeError("AppContext is missing; invoke commands through the root app")
    return app_context
