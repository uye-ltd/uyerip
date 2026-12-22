import asyncio
import fcntl
import json
import multiprocessing
import os
import stat
from datetime import UTC, datetime
from pathlib import Path

import pytest

from uyerip.adapters.session_store import SPOTIFY_SESSIONS, TIDAL_SESSIONS, JsonSessionStore
from uyerip.services.errors import AuthRequiredError, SpotifyAuthRequiredError, StorageError
from uyerip.services.models import SpotifySession, TidalSession

SESSION = TidalSession(
    access_token="fake-access",
    refresh_token="fake-refresh",
    expires_at=datetime(2026, 12, 25, tzinfo=UTC),
    user_id="1001",
    country_code="US",
    client_id="client",
)


def test_round_trip_with_private_permissions(tmp_path: Path) -> None:
    store = JsonSessionStore(tmp_path / "nested" / "session.json", TIDAL_SESSIONS)

    store.save(SESSION)

    assert store.load() == SESSION
    assert stat.S_IMODE(store.path.stat().st_mode) == 0o600
    assert list(store.path.parent.iterdir()) == [store.path]


def test_save_replaces_atomically(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    store = JsonSessionStore(tmp_path / "session.json", TIDAL_SESSIONS)
    store.save(SESSION)

    def fail(src: str, dst: str) -> None:
        raise OSError("disk full")

    monkeypatch.setattr(os, "replace", fail)
    with pytest.raises(StorageError, match="disk full"):
        store.save(TidalSession("other", None, SESSION.expires_at, "2", "DE"))

    assert store.load() == SESSION
    assert list(tmp_path.iterdir()) == [store.path]


def test_missing_and_clear(tmp_path: Path) -> None:
    store = JsonSessionStore(tmp_path / "session.json", TIDAL_SESSIONS)

    assert store.load() is None
    assert store.clear() is False
    store.save(SESSION)
    assert store.clear() is True
    assert store.load() is None


def test_optional_fields(tmp_path: Path) -> None:
    store = JsonSessionStore(tmp_path / "session.json", TIDAL_SESSIONS)
    session = TidalSession("fake-access", None, SESSION.expires_at, "1001", "US")

    store.save(session)

    assert store.load() == session


@pytest.mark.parametrize(
    "content",
    [
        "{not json",
        "[]",
        json.dumps({"schema_version": 99}),
        json.dumps({"schema_version": 1, "access_token": 5}),
        json.dumps(
            {
                "schema_version": 1,
                "access_token": "a",
                "expires_at": "2026-12-25T00:00:00",
                "user_id": "1",
                "country_code": "US",
            }
        ),
    ],
)
def test_corrupt_file(tmp_path: Path, content: str) -> None:
    path = tmp_path / "session.json"
    path.write_text(content)

    with pytest.raises(AuthRequiredError, match="is corrupt; run 'uyerip auth login'"):
        JsonSessionStore(path, TIDAL_SESSIONS).load()


async def test_lock_is_exclusive_across_processes(tmp_path: Path) -> None:
    store = JsonSessionStore(tmp_path / "dir" / "session", TIDAL_SESSIONS)
    path = store.path.with_suffix(".lock")
    context = multiprocessing.get_context("spawn")

    async with store.lock():
        assert path.exists()
        child = context.Process(target=_try_lock, args=(path,))
        child.start()
        child.join(10)
        assert child.exitcode == 1

    child = context.Process(target=_try_lock, args=(path,))
    child.start()
    child.join(10)
    assert child.exitcode == 0


def _try_lock(path: Path) -> None:
    fd = os.open(path, os.O_RDWR)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        raise SystemExit(1) from None
    raise SystemExit(0)


async def test_cancelled_session_lock_wait_does_not_keep_lock(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = JsonSessionStore(tmp_path / "session.json", TIDAL_SESSIONS)
    waiting = asyncio.Event()
    real_flock = fcntl.flock

    def observe_contention(fd: int, operation: int) -> None:
        try:
            real_flock(fd, operation)
        except BlockingIOError:
            waiting.set()
            raise

    async def acquire() -> None:
        async with store.lock():
            pass

    monkeypatch.setattr(fcntl, "flock", observe_contention)
    async with store.lock():
        task = asyncio.create_task(acquire())
        await asyncio.wait_for(waiting.wait(), timeout=1)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    await asyncio.wait_for(acquire(), timeout=1)


async def test_session_lock_does_not_follow_symlink(tmp_path: Path) -> None:
    store = JsonSessionStore(tmp_path / "session", TIDAL_SESSIONS)
    original = tmp_path / "original"
    original.touch()
    store.path.with_suffix(".lock").symlink_to(original)

    with pytest.raises(StorageError, match="symbolic links"):
        async with store.lock():
            pytest.fail("symlink lock acquired")


def test_tidal_file_format_is_unchanged(tmp_path: Path) -> None:
    store = JsonSessionStore(tmp_path / "session.json", TIDAL_SESSIONS)

    store.save(SESSION)

    assert store.path.read_text() == json.dumps(
        {
            "schema_version": 1,
            "access_token": "fake-access",
            "refresh_token": "fake-refresh",
            "expires_at": "2026-12-25T00:00:00+00:00",
            "user_id": "1001",
            "country_code": "US",
            "client_id": "client",
        },
        indent=2,
    )


def test_spotify_round_trip(tmp_path: Path) -> None:
    store = JsonSessionStore(tmp_path / "spotify.json", SPOTIFY_SESSIONS)
    session = SpotifySession(
        access_token="fake-access",
        refresh_token="fake-refresh",
        expires_at=datetime(2026, 12, 25, 1, tzinfo=UTC),
        authorized_at=datetime(2026, 12, 25, tzinfo=UTC),
        client_id="client",
    )

    store.save(session)

    assert store.load() == session
    assert stat.S_IMODE(store.path.stat().st_mode) == 0o600
    assert "fake" not in repr(session)


def test_corrupt_spotify_file(tmp_path: Path) -> None:
    path = tmp_path / "spotify.json"
    path.write_text('{"schema_version": 1}')

    with pytest.raises(SpotifyAuthRequiredError, match="is corrupt; run 'uyerip spotify login'"):
        JsonSessionStore(path, SPOTIFY_SESSIONS).load()


def test_undecodable_file_is_corrupt(tmp_path: Path) -> None:
    path = tmp_path / "session.json"
    path.write_bytes(b"\xff\xfe\x00")

    with pytest.raises(AuthRequiredError, match="is corrupt; run 'uyerip auth login'"):
        JsonSessionStore(path, TIDAL_SESSIONS).load()


def test_unreadable_file_reports_the_session_error(tmp_path: Path) -> None:
    path = tmp_path / "session.json"
    path.mkdir()

    with pytest.raises(AuthRequiredError, match="Cannot read session file"):
        JsonSessionStore(path, TIDAL_SESSIONS).load()


def test_failed_save_is_a_storage_error(tmp_path: Path) -> None:
    occupied = tmp_path / "occupied"
    occupied.write_text("not a directory")

    with pytest.raises(StorageError, match="Cannot write session file"):
        JsonSessionStore(occupied / "session.json", TIDAL_SESSIONS).save(SESSION)


def test_failed_clear_is_a_storage_error(tmp_path: Path) -> None:
    path = tmp_path / "session.json"
    path.mkdir()

    with pytest.raises(StorageError, match="Cannot remove session file"):
        JsonSessionStore(path, TIDAL_SESSIONS).clear()


async def test_failed_lock_is_a_storage_error(tmp_path: Path) -> None:
    occupied = tmp_path / "occupied"
    occupied.write_text("not a directory")

    with pytest.raises(StorageError, match="Cannot lock session file"):
        async with JsonSessionStore(occupied / "session.json", TIDAL_SESSIONS).lock():
            pytest.fail("lock acquired")


async def test_lock_keeps_errors_of_its_body(tmp_path: Path) -> None:
    store = JsonSessionStore(tmp_path / "session.json", TIDAL_SESSIONS)

    with pytest.raises(PermissionError, match="from the body"):
        async with store.lock():
            raise PermissionError("from the body")
