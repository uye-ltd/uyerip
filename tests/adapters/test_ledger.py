import sqlite3
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from uyerip.adapters.ledger import MIGRATIONS, NullLedger, SqliteLedger
from uyerip.services.errors import StorageError
from uyerip.services.models import DownloadRecord, ItemKind, ItemRef, Quality

NOW = datetime(2026, 1, 1, tzinfo=UTC)


def record(
    track_id: str, path: Path, *, minutes: int = 0, extra: tuple[Path, ...] = ()
) -> DownloadRecord:
    return DownloadRecord(
        track_id=track_id,
        path=path,
        quality=Quality.LOSSLESS,
        downloaded_at=NOW + timedelta(minutes=minutes),
        bit_depth=16,
        sample_rate=44100,
        isrc="ISRC1",
        album_id="9",
        extra_paths=extra,
    )


@pytest.fixture
def ledger(tmp_path: Path) -> Iterator[SqliteLedger]:
    with SqliteLedger(tmp_path / "db" / "history.db") as ledger:
        yield ledger


def test_opens_with_wal_and_schema_version(ledger: SqliteLedger, tmp_path: Path) -> None:
    connection = sqlite3.connect(tmp_path / "db" / "history.db")

    assert connection.execute("PRAGMA journal_mode").fetchone() == ("wal",)
    assert connection.execute("SELECT MAX(version) FROM schema_version").fetchone() == (
        len(MIGRATIONS),
    )
    connection.close()


def test_reopening_does_not_repeat_migrations(tmp_path: Path) -> None:
    path = tmp_path / "h.db"
    SqliteLedger(path).close()
    SqliteLedger(path).close()

    connection = sqlite3.connect(path)
    assert connection.execute("SELECT COUNT(*) FROM schema_version").fetchone() == (1,)
    connection.close()


def test_newer_schema_is_rejected(tmp_path: Path) -> None:
    path = tmp_path / "h.db"
    connection = sqlite3.connect(path)
    connection.execute("CREATE TABLE schema_version (version INTEGER NOT NULL)")
    connection.execute("INSERT INTO schema_version VALUES (99)")
    connection.commit()
    connection.close()

    with pytest.raises(StorageError, match="newer"):
        SqliteLedger(path)


def test_failed_migration_rolls_back(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("uyerip.adapters.ledger.MIGRATIONS", ("CREATE TABLE t (a); NOT SQL",))

    with pytest.raises(StorageError, match="Cannot open"):
        SqliteLedger(tmp_path / "h.db")

    connection = sqlite3.connect(tmp_path / "h.db")
    tables = connection.execute("SELECT name FROM sqlite_master WHERE name = 't'").fetchall()
    assert tables == []
    connection.close()


def test_unopenable_database(tmp_path: Path) -> None:
    blocker = tmp_path / "file"
    blocker.write_text("x")

    with pytest.raises(StorageError, match="Cannot open"):
        SqliteLedger(blocker / "h.db")


def test_is_downloaded_requires_existing_main_file(ledger: SqliteLedger, tmp_path: Path) -> None:
    main, lrc = tmp_path / "a.flac", tmp_path / "a.lrc"
    main.write_bytes(b"x")
    ledger.record_download(record("1", main, extra=(lrc,)))

    assert ledger.is_downloaded("1") == (main, lrc)
    assert ledger.is_downloaded("2") is None

    main.unlink()

    assert ledger.is_downloaded("1") is None


def test_record_download_replaces_and_clears_track_failure(
    ledger: SqliteLedger, tmp_path: Path
) -> None:
    ref = ItemRef(ItemKind.TRACK, "1")
    other = ItemRef(ItemKind.ALBUM, "1")
    ledger.record_failure(ref, "boom", NOW)
    ledger.record_failure(other, "boom", NOW)

    ledger.record_download(record("1", tmp_path / "a.flac"))
    ledger.record_download(record("1", tmp_path / "b.flac"))

    assert [item.path for item in ledger.list_history()] == [tmp_path / "b.flac"]
    assert [item.ref for item in ledger.list_failures()] == [other]


def test_history_order_limit_and_round_trip(ledger: SqliteLedger, tmp_path: Path) -> None:
    older = record("1", tmp_path / "a.flac", extra=(tmp_path / "a.lrc",))
    newer = record("2", tmp_path / "b.flac", minutes=5)
    ledger.record_download(older)
    ledger.record_download(newer)

    assert ledger.list_history() == [newer, older]
    assert ledger.list_history(limit=1) == [newer]


def test_failures_count_attempts_and_clear(ledger: SqliteLedger) -> None:
    first, second = ItemRef(ItemKind.TRACK, "1"), ItemRef(ItemKind.ALBUM, "2")
    ledger.record_failure(first, "one", NOW)
    ledger.record_failure(first, "two", NOW + timedelta(minutes=1))
    ledger.record_failure(second, "other", NOW + timedelta(minutes=2))

    failures = ledger.list_failures()

    assert [(item.ref, item.reason, item.attempts) for item in failures] == [
        (second, "other", 1),
        (first, "two", 2),
    ]
    assert ledger.clear_failures([first]) == 1
    assert ledger.clear_failures() == 1
    assert ledger.list_failures() == []


def test_unparsable_failure_rows_are_skipped(ledger: SqliteLedger, tmp_path: Path) -> None:
    connection = sqlite3.connect(tmp_path / "db" / "history.db")
    connection.execute("INSERT INTO failures VALUES ('junk', 'r', 1, ?)", (NOW.isoformat(),))
    connection.commit()
    connection.close()

    assert ledger.list_failures() == []


def test_forget_chunks_large_lists(ledger: SqliteLedger, tmp_path: Path) -> None:
    for number in range(3):
        ledger.record_download(record(str(number), tmp_path / f"{number}.flac"))
    ids = [str(number) for number in range(1200)]

    assert ledger.forget(ids) == 3
    assert ledger.forget([]) == 0
    assert ledger.list_history() == []


def test_null_ledger_records_nothing(tmp_path: Path) -> None:
    ledger = NullLedger()
    ref = ItemRef(ItemKind.TRACK, "1")

    ledger.record_download(record("1", tmp_path / "a.flac"))
    ledger.record_failure(ref, "x", NOW)

    assert ledger.is_downloaded("1") is None
    assert ledger.list_history(5) == []
    assert ledger.list_failures() == []
    assert ledger.forget(["1"]) == 0
    assert ledger.clear_failures([ref]) == 0


def test_failed_transaction_rolls_back(ledger: SqliteLedger, tmp_path: Path) -> None:
    ledger.record_download(record("1", tmp_path / "a.flac"))

    def failing_delete() -> None:
        with ledger._transaction() as connection:  # Exercises rollback.
            connection.execute("DELETE FROM downloads")
            raise RuntimeError

    with pytest.raises(RuntimeError):
        failing_delete()

    assert len(ledger.list_history()) == 1
