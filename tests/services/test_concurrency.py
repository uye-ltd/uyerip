import asyncio
import gc
import inspect
from collections.abc import Callable, Coroutine
from typing import Any

import pytest

from tests.services.fakes import EventToken
from uyerip.services.concurrency import TaskCache, first_error, gather_all, until_cancelled
from uyerip.services.errors import NotFoundError, RunCancelledError


async def value(result: int, delay: float = 0) -> int:
    await asyncio.sleep(delay)
    return result


async def fail(error: Exception) -> int:
    await asyncio.sleep(0)
    raise error


async def test_until_cancelled_returns_the_result() -> None:
    assert await until_cancelled(value(3), EventToken()) == 3


async def test_until_cancelled_propagates_errors() -> None:
    with pytest.raises(NotFoundError):
        await until_cancelled(fail(NotFoundError()), EventToken())


async def test_until_cancelled_before_start_closes_the_coroutine() -> None:
    token = EventToken()
    token.cancel()
    work = value(1)

    with pytest.raises(RunCancelledError):
        await until_cancelled(work, token)

    assert inspect.getcoroutinestate(work) == inspect.CORO_CLOSED


async def test_until_cancelled_before_start_with_a_future() -> None:
    token = EventToken()
    token.cancel()
    future: asyncio.Future[int] = asyncio.get_running_loop().create_future()

    with pytest.raises(RunCancelledError):
        await until_cancelled(future, token)


async def test_until_cancelled_cancels_running_work() -> None:
    token = EventToken()
    cleaned = asyncio.Event()

    async def slow() -> int:
        try:
            await asyncio.sleep(10)
        finally:
            cleaned.set()
        return 1

    asyncio.get_running_loop().call_soon(token.cancel)
    with pytest.raises(RunCancelledError):
        await until_cancelled(slow(), token)

    assert cleaned.is_set()


async def test_until_cancelled_reports_work_cancelled_elsewhere() -> None:
    async def cancel_self() -> int:
        raise asyncio.CancelledError

    with pytest.raises(RunCancelledError):
        await until_cancelled(cancel_self(), EventToken())


async def test_task_cache_logs_nothing_when_a_cancelled_callers_task_fails(
    caplog: pytest.LogCaptureFixture,
) -> None:
    cache: TaskCache[int] = TaskCache()
    release = asyncio.Event()

    async def fail_later() -> int:
        await release.wait()
        raise NotFoundError("gone")

    caller = asyncio.create_task(cache.get("key", fail_later))
    await asyncio.sleep(0)
    caller.cancel()
    with pytest.raises(asyncio.CancelledError):
        await caller

    release.set()
    for _ in range(3):
        await asyncio.sleep(0)
    del cache, caller
    gc.collect()

    assert not [record for record in caplog.records if record.name == "asyncio"]


async def test_task_cache_shares_one_task() -> None:
    cache: TaskCache[int] = TaskCache()
    calls = 0

    async def factory() -> int:
        nonlocal calls
        calls += 1
        return await value(5, 0.01)

    results = await asyncio.gather(*(cache.get("a", factory) for _ in range(3)))

    assert (results, calls) == ([5, 5, 5], 1)


async def test_task_cache_survives_a_cancelled_caller_and_closes() -> None:
    cache: TaskCache[int] = TaskCache()
    release = asyncio.Event()

    async def factory() -> int:
        await release.wait()
        return 7

    first = asyncio.create_task(cache.get("a", factory))
    await asyncio.sleep(0)
    first.cancel()
    second = asyncio.create_task(cache.get("a", factory))
    await asyncio.sleep(0)
    release.set()

    assert await second == 7
    pending = asyncio.create_task(cache.get("b", factory))
    release.clear()
    await asyncio.sleep(0)
    cache.close()
    with pytest.raises(asyncio.CancelledError):
        await pending


async def test_task_cache_evicts_done_entries_least_recently_used() -> None:
    cache: TaskCache[int] = TaskCache(max_done=2)
    calls: list[str] = []

    def factory(key: str) -> Callable[[], Coroutine[Any, Any, int]]:
        async def run() -> int:
            calls.append(key)
            return 1

        return run

    for key in ("a", "b", "a", "c", "a", "b"):
        await cache.get(key, factory(key))
        await asyncio.sleep(0)

    assert calls == ["a", "b", "c", "b"]


async def test_task_cache_keeps_in_flight_tasks_beyond_max_done() -> None:
    cache: TaskCache[int] = TaskCache(max_done=1)
    release = asyncio.Event()
    calls = 0

    async def slow() -> int:
        nonlocal calls
        calls += 1
        await release.wait()
        return 2

    waiting = [asyncio.create_task(cache.get(str(i), slow)) for i in range(3)]
    await asyncio.sleep(0)
    again = asyncio.create_task(cache.get("0", slow))
    await asyncio.sleep(0)
    release.set()

    assert await asyncio.gather(*waiting, again) == [2, 2, 2, 2]
    assert calls == 3


async def test_gather_all() -> None:
    assert await gather_all([value(1), value(2)]) == [1, 2]
    with pytest.raises(NotFoundError, match="x"):
        await gather_all([value(1, 1), fail(NotFoundError("x"))])


def test_first_error_unwraps_nested_groups() -> None:
    inner = ValueError("inner")
    group = BaseExceptionGroup("outer", [ExceptionGroup("mid", [inner]), KeyError()])

    assert first_error(group) is inner
