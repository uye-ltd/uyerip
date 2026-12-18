import asyncio
import uuid
from datetime import UTC, datetime


class SystemClock:
    """`Clock` backed by the system time in UTC."""

    def now(self) -> datetime:
        """Return the current UTC time."""
        return datetime.now(UTC)


class EventCancelToken:
    """`CancelToken` set by `cancel()`, for example from a signal handler."""

    def __init__(self) -> None:
        self._event = asyncio.Event()

    def cancel(self) -> None:
        """Request cancellation."""
        self._event.set()

    def is_cancelled(self) -> bool:
        """Whether `cancel()` was called."""
        return self._event.is_set()

    async def wait(self) -> None:
        """Return once `cancel()` was called."""
        await self._event.wait()


def new_request_id() -> str:
    """Return a unique ID for a download request."""
    return uuid.uuid4().hex
