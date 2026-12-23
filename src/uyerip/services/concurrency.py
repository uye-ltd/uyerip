import asyncio
from collections.abc import Awaitable, Callable, Coroutine, Iterable
from typing import Any

from uyerip.services.errors import RunCancelledError
from uyerip.services.ports import CancelToken


async def until_cancelled[T](work: Awaitable[T], cancel: CancelToken) -> T:
    """Await `work`; once `cancel` is set, cancel it, wait for its cleanup, and raise.

    Raises `RunCancelledError` when the token wins the race.
    """
    if cancel.is_cancelled():
        if isinstance(work, Coroutine):
            work.close()
        raise RunCancelledError("Cancelled")

    task = asyncio.ensure_future(work)
    waiter = asyncio.ensure_future(cancel.wait())
    try:
        await asyncio.wait({task, waiter}, return_when=asyncio.FIRST_COMPLETED)
    finally:
        waiter.cancel()
        if not task.done():
            task.cancel()
        await asyncio.gather(task, waiter, return_exceptions=True)

    if task.cancelled():
        raise RunCancelledError("Cancelled")
    return task.result()


class TaskCache[T]:
    """Run each keyed coroutine once; concurrent callers of one key share its task.

    With `max_done`, finished entries beyond that count are evicted least recently used first;
    running tasks are never evicted.
    """

    def __init__(self, max_done: int | None = None) -> None:
        self._max_done = max_done
        self._tasks: dict[str, asyncio.Task[T]] = {}

    async def get(self, key: str, factory: Callable[[], Coroutine[Any, Any, T]]) -> T:
        """Return the result for `key`, starting `factory()` on the first request."""
        task = self._tasks.pop(key, None)
        if task is None:
            task = asyncio.create_task(factory())
            task.add_done_callback(self._finished)
        self._tasks[key] = task  # most recently used last
        self._evict()

        # Unlike a direct await, `wait` does not cancel the shared task with its caller, and unlike
        # `shield`, it does not log the task's later failure.
        await asyncio.wait({task})
        return task.result()

    def discard_failed(self, key: str) -> None:
        """Allow a later request to retry a completed failure."""
        task = self._tasks.get(key)
        if task is not None and task.done() and (task.cancelled() or task.exception() is not None):
            del self._tasks[key]

    def _finished(self, task: asyncio.Task[T]) -> None:
        # Retrieved here because every caller may have been cancelled.
        if not task.cancelled():
            task.exception()
        self._evict()

    def _evict(self) -> None:
        if self._max_done is None:
            return
        done = [key for key, task in self._tasks.items() if task.done()]
        for key in done[: max(0, len(done) - self._max_done)]:
            del self._tasks[key]

    def close(self) -> None:
        """Cancel tasks that are still running."""
        for task in self._tasks.values():
            task.cancel()


def first_error(group: BaseExceptionGroup[BaseException]) -> BaseException:
    """Return the first leaf exception of a possibly nested group."""
    error = group.exceptions[0]
    return first_error(error) if isinstance(error, BaseExceptionGroup) else error


async def gather_all[T](works: Iterable[Coroutine[Any, Any, T]]) -> list[T]:
    """Run coroutines concurrently; on the first error cancel the rest and raise that error."""
    try:
        async with asyncio.TaskGroup() as group:
            tasks = [group.create_task(work) for work in works]
    except BaseExceptionGroup as errors:
        raise first_error(errors) from None
    return [task.result() for task in tasks]
