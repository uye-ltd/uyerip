import asyncio
import random
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, datetime

import httpx

from uyerip.services.errors import TidalApiError
from uyerip.utils.log import get_logger

type Now = Callable[[], datetime]
type Sleep = Callable[[float], Awaitable[None]]

log = get_logger()


def utcnow() -> datetime:
    """Return the current UTC time; the default retry clock."""
    return datetime.now(UTC)


@dataclass(frozen=True, slots=True)
class RetryPolicy:
    """Retry limits and the injectable sleep, jitter, and clock."""

    max_retries: int = 5
    base_delay: float = 1.0
    max_delay: float = 60.0
    sleep: Sleep = asyncio.sleep
    jitter: Callable[[], float] = random.random
    now: Now = utcnow

    # Fail at once, instead of capping the wait, when `Retry-After` exceeds `max_delay`.
    fail_on_long_retry_after: bool = False

    def delay(self, attempt: int) -> float:
        """Exponential delay for a zero-based attempt, capped, with jitter of a factor 0.5 to 1."""
        delay = min(self.max_delay, self.base_delay * 2.0**attempt)
        return delay * (0.5 + self.jitter() / 2)


class TransientError(Exception):
    """A download failure worth retrying, such as a 5xx status or a truncated body."""


def check_status(response: httpx.Response, what: str) -> None:
    """Raise `TransientError` for 429 and 5xx responses and `TidalApiError` for other errors."""
    if response.status_code == httpx.codes.TOO_MANY_REQUESTS or response.is_server_error:
        raise TransientError(f"HTTP {response.status_code}")
    if response.is_error:
        raise TidalApiError(f"{what} returned HTTP {response.status_code}")


async def retry_transient[T](
    operation: Callable[[], Awaitable[T]],
    policy: RetryPolicy,
    *,
    what: str,
) -> T:
    """Run `operation`, retrying network errors and `TransientError`.

    Raises `TidalApiError` when the retries are exhausted.
    """
    attempt = 0
    while True:
        try:
            return await operation()
        except (httpx.RequestError, TransientError) as error:
            # A redirect loop fails the same way every time.
            permanent = isinstance(error, httpx.TooManyRedirects)
            if permanent or attempt >= policy.max_retries:
                raise TidalApiError(
                    f"{what} failed after {attempt + 1} attempts: {error!r}"
                ) from error
            delay = policy.delay(attempt)
            log.warning(
                "download failed, retrying",
                what=what,
                error=type(error).__name__,
                attempt=attempt + 1,
                delay=round(delay, 2),
            )
            await policy.sleep(delay)
            attempt += 1
