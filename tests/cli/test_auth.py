import json
from dataclasses import replace

import pytest
from typer.testing import CliRunner

from tests.cli.conftest import LOGGED_IN, FakeRuntime
from uyerip.cli.app import app
from uyerip.services.auth import AuthStatus
from uyerip.services.errors import AuthRequiredError

runner = CliRunner()


def test_login_prints_url_and_code_on_stderr(fake: FakeRuntime) -> None:
    fake.status = LOGGED_IN

    result = runner.invoke(app, ["auth", "login"])

    assert result.exit_code == 0
    assert "https://link.tidal.com/ABCDE" in result.stderr
    assert "ABCDE" in result.stderr
    assert "Logged in as user 1001 (US)" in result.stdout
    assert "https://link.tidal.com" not in result.stdout
    assert [name for name, _ in fake.calls] == ["wait_for_login"]


def test_login_opens_the_browser_on_request(
    fake: FakeRuntime, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake.status = LOGGED_IN
    opened: list[str] = []

    def record(url: str) -> bool:
        opened.append(url)
        return True

    monkeypatch.setattr("webbrowser.open", record)

    result = runner.invoke(app, ["auth", "login", "--open"])

    assert result.exit_code == 0
    assert opened == ["https://link.tidal.com/ABCDE"]


def test_login_does_not_open_the_browser_by_default(
    fake: FakeRuntime, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake.status = LOGGED_IN
    monkeypatch.setattr("webbrowser.open", lambda url: pytest.fail("browser opened"))

    assert runner.invoke(app, ["auth", "login"]).exit_code == 0


def test_login_json_prints_the_status_only_on_stdout(fake: FakeRuntime) -> None:
    fake.status = LOGGED_IN

    result = runner.invoke(app, ["-f", "json", "auth", "login"])

    assert result.exit_code == 0
    assert json.loads(result.stdout)["logged_in"] is True
    assert "ABCDE" in result.stderr


def test_login_failure_exits_4(fake: FakeRuntime) -> None:
    fake.error = AuthRequiredError("The login code expired")

    result = runner.invoke(app, ["auth", "login"])

    assert result.exit_code == 4
    assert "expired" in result.stderr


def test_import_desktop_reports_the_status(fake: FakeRuntime) -> None:
    fake.status = LOGGED_IN

    result = runner.invoke(app, ["auth", "import-desktop"])

    assert result.exit_code == 0
    assert "Logged in as user 1001" in result.stdout
    assert ("import_desktop", None) in fake.calls


def test_import_desktop_failure_exits_4(fake: FakeRuntime) -> None:
    fake.error = AuthRequiredError("No Tidal Desktop storage")

    result = runner.invoke(app, ["auth", "import-desktop"])

    assert result.exit_code == 4


def test_status_logged_in_text(fake: FakeRuntime) -> None:
    fake.status = LOGGED_IN

    result = runner.invoke(app, ["auth", "status"])

    assert result.exit_code == 0
    assert "Logged in as user 1001 (US)." in result.stdout
    assert "Access token valid until 2026-12-18 12:00 UTC, refreshable." in result.stdout


def test_status_expired_token(fake: FakeRuntime) -> None:
    fake.status = replace(LOGGED_IN, expired=True)

    result = runner.invoke(app, ["auth", "status"])

    assert "expired until" in result.stdout


def test_status_valid_token_without_refresh(fake: FakeRuntime) -> None:
    fake.status = AuthStatus(
        logged_in=True,
        user_id="7",
        country_code="DE",
        expires_at=LOGGED_IN.expires_at,
        has_refresh_token=False,
        expired=False,
    )

    result = runner.invoke(app, ["auth", "status"])

    assert "valid until" in result.stdout
    assert "not refreshable" in result.stdout


def test_status_not_logged_in_exits_0(fake: FakeRuntime) -> None:
    result = runner.invoke(app, ["auth", "status"])

    assert result.exit_code == 0
    assert "Not logged in" in result.stdout


def test_status_json(fake: FakeRuntime) -> None:
    fake.status = LOGGED_IN

    result = runner.invoke(app, ["-f", "json", "auth", "status"])

    assert json.loads(result.stdout) == {
        "logged_in": True,
        "user_id": "1001",
        "country_code": "US",
        "expires_at": "2026-12-18T12:00:00+00:00",
        "has_refresh_token": True,
        "expired": False,
    }


def test_status_json_not_logged_in(fake: FakeRuntime) -> None:
    result = runner.invoke(app, ["-f", "json", "auth", "status"])

    data = json.loads(result.stdout)
    assert data["logged_in"] is False
    assert data["expires_at"] is None


@pytest.mark.parametrize(
    ("removed", "message"), [(True, "Logged out."), (False, "No session was stored.")]
)
def test_logout(fake: FakeRuntime, removed: bool, message: str) -> None:
    fake.logged_out = removed

    result = runner.invoke(app, ["auth", "logout"])

    assert result.exit_code == 0
    assert message in result.stdout


def test_logout_json(fake: FakeRuntime) -> None:
    result = runner.invoke(app, ["-f", "json", "auth", "logout"])

    assert json.loads(result.stdout) == {"logged_out": True}
