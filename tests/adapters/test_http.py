from collections.abc import Callable

import httpx
import pytest

from uyerip.adapters.http import RetryingHttp
from uyerip.adapters.transfer import RetryPolicy
from uyerip.services.errors import SpotifyApiError

type Handler = Callable[[httpx.Request], httpx.Response]


@pytest.mark.parametrize(
    ("fail_on_long", "retry_after", "delays"),
    [(True, "60", [60.0]), (False, "61", [60.0])],
)
async def test_retry_after_within_or_capped_at_the_maximum(
    fail_on_long: bool, retry_after: str, delays: list[float]
) -> None:
    responses = [httpx.Response(429, headers={"Retry-After": retry_after}), httpx.Response(200)]
    slept: list[float] = []

    async def sleep(seconds: float) -> None:
        slept.append(seconds)

    async with httpx.AsyncClient(transport=httpx.MockTransport(lambda _: responses.pop(0))) as c:
        http = RetryingHttp(
            c,
            service="Spotify",
            error=SpotifyApiError,
            retry=RetryPolicy(sleep=sleep, fail_on_long_retry_after=fail_on_long),
        )
        response = await http.request("GET", "https://api.spotify.com/v1/x")

    assert response.status_code == 200
    assert slept == delays


async def test_long_retry_after_fails_at_once() -> None:
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(429, headers={"Retry-After": "3600"})

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        policy = RetryPolicy(fail_on_long_retry_after=True)
        http = RetryingHttp(client, service="Spotify", error=SpotifyApiError, retry=policy)
        with pytest.raises(SpotifyApiError, match="Spotify returned HTTP 429 and asks to retry"):
            await http.request("GET", "https://api.spotify.com/v1/x")

    assert len(requests) == 1


async def no_sleep(seconds: float) -> None:
    return None


@pytest.mark.parametrize(
    ("failure", "attempts"),
    [(httpx.DecodingError("bad gzip"), 3), (httpx.TooManyRedirects("redirect loop"), 1)],
)
async def test_request_errors_raise_the_service_error(
    failure: httpx.RequestError, attempts: int
) -> None:
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        raise failure

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        policy = RetryPolicy(max_retries=2, sleep=no_sleep)
        http = RetryingHttp(client, service="Spotify", error=SpotifyApiError, retry=policy)
        with pytest.raises(SpotifyApiError, match="Network error from Spotify"):
            await http.request("GET", "https://api.spotify.com/v1/x")

    assert len(requests) == attempts
