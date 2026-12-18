from collections.abc import Awaitable, Callable

import httpx

from uyerip.adapters.tidal.http import RetryPolicy
from uyerip.services.errors import TidalApiError
from uyerip.utils.log import get_logger

log = get_logger()


class TransientError(Exception):
    """A download failure worth retrying, such as a 5xx status or a truncated body."""


def check_status(response: httpx.Response, what: str) -> None:
    """Raise `TransientError` for 429 and 5xx responses and `TidalApiError` for other errors."""
    if response.status_code == httpx.codes.TOO_MANY_REQUESTS or response.is_server_error:
        raise TransientError(f"HTTP {response.status_code}")
    if response.is_error:
        raise TidalApiError(f"{what} returned HTTP {response.status_code}")


def backoff_delay(policy: RetryPolicy, attempt: int) -> float:
    """Exponential delay for a zero-based attempt, capped and jittered by a factor of 0.5 to 1."""
    delay = min(policy.max_delay, policy.base_delay * 2.0**attempt)
    return delay * (0.5 + policy.jitter() / 2)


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
        except (httpx.TransportError, TransientError) as error:
            if attempt >= policy.max_retries:
                raise TidalApiError(
                    f"{what} failed after {attempt + 1} attempts: {error!r}"
                ) from error
            delay = backoff_delay(policy, attempt)
            log.warning(
                "download failed, retrying",
                what=what,
                error=type(error).__name__,
                attempt=attempt + 1,
                delay=round(delay, 2),
            )
            await policy.sleep(delay)
            attempt += 1
