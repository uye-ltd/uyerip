import asyncio
from datetime import UTC

from uyerip.runtime import EventCancelToken, SystemClock, new_request_id


def test_system_clock_is_timezone_aware_utc() -> None:
    assert SystemClock().now().tzinfo is UTC


def test_request_ids_are_unique() -> None:
    assert new_request_id() != new_request_id()
    assert len(new_request_id()) == 32


async def test_cancel_token_wakes_waiters() -> None:
    token = EventCancelToken()
    waiter = asyncio.create_task(token.wait())
    await asyncio.sleep(0)
    assert not token.is_cancelled()
    assert not waiter.done()

    token.cancel()
    await asyncio.wait_for(waiter, timeout=1)

    assert token.is_cancelled()
