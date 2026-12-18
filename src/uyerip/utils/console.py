from rich.console import Console

from uyerip.config import ConsoleSettings
from uyerip.utils.format import get_theme

_console: Console | None = None


def build_console(settings: ConsoleSettings, *, stderr: bool = False) -> Console:
    """Create a themed Rich console from console settings, writing to stderr when asked."""
    return Console(theme=get_theme(), stderr=stderr, **settings.model_dump())


def configure_console(settings: ConsoleSettings) -> None:
    """Replace the shared Rich console with one built from the given settings."""
    global _console  # noqa: PLW0603 - the shared console is a process-wide singleton
    _console = build_console(settings)


def get_console() -> Console:
    """Return the shared Rich console; without `configure_console` it uses default settings."""
    global _console  # noqa: PLW0603 - the shared console is a process-wide singleton
    if _console is None:
        _console = build_console(ConsoleSettings())
    return _console


def reset_console() -> None:
    """Drop the shared console so the next `get_console()` builds a new one."""
    global _console  # noqa: PLW0603 - the shared console is a process-wide singleton
    _console = None
