import asyncio
import time
from collections.abc import Awaitable, Callable

type Sleep = Callable[[float], Awaitable[None]]
type MonotonicClock = Callable[[], float]


class TokenBucket:
    """Async token-bucket rate limiter: `rate_per_minute` requests with bursts of `burst`."""

    def __init__(
        self,
        rate_per_minute: int,
        *,
        burst: int | None = None,
        clock: MonotonicClock = time.monotonic,
        sleep: Sleep = asyncio.sleep,
    ) -> None:
        if rate_per_minute < 1:
            raise ValueError("rate_per_minute must be at least 1")
        self._rate = rate_per_minute / 60
        self._capacity = float(burst if burst is not None else max(1, rate_per_minute // 12))
        self._tokens = self._capacity
        self._clock = clock
        self._sleep = sleep
        self._updated = clock()
        self._lock = asyncio.Lock()

    async def acquire(self) -> None:
        """Wait until a token is available and take it."""
        # Waiters queue on the lock, so tokens are granted in arrival order.
        async with self._lock:
            while True:
                self._refill()
                if self._tokens >= 1:
                    self._tokens -= 1
                    return
                await self._sleep((1 - self._tokens) / self._rate)

    def _refill(self) -> None:
        now = self._clock()
        elapsed = max(0.0, now - self._updated)
        self._updated = now
        self._tokens = min(self._capacity, self._tokens + elapsed * self._rate)
