import dataclasses
import traceback
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Any
from urllib.parse import parse_qs

import httpx
import pytest

from uyerip.adapters.tidal.auth import CLIENT_ID, CLIENT_SECRET, DEVICE_GRANT, TidalAuth
from uyerip.adapters.tidal.http import TidalHttp
from uyerip.services.errors import AuthRequiredError, TidalApiError
from uyerip.services.models import DeviceLogin, TidalSession

type Load = Callable[[str], dict[str, Any]]
type Handler = Callable[[httpx.Request], httpx.Response]
type MakeHttp = Callable[[Handler], TidalHttp]

NOW = datetime(2026, 12, 18, 12, 0, tzinfo=UTC)
LOGIN = DeviceLogin(
    verification_url="https://link.tidal.com/ABCDE",
    user_code="ABCDE",
    device_code="fake-device-code",
    interval=2.0,
    expires_at=NOW + timedelta(minutes=5),
)
SESSION = TidalSession(
    access_token="old-access",
    refresh_token="fake-refresh-token",
    expires_at=NOW,
    user_id="1001",
    country_code="US",
)


def form(request: httpx.Request) -> dict[str, str]:
    return {key: values[0] for key, values in parse_qs(request.content.decode()).items()}


def queue(*responses: httpx.Response) -> tuple[Handler, list[httpx.Request]]:
    seen: list[httpx.Request] = []
    pending = list(responses)

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return pending.pop(0)

    return handler, seen


def make_auth(
    make_http: MakeHttp, *responses: httpx.Response
) -> tuple[TidalAuth, list[httpx.Request]]:
    handler, seen = queue(*responses)
    return TidalAuth(make_http(handler), now=lambda: NOW), seen


async def test_start_device_login(make_http: MakeHttp, load_fixture: Load) -> None:
    auth, seen = make_auth(
        make_http, httpx.Response(200, json=load_fixture("device_authorization"))
    )

    login = await auth.start_device_login()

    assert login.verification_url == "https://link.tidal.com/ABCDE"
    assert (login.user_code, login.device_code, login.interval) == (
        "ABCDE",
        "fake-device-code",
        2.0,
    )
    assert login.expires_at == NOW + timedelta(seconds=300)
    assert str(seen[0].url) == "https://auth.tidal.com/v1/oauth2/device_authorization"
    assert form(seen[0]) == {"client_id": CLIENT_ID, "scope": "r_usr+w_usr+w_sub"}
    assert "Authorization" not in seen[0].headers


async def test_start_device_login_keeps_scheme(make_http: MakeHttp, load_fixture: Load) -> None:
    body = load_fixture("device_authorization") | {
        "verificationUriComplete": None,
        "verificationUri": "https://link.tidal.com",
    }
    auth, _ = make_auth(make_http, httpx.Response(200, json=body))

    assert (await auth.start_device_login()).verification_url == "https://link.tidal.com"


async def test_start_device_login_refused(make_http: MakeHttp) -> None:
    auth, _ = make_auth(make_http, httpx.Response(400, json={"error": "invalid_client"}))

    with pytest.raises(TidalApiError, match="HTTP 400"):
        await auth.start_device_login()


async def test_poll_pending(make_http: MakeHttp) -> None:
    pending = {"status": 400, "error": "authorization_pending", "sub_status": 1002}
    auth, seen = make_auth(make_http, httpx.Response(400, json=pending))

    assert await auth.poll_device_login(LOGIN) is None
    assert form(seen[0])["grant_type"] == DEVICE_GRANT
    assert form(seen[0])["client_secret"] == CLIENT_SECRET
    assert "Authorization" not in seen[0].headers


async def test_poll_success(make_http: MakeHttp, load_fixture: Load) -> None:
    auth, _ = make_auth(make_http, httpx.Response(200, json=load_fixture("token")))

    session = await auth.poll_device_login(LOGIN)

    assert session is not None
    assert (session.user_id, session.country_code) == ("1001", "US")
    assert session.access_token == "fake-access-token"
    assert session.refresh_token == "fake-refresh-token"
    assert session.expires_at == NOW + timedelta(seconds=604800)
    assert session.client_id == CLIENT_ID


@pytest.mark.parametrize(
    ("body", "login"),
    [
        ({"status": 400, "error": "expired_token", "sub_status": 1003}, LOGIN),
        ({"status": 400, "sub_status": 1002}, dataclasses.replace(LOGIN, expires_at=NOW)),
        (None, LOGIN),
    ],
)
async def test_poll_expired(
    make_http: MakeHttp, body: dict[str, Any] | None, login: DeviceLogin
) -> None:
    response = httpx.Response(400, json=body) if body is not None else httpx.Response(400, text="?")
    auth, _ = make_auth(make_http, response)

    with pytest.raises(AuthRequiredError, match="expired or was denied"):
        await auth.poll_device_login(login)


