import json
from collections.abc import AsyncIterator, Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx
import pytest

from uyerip.adapters.tidal.http import TidalApi, TidalHttp
from uyerip.adapters.transfer import RetryPolicy
from uyerip.services.models import TidalSession

type Handler = Callable[[httpx.Request], httpx.Response]

FIXTURES = Path(__file__).resolve().parents[2] / "fixtures" / "tidal"
SESSION = TidalSession(
    access_token="fake-access",
    refresh_token="fake-refresh",
    expires_at=datetime(2030, 1, 1, tzinfo=UTC),
    user_id="1001",
    country_code="US",
)


class StaticCredentials:
    async def current(self) -> TidalSession:
        return SESSION

    async def refresh(self, rejected: TidalSession) -> TidalSession:
        return SESSION


async def no_sleep(seconds: float) -> None:
    return None


@pytest.fixture
def load_fixture() -> Callable[[str], dict[str, Any]]:
    def load(name: str) -> dict[str, Any]:
        data: dict[str, Any] = json.loads((FIXTURES / f"{name}.json").read_text(encoding="utf-8"))
        return data

    return load


@pytest.fixture
async def make_http() -> AsyncIterator[Callable[[Handler], TidalHttp]]:
    clients: list[httpx.AsyncClient] = []

    def make(handler: Handler) -> TidalHttp:
        client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
        clients.append(client)
        return TidalHttp(client, retry=RetryPolicy(max_retries=2, sleep=no_sleep))

    yield make
    for client in clients:
        await client.aclose()


@pytest.fixture
def make_api(make_http: Callable[[Handler], TidalHttp]) -> Callable[[Handler], TidalApi]:
    def make(handler: Handler) -> TidalApi:
        return TidalApi(make_http(handler), StaticCredentials())

    return make
