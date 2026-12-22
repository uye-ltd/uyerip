import os
from pathlib import Path
from unittest.mock import patch

import pytest

from uyerip.main import CONFIG_ERROR_EXIT_CODE, main


def test_main_calls_startup_sequence() -> None:
    with (
        patch("uyerip.main.setup_logging") as mock_logging,
        patch("uyerip.main.configure_console") as mock_console,
        patch("uyerip.main.app") as mock_app,
    ):
        main()
        mock_logging.assert_called_once()
        mock_console.assert_called_once()
        mock_app.assert_called_once()


def test_no_app_variables_leak_into_tests() -> None:
    leaked = [name for name in os.environ if name.startswith("UYERIP_")]
    assert leaked == ["UYERIP_CONFIG_FILE"]  # pinned to a missing file by the autouse fixture


def test_main_rejects_invalid_configuration(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("UYERIP_LOG__LEVEL", "LOUD")
    with patch("uyerip.main.app") as mock_app, pytest.raises(SystemExit) as exit_info:
        main()
    assert exit_info.value.code == CONFIG_ERROR_EXIT_CODE
    assert "log.level" in capsys.readouterr().err
    mock_app.assert_not_called()


def _assert_rejected(capsys: pytest.CaptureFixture[str]) -> str:
    with patch("uyerip.main.app") as mock_app, pytest.raises(SystemExit) as exit_info:
        main()
    assert exit_info.value.code == CONFIG_ERROR_EXIT_CODE
    mock_app.assert_not_called()
    message = capsys.readouterr().err
    assert message.startswith("Invalid configuration: ")
    assert message.count("\n") == 1
    return message


def test_main_rejects_broken_toml(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    path = tmp_path / "broken.toml"
    path.write_text("[log\n")
    monkeypatch.setenv("UYERIP_CONFIG_FILE", str(path))

    _assert_rejected(capsys)


def test_main_rejects_invalid_json_variable(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("UYERIP_LAYOUT__RULES", "{bad")

    assert "layout" in _assert_rejected(capsys)


def test_main_rejects_unusable_log_directory(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    occupied = tmp_path / "occupied"
    occupied.write_text("not a directory")
    monkeypatch.setenv("UYERIP_LOG__DIR", str(occupied))

    assert str(occupied) in _assert_rejected(capsys)