async def test_poll_server_error(make_http: MakeHttp) -> None:
    auth, _ = make_auth(make_http, httpx.Response(403))

    with pytest.raises(TidalApiError, match="HTTP 403"):
        await auth.poll_device_login(LOGIN)


async def test_poll_without_user_fetches_session(make_http: MakeHttp, load_fixture: Load) -> None:
    token = load_fixture("token") | {"user": None}
    auth, seen = make_auth(
        make_http,
        httpx.Response(200, json=token),
        httpx.Response(200, json=load_fixture("session")),
    )

    session = await auth.poll_device_login(LOGIN)

    assert session is not None
    assert (session.user_id, session.country_code) == ("1001", "US")
    assert str(seen[1].url) == "https://api.tidal.com/v1/sessions"
    assert seen[1].headers["Authorization"] == "Bearer fake-access-token"


async def test_refresh_keeps_refresh_token(make_http: MakeHttp) -> None:
    token = {"access_token": "new-access", "expires_in": 3600}
    auth, seen = make_auth(make_http, httpx.Response(200, json=token))

    session = await auth.refresh(SESSION)

    assert (session.access_token, session.refresh_token) == ("new-access", "fake-refresh-token")
    assert (session.user_id, session.country_code) == ("1001", "US")
    assert session.expires_at == NOW + timedelta(hours=1)
    assert form(seen[0])["grant_type"] == "refresh_token"
    assert form(seen[0])["refresh_token"] == "fake-refresh-token"


async def test_refresh_with_foreign_client_omits_secret(
    make_http: MakeHttp, load_fixture: Load
) -> None:
    auth, seen = make_auth(make_http, httpx.Response(200, json=load_fixture("token")))

    session = await auth.refresh(dataclasses.replace(SESSION, client_id="desktop"))

    assert session.client_id == "desktop"
    assert form(seen[0])["client_id"] == "desktop"
    assert "client_secret" not in form(seen[0])
    assert "Authorization" not in seen[0].headers


async def test_refresh_override_client(make_http: MakeHttp, load_fixture: Load) -> None:
    handler, seen = queue(httpx.Response(200, json=load_fixture("token")))
    auth = TidalAuth(make_http(handler), client_id="mine", client_secret="secret", now=lambda: NOW)

    await auth.refresh(SESSION)

    assert form(seen[0])["client_id"] == "mine"
    assert form(seen[0])["client_secret"] == "secret"
    assert "Authorization" not in seen[0].headers


@pytest.mark.parametrize("status", [400, 401, 403])
async def test_refresh_refused(make_http: MakeHttp, status: int) -> None:
    auth, _ = make_auth(make_http, httpx.Response(status))

    with pytest.raises(AuthRequiredError, match="refused the refresh token"):
        await auth.refresh(SESSION)


async def test_refresh_errors(make_http: MakeHttp) -> None:
    auth, _ = make_auth(make_http, httpx.Response(418), httpx.Response(200, text="not json"))

    with pytest.raises(AuthRequiredError, match="no refresh token"):
        await auth.refresh(dataclasses.replace(SESSION, refresh_token=None))
    with pytest.raises(TidalApiError, match="HTTP 418"):
        await auth.refresh(SESSION)
    with pytest.raises(TidalApiError, match="token refresh"):
        await auth.refresh(SESSION)


async def test_complete_session(make_http: MakeHttp, load_fixture: Load) -> None:
    auth, _ = make_auth(
        make_http,
        httpx.Response(200, json=load_fixture("session") | {"countryCode": "DE"}),
        httpx.Response(401),
        httpx.Response(400, json={"userMessage": "Bad session"}),
    )
    partial = dataclasses.replace(SESSION, user_id="", country_code="", client_id="desktop")

    session = await auth.complete_session(partial)

    assert (session.user_id, session.country_code, session.client_id) == ("1001", "DE", "desktop")
    with pytest.raises(AuthRequiredError, match="rejected the access token"):
        await auth.complete_session(partial)
    with pytest.raises(TidalApiError, match="Bad session"):
        await auth.complete_session(partial)


async def test_malformed_token_response_keeps_tokens_out_of_the_traceback(
    make_http: MakeHttp,
) -> None:
    body = {"access_token": "secret-access", "refresh_token": "secret-refresh"}
    handler, _ = queue(httpx.Response(200, json=body))
    auth = TidalAuth(make_http(handler), now=lambda: NOW)

    with pytest.raises(TidalApiError, match="token refresh") as error:
        await auth.refresh(SESSION)

    text = "".join(traceback.format_exception(error.value))
    assert "expires_in" in text
    assert "secret-" not in text
