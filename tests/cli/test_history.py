import json
from pathlib import Path

import pytest
from rich.text import Text
from typer.testing import CliRunner

from tests.cli.conftest import NOW, FakeRuntime, make_report, outcome
from uyerip.cli.app import app
from uyerip.services.history import HistoryEntry
from uyerip.services.models import AlbumType, MediaIdentity, MediaRole, OutcomeStatus, Quality

runner = CliRunner()
RECORD = HistoryEntry(
    Path("/music/song.flac"),
    MediaIdentity(
        "5",
        "6",
        AlbumType.ALBUM,
        None,
        "album:6",
        NOW,
        Quality.LOSSLESS,
        MediaRole.ORIGINAL,
        numbered=True,
    ),
)


def test_history_list_table(fake: FakeRuntime, tmp_path: Path) -> None:
    fake.history_records = [RECORD]

    result = runner.invoke(app, ["history", "list", "--limit", "3", "-o", str(tmp_path)])

    assert result.exit_code == 0
    assert "LOSSLESS" in result.stdout
    assert fake.calls == [("history", (3, tmp_path))]


def test_history_list_json(fake: FakeRuntime) -> None:
    fake.history_records = [RECORD]

    result = runner.invoke(app, ["-f", "json", "history", "list"])

    assert result.exit_code == 0
    [entry] = json.loads(result.stdout)
    assert entry["track_id"] == "5"
    assert entry["source"] == "album:6"
    assert entry["role"] == "original"
    assert entry["path"] == "/music/song.flac"
    assert fake.calls == [("history", (None, None))]


def test_history_list_invalid_limit_exits_2(fake: FakeRuntime) -> None:
    result = runner.invoke(app, ["history", "list", "--limit", "x"])

    assert result.exit_code == 2
    assert fake.calls == []


@pytest.mark.parametrize("args", [["history", "forget", "5"], ["failed", "list"]])
def test_db_commands_removed(fake: FakeRuntime, args: list[str]) -> None:
    assert runner.invoke(app, args).exit_code == 2
    assert fake.calls == []


def test_retry_routes_only_supported_overrides(fake: FakeRuntime, tmp_path: Path) -> None:
    result = runner.invoke(app, ["retry", "previous", "-o", str(tmp_path), "--force", "--dry-run"])

    assert result.exit_code == 0
    assert fake.calls[0] == ("retry", ("previous", tmp_path, True, True))
    assert fake.calls[1][0] == "execute"
    assert "Request ID: rid" in result.stdout


def test_retry_exits_3_when_something_still_fails(fake: FakeRuntime) -> None:
    fake.report = make_report(outcome(OutcomeStatus.FAILED, reason="unavailable"))

    result = runner.invoke(app, ["-f", "json", "retry", "previous"])

    assert result.exit_code == 3
    assert json.loads(result.stdout)["failed"] == 1


def test_history_list_empty_prints_message_and_json_stays_empty(fake: FakeRuntime) -> None:
    text = runner.invoke(app, ["history", "list"])
    data = runner.invoke(app, ["-f", "json", "history", "list"])

    assert "The history is empty." in Text.from_ansi(text.stdout).plain
    assert json.loads(data.stdout) == []
