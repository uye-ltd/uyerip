import contextlib
import json
import sqlite3
import threading
from collections.abc import Collection, Iterator, Sequence
from datetime import datetime
from pathlib import Path
from types import TracebackType
from typing import Final, Self

from uyerip.services.errors import InvalidInputError, StorageError
from uyerip.services.models import DownloadRecord, FailureRecord, ItemKind, ItemRef, Quality

BUSY_TIMEOUT_MS: Final = 5000
_CHUNK: Final = 500

# Each entry upgrades the schema by one version.
MIGRATIONS: Final = (
    """
    CREATE TABLE downloads (
        track_id TEXT PRIMARY KEY,
        path TEXT NOT NULL,
        extra_paths TEXT NOT NULL DEFAULT '[]',
        quality TEXT NOT NULL,
        bit_depth INTEGER,
        sample_rate INTEGER,
        isrc TEXT,
        album_id TEXT,
        downloaded_at TEXT NOT NULL
    );
    CREATE TABLE failures (
        ref TEXT PRIMARY KEY,
        reason TEXT NOT NULL,
        attempts INTEGER NOT NULL,
        last_at TEXT NOT NULL
    );
    """,
)


def migrate(connection: sqlite3.Connection) -> None:
    """Bring the schema to the latest version; raise `StorageError` for a newer database."""
    connection.execute("CREATE TABLE IF NOT EXISTS schema_version (version INTEGER NOT NULL)")
    row = connection.execute("SELECT MAX(version) FROM schema_version").fetchone()
    current = row[0] or 0
    if current > len(MIGRATIONS):
        raise StorageError(
            f"History database has schema version {current}, newer than {len(MIGRATIONS)}"
        )
    for version, script in enumerate(MIGRATIONS[current:], start=current + 1):
        connection.execute("BEGIN IMMEDIATE")
        try:
            for statement in script.split(";"):
                if statement.strip():
                    connection.execute(statement)
            connection.execute("INSERT INTO schema_version (version) VALUES (?)", (version,))
        except BaseException:
            connection.execute("ROLLBACK")
            raise
        connection.execute("COMMIT")


