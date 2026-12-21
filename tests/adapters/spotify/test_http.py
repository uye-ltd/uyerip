import httpx
import pytest

from tests.adapters.spotify.conftest import MakeHttp
from uyerip.adapters.spotify.http import SpotifyApi
from uyerip.services.errors import NotFoundError, SpotifyApiError, SpotifyAuthRequiredError


class Tokens:
    hint = "do something"

    def __init__(self) -> None:
        self.rejected: list[str] = []

    async def current(self) -> str:
        return "token-0"

    async def refresh(self, rejected: str) -> str:
        self.rejected.append(rejected)
        return f"token-{len(self.rejected)}"


async def test_refreshes_once_on_401(make_http: MakeHttp) -> None:
    seen: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request.headers["Authorization"])
        if len(seen) == 1:
            return httpx.Response(401)
        return httpx.Response(200, json={"url": str(request.url)})

    tokens = Tokens()

    data = await SpotifyApi(make_http(handler), tokens).get("tracks/1", {"a": 1})

    assert data == {"url": "https://api.spotify.com/v1/tracks/1?a=1"}
    assert seen == ["Bearer token-0", "Bearer token-1"]
    assert tokens.rejected == ["token-0"]


async def test_second_401_requires_authorization(make_http: MakeHttp) -> None:
    tokens = Tokens()
    api = SpotifyApi(make_http(lambda _: httpx.Response(401)), tokens)

    with pytest.raises(SpotifyAuthRequiredError, match="rejected the access token; do something"):
        await api.get("tracks/1")
    assert len(tokens.rejected) == 1


@pytest.mark.parametrize(
    ("response", "error", "message"),
    [
        (httpx.Response(404), NotFoundError, "Not found on Spotify: tracks/1"),
        (
            httpx.Response(403, json={"error": {"status": 403, "message": "User not registered"}}),
            SpotifyApiError,
            "HTTP 403 for tracks/1: User not registered",
        ),
        (httpx.Response(400, text="oops"), SpotifyApiError, "HTTP 400 for tracks/1: Bad Request"),
        (httpx.Response(200, text="oops"), SpotifyApiError, "invalid JSON"),
        (
            httpx.Response(429, headers={"Retry-After": "80000"}),
            SpotifyApiError,
            "asks to retry after 80000 s",
        ),
        (httpx.Response(503), SpotifyApiError, "HTTP 503 after 2 attempts"),
    ],
)
async def test_errors(
    make_http: MakeHttp, response: httpx.Response, error: type[Exception], message: str
) -> None:
    api = SpotifyApi(make_http(lambda _: response), Tokens())

    with pytest.raises(error, match=message):
        await api.get("tracks/1")


@pytest.mark.parametrize(
    "url",
    [
        "http://api.spotify.com/v1/x",
        "https://api.spotify.com.example.test/v1/x",
        "https://api.spotify.com@example.test/v1/x",
        "https://user@api.spotify.com/v1/x",
        "https://api.spotify.com:8443/v1/x",
        "https://[broken/v1/x",
    ],
)
async def test_token_is_not_sent_to_other_hosts(make_http: MakeHttp, url: str) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        pytest.fail("a request was sent")

    with pytest.raises(SpotifyApiError, match="paging URL"):
        await SpotifyApi(make_http(handler), Tokens()).get(url)
