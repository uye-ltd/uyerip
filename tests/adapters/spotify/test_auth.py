import asyncio
import base64
import dataclasses
import hashlib
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest

from tests.adapters.spotify.conftest import LoadFixture, MakeHttp
from uyerip.adapters.spotify.auth import AppToken, AppTokens, SpotifyAuth
from uyerip.services.errors import SpotifyApiError, SpotifyAuthRequiredError
from uyerip.services.models import SpotifyLogin, SpotifySession

NOW = datetime(2026, 12, 22, 12, 0, tzinfo=UTC)
REDIRECT = "http://127.0.0.1:8888/callback"
LOGIN = SpotifyLogin("https://accounts.spotify.com/authorize", REDIRECT, "state", "verifier")
SESSION = SpotifySession(
    access_token="old-access",
    refresh_token="old-refresh",
    expires_at=NOW,
    authorized_at=NOW - timedelta(days=30),
    client_id="client",
)

type MakeAuth = Callable[[httpx.Response], SpotifyAuth]


@pytest.fixture
def requests() -> list[httpx.Request]:
    return []


@pytest.fixture
def make_auth(make_http: MakeHttp, requests: list[httpx.Request]) -> MakeAuth:
    def make(response: httpx.Response) -> SpotifyAuth:
        def handler(request: httpx.Request) -> httpx.Response:
            requests.append(request)
            return response

        return SpotifyAuth(
            make_http(handler), client_id="client", client_secret="secret", now=lambda: NOW
        )

    return make


def form(request: httpx.Request) -> dict[str, str]:
    return {name: values[0] for name, values in parse_qs(request.content.decode()).items()}


def test_start_login(make_auth: MakeAuth) -> None:
    auth = make_auth(httpx.Response(200))

    login = auth.start_login(REDIRECT)

    url = urlsplit(login.authorization_url)
    query = {name: values[0] for name, values in parse_qs(url.query).items()}
    digest = hashlib.sha256(login.code_verifier.encode()).digest()
    assert url.netloc + url.path == "accounts.spotify.com/authorize"
    assert query == {
        "client_id": "client",
        "response_type": "code",
        "redirect_uri": REDIRECT,
        "state": login.state,
        "scope": "playlist-read-private playlist-read-collaborative",
        "code_challenge_method": "S256",
        "code_challenge": base64.urlsafe_b64encode(digest).decode().rstrip("="),
    }
    assert 43 <= len(login.code_verifier) <= 128
    assert login.state not in repr(login)
    assert login.code_verifier not in repr(login)
    assert auth.start_login(REDIRECT).state != login.state


async def test_finish_login(
    make_auth: MakeAuth, requests: list[httpx.Request], load_fixture: LoadFixture
) -> None:
    auth = make_auth(httpx.Response(200, json=load_fixture("token")))

    session = await auth.finish_login(LOGIN, "the-code")

    assert session == SpotifySession(
        "fake-access", "fake-refresh", NOW + timedelta(hours=1), NOW, "client"
    )
    assert form(requests[0]) == {
        "grant_type": "authorization_code",
        "code": "the-code",
        "redirect_uri": REDIRECT,
        "client_id": "client",
        "code_verifier": "verifier",
    }


async def test_login_without_refresh_token(make_auth: MakeAuth) -> None:
    auth = make_auth(httpx.Response(200, json={"access_token": "a", "expires_in": 1}))

    with pytest.raises(SpotifyApiError, match="no refresh token"):
        await auth.finish_login(LOGIN, "code")


@pytest.mark.parametrize("rotated", ["new-refresh", None])
async def test_refresh(
    make_auth: MakeAuth, requests: list[httpx.Request], rotated: str | None
) -> None:
    body = {"access_token": "new-access", "expires_in": 3600, "refresh_token": rotated}

    session = await make_auth(httpx.Response(200, json=body)).refresh(SESSION)

    assert session == dataclasses.replace(
        SESSION,
        access_token="new-access",
        refresh_token=rotated or "old-refresh",
        expires_at=NOW + timedelta(hours=1),
    )
    assert form(requests[0]) == {
        "grant_type": "refresh_token",
        "refresh_token": "old-refresh",
        "client_id": "client",
    }


async def test_refresh_with_another_client(
    make_auth: MakeAuth, requests: list[httpx.Request]
) -> None:
    other = dataclasses.replace(SESSION, client_id="other")

    with pytest.raises(SpotifyAuthRequiredError, match="another client ID"):
        await make_auth(httpx.Response(200)).refresh(other)
    assert requests == []


@pytest.mark.parametrize(
    ("response", "error", "message"),
    [
        (
            httpx.Response(400, json={"error": "invalid_grant"}),
            SpotifyAuthRequiredError,
            "expired or was revoked; run 'uyerip spotify login'",
        ),
        (
            httpx.Response(400, json={"error": "invalid_client"}),
            SpotifyAuthRequiredError,
            "UYERIP_SPOTIFY__CLIENT_ID",
        ),
        (httpx.Response(400, json={"error": "other"}), SpotifyApiError, r"\(HTTP 400, other\)"),
        (httpx.Response(403, text="<html>"), SpotifyApiError, r"\(HTTP 403\)"),
        (httpx.Response(200, text="<html>"), SpotifyApiError, "invalid JSON"),
    ],
)
async def test_refresh_errors(
    make_auth: MakeAuth, response: httpx.Response, error: type[Exception], message: str
) -> None:
    with pytest.raises(error, match=message):
        await make_auth(response).refresh(SESSION)


async def test_unexpected_token_response_does_not_quote_tokens(make_auth: MakeAuth) -> None:
    auth = make_auth(httpx.Response(200, json={"access_token": "very-secret"}))

    with pytest.raises(SpotifyApiError, match="Unexpected Spotify response") as caught:
        await auth.refresh(SESSION)
    assert "very-secret" not in str(caught.value.__cause__)


async def test_app_token(make_auth: MakeAuth, requests: list[httpx.Request]) -> None:
    auth = make_auth(httpx.Response(200, json={"access_token": "app", "expires_in": 60}))

    token = await auth.app_token()

    assert token == AppToken("app", NOW + timedelta(minutes=1))
    assert "'app'" not in repr(token)
    assert form(requests[0]) == {"grant_type": "client_credentials"}
    assert requests[0].headers["Authorization"] == "Basic Y2xpZW50OnNlY3JldA=="


async def test_app_token_needs_a_secret(make_http: MakeHttp) -> None:
    auth = SpotifyAuth(make_http(lambda _: httpx.Response(200)), client_id="client")

    with pytest.raises(SpotifyAuthRequiredError, match="no client secret"):
        await auth.app_token()


async def test_app_tokens_are_cached_until_expiry_or_rejection() -> None:
    fetched: list[AppToken] = []
    now = NOW

    async def fetch() -> AppToken:
        await asyncio.sleep(0)
        fetched.append(AppToken(f"app-{len(fetched)}", now + timedelta(hours=1)))
        return fetched[-1]

    tokens = AppTokens(fetch, now=lambda: now)

    assert set(await asyncio.gather(*(tokens.current() for _ in range(3)))) == {"app-0"}
    refreshed = await asyncio.gather(*(tokens.refresh("app-0") for _ in range(3)))
    assert set(refreshed) == {"app-1"}
    now += timedelta(minutes=59, seconds=30)
    assert await tokens.current() == "app-2"
    assert len(fetched) == 3
