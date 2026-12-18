import pytest

from uyerip.adapters.tidal.limiter import TokenBucket


class FakeClock:
    def __init__(self) -> None:
        self.now = 0.0
        self.sleeps: list[float] = []

    def __call__(self) -> float:
        return self.now

    async def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        self.now += seconds


async def test_burst_then_waits_at_rate() -> None:
    clock = FakeClock()
    bucket = TokenBucket(60, burst=2, clock=clock, sleep=clock.sleep)

    for _ in range(4):
        await bucket.acquire()

    assert clock.sleeps == [pytest.approx(1.0), pytest.approx(1.0)]
    assert clock.now == pytest.approx(2.0)


async def test_refills_over_time_up_to_capacity() -> None:
    clock = FakeClock()
    bucket = TokenBucket(120, burst=3, clock=clock, sleep=clock.sleep)
    for _ in range(3):
        await bucket.acquire()

    clock.now += 60
    for _ in range(3):
        await bucket.acquire()

    assert clock.sleeps == []


def test_default_burst_and_validation() -> None:
    assert TokenBucket(120, clock=lambda: 0.0)._capacity == 10
    assert TokenBucket(5, clock=lambda: 0.0)._capacity == 1
    with pytest.raises(ValueError, match="at least 1"):
        TokenBucket(0)
