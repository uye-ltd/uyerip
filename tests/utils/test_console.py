import pytest
from rich.console import Console

from uyerip.config import ConsoleSettings
from uyerip.utils.console import build_console, configure_console, get_console


def test_build_console_applies_settings() -> None:
    console = build_console(ConsoleSettings(width=120, no_color=True, quiet=True))
    assert console.width == 120
    assert console.no_color is True
    assert console.quiet is True


def test_build_console_uses_project_theme() -> None:
    console = build_console(ConsoleSettings())
    assert console.get_style("danger").color is not None


def test_get_console_returns_console_instance() -> None:
    assert isinstance(get_console(), Console)


def test_get_console_is_cached() -> None:
    assert get_console() is get_console()


def test_get_console_ignores_environment_without_configure(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("UYERIP_CONSOLE__WIDTH", "77")
    assert get_console().width != 77


def test_configure_console_sets_shared_console() -> None:
    configure_console(ConsoleSettings(width=77))
    assert get_console().width == 77
    assert get_console() is get_console()


def test_build_console_writes_to_stderr_when_asked(capsys: pytest.CaptureFixture[str]) -> None:
    build_console(ConsoleSettings(), stderr=True).print("diagnostic")
    build_console(ConsoleSettings()).print("result")

    captured = capsys.readouterr()
    assert captured.err.strip() == "diagnostic"
    assert captured.out.strip() == "result"
