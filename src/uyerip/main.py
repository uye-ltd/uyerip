import sys

from uyerip.cli.app import app
from uyerip.config import load_settings
from uyerip.utils.console import configure_console
from uyerip.utils.log import setup_logging

CONFIG_ERROR_EXIT_CODE = 2


def main() -> None:
    """Initialize logging and the console, then run the CLI."""
    # ValueError covers invalid values, TOML, and JSON; OSError unreadable files and log paths.
    try:
        settings = load_settings()
        setup_logging(settings.log)
    except (ValueError, OSError) as error:
        sys.stderr.write(f"Invalid configuration: {error}\n")
        sys.exit(CONFIG_ERROR_EXIT_CODE)

    configure_console(settings.console)
    app()
