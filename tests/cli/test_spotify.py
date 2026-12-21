import json
from datetime import timedelta
from pathlib import Path

import pytest
from typer.testing import CliRunner

from tests.cli.conftest import NOW, SPOTIFY_URL, FakeRuntime
from uyerip.cli.app import app
from uyerip.services.auth import SpotifyAuthStatus
from uyerip.services.errors import SpotifyAuthRequiredError

runner = CliRunner()

LOGGED_IN = SpotifyAuthStatus(
    logged_in=True, authorized_at=NOW, login_expires_at=NOW + timedelta(days=180)
)


@pytest.mark.parametrize("open_browser", [False, True])
def test_login_prints_the_url_on_stderr(
    fake: FakeRuntime, monkeypatch: pytest.MonkeyPatch, *, open_browser: bool
) -> None:
    opened: list[str] = []
    monkeypatch.setattr("webbrowser.open", opened.append)
    fake.spotify = LOGGED_IN
    flags = ["--open"] if open_browser else []

    result = runner.invoke(app, ["-f", "json", "spotify", "login", *flags])

    assert result.exit_code == 0
    assert SPOTIFY_URL in result.stderr
    assert json.loads(result.stdout)["logged_in"] is True
    assert opened == ([SPOTIFY_URL] if open_browser else [])


def test_login_without_client_id_exits_with_the_auth_code(fake: FakeRuntime) -> None:
    fake.error = SpotifyAuthRequiredError("Spotify is not configured")

    result = runner.invoke(app, ["spotify", "login"])

    assert result.exit_code == SpotifyAuthRequiredError.exit_code
    assert "Spotify is not configured" in result.stderr


@pytest.mark.parametrize(
    ("status", "text"),
    [
        (SpotifyAuthStatus(logged_in=False), "Not logged in"),
        (LOGGED_IN, "expires around 2027-06-16"),
        (SpotifyAuthStatus(logged_in=True, expired=True), "has expired"),
    ],
)
def test_status_text(fake: FakeRuntime, status: SpotifyAuthStatus, text: str) -> None:
    fake.spotify = status

    result = runner.invoke(app, ["spotify", "status"])

    assert result.exit_code == 0
    assert text in result.stdout


@pytest.mark.parametrize(("removed", "text"), [(True, "Logged out."), (False, "No session")])
def test_logout(fake: FakeRuntime, *, removed: bool, text: str) -> None:
    fake.logged_out = removed

    assert text in runner.invoke(app, ["spotify", "logout"]).stdout
    result = runner.invoke(app, ["-f", "json", "spotify", "logout"])
    assert json.loads(result.stdout) == {"logged_out": removed}


def test_status_and_logout_work_without_a_client_id(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("UYERIP_SPOTIFY__SESSION_FILE", str(tmp_path / "spotify.json"))

    status = runner.invoke(app, ["-f", "json", "spotify", "status"])
    logout = runner.invoke(app, ["-f", "json", "spotify", "logout"])

    assert json.loads(status.stdout)["logged_in"] is False
    assert json.loads(logout.stdout) == {"logged_out": False}
