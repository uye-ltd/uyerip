from functools import cache

from rich.console import Console

from uyerip.config import ConsoleSettings, load_settings
from uyerip.utils.format import get_theme


def build_console(settings: ConsoleSettings, *, stderr: bool = False) -> Console:
    """Create a themed Rich console from console settings, writing to stderr when asked."""
    return Console(theme=get_theme(), stderr=stderr, **settings.model_dump())


@cache
def get_console() -> Console:
    """Return the shared Rich console."""
    return build_console(load_settings().console)
