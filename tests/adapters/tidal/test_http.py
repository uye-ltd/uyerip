import dataclasses
from collections.abc import AsyncIterator, Callable
from datetime import UTC, datetime, timedelta
from email.utils import format_datetime

import httpx
import pytest

from uyerip.adapters.tidal.http import (
    TidalApi,
    TidalHttp,
    build_client,
)
from uyerip.adapters.tidal.limiter import TokenBucket
from uyerip.adapters.transfer import RetryPolicy
from uyerip.services.errors import (
    AssetNotReadyError,
    AuthRequiredError,
    NotFoundError,
    TidalApiError,
)
from uyerip.services.models import TidalSession

type Handler = Callable[[httpx.Request], httpx.Response]

NOW = datetime(2026, 12, 18, 12, 0, tzinfo=UTC)
SESSION = TidalSession(
    access_token="fake-access",
    refresh_token="fake-refresh",
    expires_at=datetime(2030, 1, 1, tzinfo=UTC),
    user_id="1001",
    country_code="US",
)

type MakeHttp = Callable[..., TidalHttp]


class RecordingSleep:
    def __init__(self) -> None:
        self.delays: list[float] = []

    async def __call__(self, seconds: float) -> None:
        self.delays.append(seconds)


class RefreshingCredentials:
    def __init__(self) -> None:
        self.session = SESSION
        self.refreshes = 0

    async def current(self) -> TidalSession:
        return self.session

    async def refresh(self, rejected: TidalSession) -> TidalSession:
        self.refreshes += 1
        self.session = dataclasses.replace(rejected, access_token=f"fake-access-{self.refreshes}")
        return self.session


@pytest.fixture
def sleep() -> RecordingSleep:
    return RecordingSleep()


@pytest.fixture
async def http_factory(sleep: RecordingSleep) -> AsyncIterator[MakeHttp]:
    clients: list[httpx.AsyncClient] = []

    def make(
        handler: Handler, max_retries: int = 2, limiter: TokenBucket | None = None
    ) -> TidalHttp:
        client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
        clients.append(client)
        policy = RetryPolicy(
            max_retries=max_retries, sleep=sleep, jitter=lambda: 1.0, now=lambda: NOW
        )
        return TidalHttp(client, retry=policy, limiter=limiter)

    yield make
    for client in clients:
        await client.aclose()


def sequence(*responses: httpx.Response | Exception) -> tuple[Handler, list[httpx.Request]]:
    requests: list[httpx.Request] = []
    pending = list(responses)

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        result = pending.pop(0)
        if isinstance(result, Exception):
            raise result
        return result

    return handler, requests


async def test_build_client_sets_timeouts() -> None:
    async with build_client(connect_timeout=3.0, read_timeout=7.0) as client:
        assert client.timeout.connect == 3.0
        assert client.timeout.read == 7.0


async def test_retry_after_seconds_then_success(
    http_factory: MakeHttp, sleep: RecordingSleep
) -> None:
    handler, requests = sequence(
        httpx.Response(429, headers={"Retry-After": "7"}),
        httpx.Response(200, json={"ok": True}),
    )

    response = await http_factory(handler).request("GET", "https://api.tidal.com/v1/x")

    assert response.json() == {"ok": True}
    assert len(requests) == 2
    assert sleep.delays == [7.0]


async def test_retry_after_http_date(http_factory: MakeHttp, sleep: RecordingSleep) -> None:
    moment = format_datetime(NOW + timedelta(seconds=12), usegmt=True)
    handler, _ = sequence(
        httpx.Response(503, headers={"Retry-After": moment}),
        httpx.Response(200),
    )

    await http_factory(handler).request("GET", "https://api.tidal.com/v1/x")

    assert sleep.delays == [12.0]


@pytest.mark.parametrize("value", ["soon", "-5", "Thu, 01 Jan 2026 00:00:00 GMT"])
async def test_unusable_retry_after_falls_back(
    http_factory: MakeHttp,
    sleep: RecordingSleep,
    value: str,
) -> None:
    handler, _ = sequence(httpx.Response(429, headers={"Retry-After": value}), httpx.Response(200))

    await http_factory(handler).request("GET", "https://api.tidal.com/v1/x")

    assert sleep.delays == [1.0]


async def test_server_errors_exhaust_retries(http_factory: MakeHttp, sleep: RecordingSleep) -> None:
    handler, requests = sequence(*(httpx.Response(status) for status in (500, 502, 504)))

    with pytest.raises(TidalApiError, match="HTTP 504 after 3 attempts"):
        await http_factory(handler).request("GET", "https://api.tidal.com/v1/x")

    assert len(requests) == 3
    assert sleep.delays == [1.0, 2.0]


async def test_backoff_is_capped(sleep: RecordingSleep) -> None:
    handler, _ = sequence(*(httpx.Response(500) for _ in range(4)), httpx.Response(200))
    policy = RetryPolicy(max_retries=4, max_delay=3.0, sleep=sleep, jitter=lambda: 0.0)
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        await TidalHttp(client, retry=policy).request("GET", "https://api.tidal.com/v1/x")

    assert sleep.delays == [0.5, 1.0, 1.5, 1.5]


def test_retry_policy_delay_doubles_and_is_capped() -> None:
    policy = RetryPolicy(base_delay=1.0, max_delay=3.0, jitter=lambda: 1.0)

    assert [policy.delay(attempt) for attempt in range(4)] == [1.0, 2.0, 3.0, 3.0]
    assert RetryPolicy(jitter=lambda: 0.0).delay(0) == 0.5


