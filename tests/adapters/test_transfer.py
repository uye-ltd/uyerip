import httpx
import pytest

from uyerip.adapters.transfer import RetryPolicy, retry_transient
from uyerip.services.errors import TidalApiError


async def no_sleep(seconds: float) -> None:
    return None


@pytest.mark.parametrize(
    ("failure", "attempts"),
    [(httpx.DecodingError("bad gzip"), 3), (httpx.TooManyRedirects("redirect loop"), 1)],
)
async def test_request_errors_raise_a_service_error(
    failure: httpx.RequestError, attempts: int
) -> None:
    calls: list[None] = []

    async def operation() -> None:
        calls.append(None)
        raise failure

    policy = RetryPolicy(max_retries=2, sleep=no_sleep)

    with pytest.raises(TidalApiError, match=f"cover failed after {attempts} attempts"):
        await retry_transient(operation, policy, what="cover")

    assert len(calls) == attempts
