import asyncio
import os
import threading
from pathlib import Path

import pytest

from uyerip.adapters.files import atomic_write_bytes, file_lock, remove_file


def test_atomic_write_creates_parents_and_replaces(tmp_path: Path) -> None:
    target = tmp_path / "a" / "b.bin"

    atomic_write_bytes(target, b"one")
    atomic_write_bytes(target, b"two")

    assert target.read_bytes() == b"two"
    assert [path.name for path in target.parent.iterdir()] == ["b.bin"]


def test_atomic_write_failure_keeps_old_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    target = tmp_path / "b.bin"
    target.write_bytes(b"old")

    def broken(source: str, destination: Path) -> None:
        raise OSError("disk full")

    monkeypatch.setattr("os.replace", broken)

    with pytest.raises(OSError, match="disk full"):
        atomic_write_bytes(target, b"new")

    assert target.read_bytes() == b"old"
    assert [path.name for path in tmp_path.iterdir()] == ["b.bin"]


def test_remove_file_ignores_missing(tmp_path: Path) -> None:
    present = tmp_path / "x"
    present.write_bytes(b"1")

    remove_file(present)
    remove_file(present)

    assert not present.exists()


async def test_cancelling_lock_during_open_closes_abandoned_descriptor(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "lock"
    loop = asyncio.get_running_loop()
    started = asyncio.Event()
    release = threading.Event()
    closed = asyncio.Event()
    real_open, real_close = os.open, os.close
    acquired_fd: int | None = None

    def delayed_open(name: Path, flags: int, mode: int = 0o777) -> int:
        nonlocal acquired_fd
        if name != path:
            return real_open(name, flags, mode)
        acquired_fd = real_open(name, flags, mode)
        loop.call_soon_threadsafe(started.set)
        release.wait(timeout=5)
        return acquired_fd

    def observe_close(fd: int) -> None:
        real_close(fd)
        if fd == acquired_fd:
            closed.set()

    async def acquire() -> None:
        async with file_lock(path):
            pytest.fail("cancelled task acquired lock")

    monkeypatch.setattr(os, "open", delayed_open)
    monkeypatch.setattr(os, "close", observe_close)
    task = asyncio.create_task(acquire())
    try:
        await asyncio.wait_for(started.wait(), timeout=2)
        task.cancel()
        await asyncio.sleep(0)
        assert not task.done()
        task.cancel()
        await asyncio.sleep(0)
        assert not task.done()
    finally:
        release.set()
        with pytest.raises(asyncio.CancelledError):
            await task

    assert closed.is_set()
