import json
from pathlib import Path

import pytest
from typer.testing import CliRunner

from uyerip.cli.app import app

runner = CliRunner()


@pytest.fixture(autouse=True)
def secret_settings(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("UYERIP_TIDAL__CLIENT_SECRET", "hunter2")
    monkeypatch.setenv("UYERIP_TIDAL__SESSION_FILE", str(tmp_path / "session.json"))
    monkeypatch.setenv("UYERIP_SPOTIFY__SESSION_FILE", str(tmp_path / "spotify.json"))
    monkeypatch.setenv("UYERIP_LOG__DIR", str(tmp_path / "logs"))


def test_config_show_text_masks_secrets() -> None:
    result = runner.invoke(app, ["config", "show"])

    assert result.exit_code == 0
    assert "tidal.quality = LOSSLESS" in result.stdout
    assert "tidal.client_secret = **********" in result.stdout
    assert "tidal.client_id = None" in result.stdout
    assert "hunter2" not in result.output


def test_config_show_json_masks_secrets() -> None:
    result = runner.invoke(app, ["-f", "json", "config", "show"])

    data = json.loads(result.stdout)
    assert data["tidal"]["client_secret"] == "**********"
    assert data["downloads"]["max_concurrent"] == 6
    assert "hunter2" not in result.output


def test_config_path_text(tmp_path: Path) -> None:
    result = runner.invoke(app, ["config", "path"])

    assert result.exit_code == 0
    assert f"session_file: {tmp_path / 'session.json'}" in result.stdout
    assert f"spotify_session_file: {tmp_path / 'spotify.json'}" in result.stdout
    assert f"download_logs: {tmp_path / 'logs' / 'downloads'}" in result.stdout
    assert f"log_file: {tmp_path / 'logs' / 'uyerip.log'}" in result.stdout
    assert f"env_file: {tmp_path / '.env'}" in result.stdout
    assert f"config_file: {tmp_path / 'missing-config.toml'}" in result.stdout


def test_config_path_json(tmp_path: Path) -> None:
    result = runner.invoke(app, ["-f", "json", "config", "path"])

    data = json.loads(result.stdout)
    assert set(data) == {
        "config_file",
        "env_file",
        "session_file",
        "spotify_session_file",
        "download_logs",
        "log_dir",
        "log_file",
    }
    assert data["log_dir"] == str(tmp_path / "logs")