class SqliteLedger:
    """Download history and failures in a SQLite file; safe to call from several threads."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self._lock = threading.RLock()
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            self._connection = sqlite3.connect(path, isolation_level=None, check_same_thread=False)
        except (OSError, sqlite3.Error) as error:
            raise StorageError(f"Cannot open history database {path}: {error}") from error

        try:
            self._connection.execute(f"PRAGMA busy_timeout = {BUSY_TIMEOUT_MS}")
            self._connection.execute("PRAGMA journal_mode = WAL")
            migrate(self._connection)
        except (StorageError, sqlite3.Error) as error:
            self._connection.close()
            if isinstance(error, StorageError):
                raise
            raise StorageError(f"Cannot open history database {path}: {error}") from error

    def close(self) -> None:
        """Close the database."""
        with self._lock:
            self._connection.close()

    def __enter__(self) -> Self:
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        self.close()

    @contextlib.contextmanager
    def _transaction(self) -> Iterator[sqlite3.Connection]:
        with self._lock:
            self._connection.execute("BEGIN IMMEDIATE")
            try:
                yield self._connection
            except BaseException:
                self._connection.execute("ROLLBACK")
                raise
            self._connection.execute("COMMIT")

    def is_downloaded(self, track_id: str) -> tuple[Path, ...] | None:
        """Return the recorded paths when the track was downloaded and its file still exists."""
        with self._lock:
            row = self._connection.execute(
                "SELECT path, extra_paths FROM downloads WHERE track_id = ?", (track_id,)
            ).fetchone()
        if row is None:
            return None
        main = Path(row[0])
        if not main.exists():
            return None
        return (main, *(Path(extra) for extra in _loads(row[1])))

    def record_download(self, record: DownloadRecord) -> None:
        """Store a download and clear failures of the same track reference."""
        with self._transaction() as connection:
            connection.execute(
                "INSERT OR REPLACE INTO downloads VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    record.track_id,
                    str(record.path),
                    _dumps([str(path) for path in record.extra_paths]),
                    record.quality.value,
                    record.bit_depth,
                    record.sample_rate,
                    record.isrc,
                    record.album_id,
                    record.downloaded_at.isoformat(),
                ),
            )
            connection.execute(
                "DELETE FROM failures WHERE ref = ?",
                (str(ItemRef(ItemKind.TRACK, record.track_id)),),
            )

    def record_failure(self, ref: ItemRef, reason: str, at: datetime) -> None:
        """Store a failure, counting attempts per reference."""
        with self._transaction() as connection:
            connection.execute(
                """
                INSERT INTO failures (ref, reason, attempts, last_at) VALUES (?, ?, 1, ?)
                ON CONFLICT (ref) DO UPDATE SET
                    reason = excluded.reason,
                    attempts = attempts + 1,
                    last_at = excluded.last_at
                """,
                (str(ref), reason, at.isoformat()),
            )

    def list_history(self, limit: int | None = None) -> Sequence[DownloadRecord]:
        """Return downloads, newest first."""
        with self._lock:
            rows = self._connection.execute(
                """
                SELECT track_id, path, extra_paths, quality, bit_depth, sample_rate, isrc,
                       album_id, downloaded_at
                FROM downloads ORDER BY downloaded_at DESC, track_id LIMIT ?
                """,
                (-1 if limit is None else limit,),
            ).fetchall()
        return [
            DownloadRecord(
                track_id=row[0],
                path=Path(row[1]),
                extra_paths=tuple(Path(extra) for extra in _loads(row[2])),
                quality=Quality(row[3]),
                bit_depth=row[4],
                sample_rate=row[5],
                isrc=row[6],
                album_id=row[7],
                downloaded_at=datetime.fromisoformat(row[8]),
            )
            for row in rows
        ]

    def forget(self, track_ids: Collection[str]) -> int:
        """Remove downloads from the history and return how many were removed."""
        return self._delete("downloads", "track_id", list(track_ids))

    def list_failures(self) -> Sequence[FailureRecord]:
        """Return failures, newest first."""
        with self._lock:
            rows = self._connection.execute(
                "SELECT ref, reason, attempts, last_at FROM failures ORDER BY last_at DESC, ref"
            ).fetchall()
        records: list[FailureRecord] = []
        for ref, reason, attempts, last_at in rows:
            try:
                parsed = ItemRef.parse(ref)
            except InvalidInputError:
                continue  # A hand-edited row that no longer parses is not reported.
            records.append(FailureRecord(parsed, reason, attempts, datetime.fromisoformat(last_at)))
        return records

    def clear_failures(self, refs: Collection[ItemRef] | None = None) -> int:
        """Remove the given failures, or all when `refs` is None, and return the count."""
        if refs is None:
            with self._transaction() as connection:
                return connection.execute("DELETE FROM failures").rowcount
        return self._delete("failures", "ref", [str(ref) for ref in refs])

    def _delete(self, table: str, column: str, values: list[str]) -> int:
        removed = 0
        with self._transaction() as connection:
            for start in range(0, len(values), _CHUNK):
                chunk = values[start : start + _CHUNK]
                marks = ", ".join("?" * len(chunk))
                cursor = connection.execute(
                    f"DELETE FROM {table} WHERE {column} IN ({marks})",  # noqa: S608  # Names are constants.
                    chunk,
                )
                removed += cursor.rowcount
        return removed


class NullLedger:
    """Ledger that records nothing, for runs without a history database."""

    def is_downloaded(self, track_id: str) -> tuple[Path, ...] | None:
        """Report no download."""
        del track_id
        return None

    def record_download(self, record: DownloadRecord) -> None:
        """Ignore the download."""

    def record_failure(self, ref: ItemRef, reason: str, at: datetime) -> None:
        """Ignore the failure."""

    def list_history(self, limit: int | None = None) -> Sequence[DownloadRecord]:
        """Return no downloads."""
        del limit
        return []

    def forget(self, track_ids: Collection[str]) -> int:
        """Remove nothing."""
        del track_ids
        return 0

    def list_failures(self) -> Sequence[FailureRecord]:
        """Return no failures."""
        return []

    def clear_failures(self, refs: Collection[ItemRef] | None = None) -> int:
        """Remove nothing."""
        del refs
        return 0


def _dumps(paths: list[str]) -> str:
    return json.dumps(paths)


def _loads(text: str) -> list[str]:
    loaded: list[str] = json.loads(text)
    return loaded
