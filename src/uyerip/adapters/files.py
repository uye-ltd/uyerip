import asyncio
import contextlib
import fcntl
import os
import tempfile
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from pathlib import Path


def atomic_write_bytes(path: Path, data: bytes) -> None:
    """Write `data` to `path` through a temporary file in the same directory."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temp_name = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
        os.replace(temp_name, path)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(temp_name)
        raise


def remove_file(path: Path) -> None:
    """Delete a file, ignoring a missing one."""
    with contextlib.suppress(FileNotFoundError):
        path.unlink()


@asynccontextmanager
async def file_lock(path: Path) -> AsyncIterator[None]:
    """Acquire an exclusive advisory lock without blocking on other holders."""
    opening = asyncio.create_task(
        asyncio.to_thread(os.open, path, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    )
    try:
        fd = await asyncio.shield(opening)
    except asyncio.CancelledError:
        with contextlib.suppress(OSError):
            os.close(await _finish_file_task(opening))
        raise
    try:
        while True:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                await asyncio.sleep(0.05)
            else:
                break
        yield
    finally:
        os.close(fd)


async def _finish_file_task[T](task: asyncio.Task[T]) -> T:
    # The thread must finish before the caller can release a lock or shut down the loop.
    while not task.done():
        try:
            await asyncio.shield(task)
        except asyncio.CancelledError:
            continue
    return task.result()


async def run_file_mutation[T, **P](
    operation: Callable[P, T], /, *args: P.args, **kwargs: P.kwargs
) -> T:
    """Finish work in the thread before cancellation can release a caller's lock."""
    task = asyncio.create_task(asyncio.to_thread(operation, *args, **kwargs))
    try:
        return await asyncio.shield(task)
    except asyncio.CancelledError:
        await _finish_file_task(task)
        raise
