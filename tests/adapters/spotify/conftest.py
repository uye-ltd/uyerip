import json
from collections.abc import AsyncIterator, Callable
from pathlib import Path
from typing import Any

import httpx
import pytest

from uyerip.adapters.spotify.http import SpotifyHttp
from uyerip.adapters.transfer import RetryPolicy

type Handler = Callable[[httpx.Request], httpx.Response]
type LoadFixture = Callable[[str], dict[str, Any]]
type MakeHttp = Callable[[Handler], SpotifyHttp]

FIXTURES = Path(__file__).resolve().parents[2] / "fixtures" / "spotify"


def spotify_id(kind: str, number: int) -> str:
    """Build an ID as used in the fixtures: T for tracks, B albums, A artists, P playlists."""
    return f"{kind}{number:021d}"


async def no_sleep(seconds: float) -> None:
    return None


@pytest.fixture
def load_fixture() -> LoadFixture:
    def load(name: str) -> dict[str, Any]:
        data: dict[str, Any] = json.loads((FIXTURES / f"{name}.json").read_text(encoding="utf-8"))
        return data

    return load


@pytest.fixture
async def make_http() -> AsyncIterator[MakeHttp]:
    clients: list[httpx.AsyncClient] = []

    def make(handler: Handler) -> SpotifyHttp:
        client = httpx.AsyncClient(transport=httpx.MockTransport(handler), follow_redirects=True)
        clients.append(client)
        return SpotifyHttp(client, retry=RetryPolicy(max_retries=1, sleep=no_sleep))

    yield make
    for client in clients:
        await client.aclose()