async def test_transport_timeout_is_retried(http_factory: MakeHttp, sleep: RecordingSleep) -> None:
    handler, requests = sequence(httpx.ReadTimeout("slow"), httpx.Response(200))

    response = await http_factory(handler).request("GET", "https://api.tidal.com/v1/x")

    assert response.status_code == 200
    assert len(requests) == 2


async def test_transport_errors_exhaust_retries(http_factory: MakeHttp) -> None:
    handler, _ = sequence(httpx.ConnectError("down"), httpx.ConnectError("down"))

    with pytest.raises(TidalApiError, match="Network error"):
        await http_factory(handler, max_retries=1).request("GET", "https://api.tidal.com/v1/x")


async def test_limiter_is_used_for_each_attempt(http_factory: MakeHttp) -> None:
    limiter = TokenBucket(60, burst=10, clock=lambda: 0.0)
    handler, _ = sequence(httpx.Response(500), httpx.Response(200))

    await http_factory(handler, limiter=limiter).request("GET", "https://api.tidal.com/v1/x")

    assert limiter._tokens == 8


async def test_api_adds_country_and_bearer(http_factory: MakeHttp) -> None:
    handler, requests = sequence(httpx.Response(200, json={"id": 1}))
    api = TidalApi(http_factory(handler), RefreshingCredentials())

    assert await api.get("tracks/1", {"limit": 5}) == {"id": 1}
    assert (await api.session()).user_id == "1001"

    request = requests[0]
    assert request.url.path == "/v1/tracks/1"
    assert request.url.params["countryCode"] == "US"
    assert request.url.params["limit"] == "5"
    assert request.headers["Authorization"] == "Bearer fake-access"


async def test_api_country_override(http_factory: MakeHttp) -> None:
    handler, requests = sequence(httpx.Response(200, json={}))
    api = TidalApi(http_factory(handler), RefreshingCredentials(), country_code="DE")

    await api.get("tracks/1")

    assert requests[0].url.params["countryCode"] == "DE"


async def test_api_refreshes_once_on_401(http_factory: MakeHttp) -> None:
    expired = {"status": 401, "subStatus": 11003, "userMessage": "The token has expired."}
    handler, requests = sequence(httpx.Response(401, json=expired), httpx.Response(200, json={}))
    credentials = RefreshingCredentials()

    await TidalApi(http_factory(handler), credentials).get("tracks/1")

    assert credentials.refreshes == 1
    assert requests[1].headers["Authorization"] == "Bearer fake-access-1"


async def test_api_second_401_requires_login(http_factory: MakeHttp) -> None:
    handler, _ = sequence(httpx.Response(401), httpx.Response(401, text="nope"))
    credentials = RefreshingCredentials()

    with pytest.raises(AuthRequiredError, match="auth login"):
        await TidalApi(http_factory(handler), credentials).get("tracks/1")

    assert credentials.refreshes == 1


async def test_api_asset_not_ready_is_not_an_auth_error(http_factory: MakeHttp) -> None:
    body = {"status": 401, "subStatus": 4005, "userMessage": "Asset is not ready for playback"}
    handler, _ = sequence(httpx.Response(401, json=body))
    credentials = RefreshingCredentials()

    with pytest.raises(AssetNotReadyError, match="Asset is not ready for playback"):
        await TidalApi(http_factory(handler), credentials).get("tracks/1/playbackinfopostpaywall")

    assert credentials.refreshes == 0


async def test_api_404_is_not_found(http_factory: MakeHttp) -> None:
    handler, _ = sequence(httpx.Response(404, json={"status": 404, "subStatus": 2001}))

    with pytest.raises(NotFoundError, match="albums/1"):
        await TidalApi(http_factory(handler), RefreshingCredentials()).get("albums/1")


async def test_api_other_4xx_carries_user_message(http_factory: MakeHttp) -> None:
    body = {"status": 400, "subStatus": 1002, "userMessage": "Invalid country code"}
    handler, _ = sequence(httpx.Response(400, json=body))

    with pytest.raises(TidalApiError, match=r"HTTP 400 .*Invalid country code \(subStatus 1002\)"):
        await TidalApi(http_factory(handler), RefreshingCredentials()).get("tracks/1")


async def test_api_4xx_without_body_uses_reason(http_factory: MakeHttp) -> None:
    handler, _ = sequence(httpx.Response(403, text="<html>"))

    with pytest.raises(TidalApiError, match="Forbidden"):
        await TidalApi(http_factory(handler), RefreshingCredentials()).get("tracks/1")


async def test_api_invalid_json(http_factory: MakeHttp) -> None:
    handler, _ = sequence(httpx.Response(200, text="not json"))

    with pytest.raises(TidalApiError, match="invalid JSON"):
        await TidalApi(http_factory(handler), RefreshingCredentials()).get("tracks/1")


async def test_tokens_are_not_logged(
    http_factory: MakeHttp, capsys: pytest.CaptureFixture[str]
) -> None:
    handler, _ = sequence(httpx.Response(429), httpx.Response(401), httpx.Response(200, json={}))

    await TidalApi(http_factory(handler), RefreshingCredentials()).get("tracks/1")

    captured = capsys.readouterr()
    assert "fake-access" not in captured.out + captured.err
