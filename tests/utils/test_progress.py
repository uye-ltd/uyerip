from rich.console import Console

from uyerip.utils.progress import generate_progress_bar


def test_generate_progress_bar_uses_supplied_console() -> None:
    console = Console()
    bar = generate_progress_bar(console=console)
    assert bar.console is console
