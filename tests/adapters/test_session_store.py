import fcntl
import json
import multiprocessing
import os
import stat
import threading
from datetime import UTC, datetime
from pathlib import Path

import pytest

from uyerip.adapters.session_store import FileLock, JsonSessionStore
from uyerip.services.errors import AuthRequiredError
from uyerip.services.models import TidalSession

SESSION = TidalSession(
    access_token="fake-access",
    refresh_token="fake-refresh",
    expires_at=datetime(2026, 12, 25, tzinfo=UTC),
    user_id="1001",
    country_code="US",
    client_id="client",
)


def test_round_trip_with_private_permissions(tmp_path: Path) -> None:
    store = JsonSessionStore(tmp_path / "nested" / "session.json")

    store.save(SESSION)

    assert store.load() == SESSION
    assert stat.S_IMODE(store.path.stat().st_mode) == 0o600
    assert list(store.path.parent.iterdir()) == [store.path]


def test_save_replaces_atomically(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    store = JsonSessionStore(tmp_path / "session.json")
    store.save(SESSION)

    def fail(src: str, dst: str) -> None:
        raise OSError("disk full")

    monkeypatch.setattr(os, "replace", fail)
    with pytest.raises(OSError, match="disk full"):
        store.save(TidalSession("other", None, SESSION.expires_at, "2", "DE"))

    assert store.load() == SESSION
    assert list(tmp_path.iterdir()) == [store.path]


def test_missing_and_clear(tmp_path: Path) -> None:
    store = JsonSessionStore(tmp_path / "session.json")

    assert store.load() is None
    store.clear()
    store.save(SESSION)
    store.clear()
    assert store.load() is None


def test_optional_fields(tmp_path: Path) -> None:
    store = JsonSessionStore(tmp_path / "session.json")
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
        JsonSessionStore(path).load()


def test_lock_file_location(tmp_path: Path) -> None:
    lock = JsonSessionStore(tmp_path / "session.json").lock()

    assert lock.path == tmp_path / "session.json.lock"


def test_lock_is_exclusive_across_processes(tmp_path: Path) -> None:
    path = tmp_path / "dir" / "session.lock"
    context = multiprocessing.get_context("spawn")

    with FileLock(path) as lock:
        assert lock.path.exists()
        with pytest.raises(RuntimeError, match="already held"):
            lock.acquire()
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


def test_release_without_acquire_and_failed_acquire(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    lock = FileLock(tmp_path / "x.lock")
    lock.release()

    def interrupted(fd: int, operation: int) -> None:
        raise KeyboardInterrupt

    monkeypatch.setattr(fcntl, "flock", interrupted)
    with pytest.raises(KeyboardInterrupt):
        lock.acquire()
    assert lock._fd is None


def test_lock_blocks_threads_until_released(tmp_path: Path) -> None:
    path = tmp_path / "session.lock"
    order: list[str] = []
    first = FileLock(path)
    first.acquire()

    def worker() -> None:
        with FileLock(path):
            order.append("second")

    thread = threading.Thread(target=worker)
    thread.start()
    thread.join(0.2)
    order.append("first")
    first.release()
    thread.join(5)

    assert order == ["first", "second"]
