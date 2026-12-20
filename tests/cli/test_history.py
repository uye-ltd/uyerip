import json
from datetime import UTC, datetime
from pathlib import Path

from rich.text import Text
from typer.testing import CliRunner

from tests.cli.conftest import FakeRuntime, make_report, outcome
from uyerip.cli.app import app
from uyerip.services.errors import InvalidInputError
from uyerip.services.models import (
    DownloadRecord,
    FailureRecord,
    ItemKind,
    ItemRef,
    OutcomeStatus,
    Quality,
)

runner = CliRunner()

WHEN = datetime(2026, 12, 18, 12, 30, tzinfo=UTC)
RECORD = DownloadRecord(
    track_id="5",
    path=Path("/music/a [b].flac"),
    quality=Quality.LOSSLESS,
    downloaded_at=WHEN,
    bit_depth=16,
    sample_rate=44100,
    isrc="XX0000000001",
    album_id="9",
    extra_paths=(Path("/music/a.mp3"),),
)
FAILURE = FailureRecord(ItemRef(ItemKind.ALBUM, "9"), "no [stream]", 2, WHEN)


def test_history_list_table(fake: FakeRuntime) -> None:
    fake.history_records = [RECORD]

    result = runner.invoke(app, ["history", "list", "--limit", "3"])

    assert result.exit_code == 0
    text = Text.from_ansi(result.stdout).plain
    assert "/music/a [b].flac" in text
    assert "2026-12-18 12:30" in text
    assert fake.calls == [("history", 3)]


def test_history_list_json(fake: FakeRuntime) -> None:
    fake.history_records = [RECORD]

    result = runner.invoke(app, ["-f", "json", "history", "list"])

    assert json.loads(result.stdout) == [
        {
            "track_id": "5",
            "path": "/music/a [b].flac",
            "quality": "LOSSLESS",
            "bit_depth": 16,
            "sample_rate": 44100,
            "isrc": "XX0000000001",
            "album_id": "9",
            "extra_paths": ["/music/a.mp3"],
            "downloaded_at": "2026-12-18T12:30:00+00:00",
        }
    ]
    assert fake.calls == [("history", None)]


def test_history_list_invalid_limit_exits_2(fake: FakeRuntime) -> None:
    result = runner.invoke(app, ["history", "list", "--limit", "x"])

    assert result.exit_code == 2


def test_history_forget(fake: FakeRuntime) -> None:
    fake.count = 2

    result = runner.invoke(app, ["history", "forget", "5", "6"])

    assert result.exit_code == 0
    assert "Removed 2 tracks" in result.stdout
    assert fake.calls == [("forget", ["5", "6"])]


def test_history_forget_json(fake: FakeRuntime) -> None:
    fake.count = 1

    result = runner.invoke(app, ["-f", "json", "history", "forget", "5"])

    assert json.loads(result.stdout) == {"forgotten": 1}


def test_history_forget_requires_ids(fake: FakeRuntime) -> None:
    assert runner.invoke(app, ["history", "forget"]).exit_code == 2


def test_failed_list_table_and_json(fake: FakeRuntime) -> None:
    fake.failure_records = [FAILURE]

    text = runner.invoke(app, ["failed", "list"])
    data = runner.invoke(app, ["-f", "json", "failed", "list"])

    assert text.exit_code == 0
    plain = Text.from_ansi(text.stdout).plain
    assert "album:9" in plain
    assert "no [stream]" in plain
    assert json.loads(data.stdout) == [
        {
            "ref": "album:9",
            "reason": "no [stream]",
            "attempts": 2,
            "last_failed_at": "2026-12-18T12:30:00+00:00",
        }
    ]


def test_failed_retry_uses_the_options_subset(fake: FakeRuntime, tmp_path: Path) -> None:
    result = runner.invoke(
        app,
        ["failed", "retry", "-q", "low", "-o", str(tmp_path), "--convert", "mp3:128", "--dry-run"],
    )

    assert result.exit_code == 0
    options = fake.last_options()
    assert options.quality is Quality.LOW
    assert options.output_dir == tmp_path
    assert options.dry_run is True
    assert options.conversion is not None
    assert options.conversion.lossy_bitrate == 128
    assert "1 downloaded" in Text.from_ansi(result.stdout).plain


def test_failed_retry_audio_outputs(fake: FakeRuntime) -> None:
    result = runner.invoke(app, ["failed", "retry", "--mp3", "v:2", "--flac"])

    assert result.exit_code == 0, result.output
    options = fake.last_options()
    assert options.require_flac
    assert options.conversion is not None
    assert options.conversion.mp3_vbr_quality == 2


def test_failed_retry_mp3_preset(fake: FakeRuntime) -> None:
    result = runner.invoke(app, ["failed", "retry", "-m", "--keep-original"])

    assert result.exit_code == 0
    assert fake.last_options().conversion is not None


def test_failed_retry_conflicting_options_exit_2(fake: FakeRuntime) -> None:
    result = runner.invoke(app, ["failed", "retry", "-m", "--convert", "opus"])

    assert result.exit_code == 2


def test_failed_retry_exits_3_when_something_still_fails(fake: FakeRuntime) -> None:
    fake.report = make_report(outcome(OutcomeStatus.FAILED, "2", "Broken", "gone"))

    result = runner.invoke(app, ["-f", "json", "failed", "retry"])

    assert result.exit_code == 3
    assert json.loads(result.stdout)["failed"] == 1


def test_failed_clear_all(fake: FakeRuntime) -> None:
    fake.count = 4

    result = runner.invoke(app, ["failed", "clear"])

    assert result.exit_code == 0
    assert "Cleared 4 failures." in result.stdout
    assert fake.calls == [("clear_failures", None)]


def test_failed_clear_given_references(fake: FakeRuntime) -> None:
    fake.count = 2

    result = runner.invoke(
        app, ["-f", "json", "failed", "clear", "album:9", "tidal.com/track/5", "7"]
    )

    assert json.loads(result.stdout) == {"cleared": 2}
    assert fake.calls == [
        (
            "clear_failures",
            [
                ItemRef(ItemKind.ALBUM, "9"),
                ItemRef(ItemKind.TRACK, "5"),
                ItemRef(ItemKind.TRACK, "7"),
            ],
        )
    ]


def test_failed_clear_invalid_reference_exits_2(fake: FakeRuntime) -> None:
    fake.error = InvalidInputError("unused")

    result = runner.invoke(app, ["failed", "clear", "nonsense"])

    assert result.exit_code == 2
    assert fake.calls == []


def test_history_list_empty_prints_message_and_json_stays_empty(fake: FakeRuntime) -> None:
    text = runner.invoke(app, ["history", "list"])
    data = runner.invoke(app, ["-f", "json", "history", "list"])

    assert "The history is empty." in Text.from_ansi(text.stdout).plain
    assert json.loads(data.stdout) == []


def test_failed_list_empty_prints_message_and_json_stays_empty(fake: FakeRuntime) -> None:
    text = runner.invoke(app, ["failed", "list"])
    data = runner.invoke(app, ["-f", "json", "failed", "list"])

    assert "No failed downloads." in Text.from_ansi(text.stdout).plain
    assert json.loads(data.stdout) == []
