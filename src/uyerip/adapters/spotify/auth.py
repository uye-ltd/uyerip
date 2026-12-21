import asyncio
import base64
import hashlib
import secrets
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Final
from urllib.parse import urlencode

import httpx

from uyerip.adapters.spotify.http import SpotifyHttp
from uyerip.adapters.spotify.schemas import TokenError, TokenResponse, parse_model
from uyerip.adapters.transfer import Now, utcnow
from uyerip.services.errors import (
    SPOTIFY_LOGIN_HINT,
    SPOTIFY_SETUP_HINT,
    SpotifyApiError,
    SpotifyAuthRequiredError,
)
from uyerip.services.models import SpotifyLogin, SpotifySession
from uyerip.utils.log import get_logger

AUTHORIZE_URL: Final = "https://accounts.spotify.com/authorize"
TOKEN_URL: Final = "https://accounts.spotify.com/api/token"  # noqa: S105  # Not a secret.
SCOPES: Final = ("playlist-read-private", "playlist-read-collaborative")

APP_TOKEN_MARGIN: Final = timedelta(minutes=1)

log = get_logger()


@dataclass(frozen=True, slots=True)
class AppToken:
    """Access token of the app itself, without a user."""

    access_token: str = field(repr=False)
    expires_at: datetime


class SpotifyAuth:
    """`SpotifyAuthGateway` for the code flow with PKCE, and the source of app tokens."""

    def __init__(
        self,
        http: SpotifyHttp,
        *,
        client_id: str,
        client_secret: str | None = None,
        now: Now = utcnow,
    ) -> None:
        self._http = http
        self._client_id = client_id
        self._client_secret = client_secret
        self._now = now

    def start_login(self, redirect_uri: str) -> SpotifyLogin:
        """Prepare a login with a new `state` and PKCE verifier."""
        verifier = secrets.token_urlsafe(64)
        state = secrets.token_urlsafe(32)
        digest = hashlib.sha256(verifier.encode("ascii")).digest()
        query = {
            "client_id": self._client_id,
            "response_type": "code",
            "redirect_uri": redirect_uri,
            "state": state,
            "scope": " ".join(SCOPES),
            "code_challenge_method": "S256",
            "code_challenge": base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii"),
        }
        return SpotifyLogin(f"{AUTHORIZE_URL}?{urlencode(query)}", redirect_uri, state, verifier)

    async def finish_login(self, login: SpotifyLogin, code: str) -> SpotifySession:
        """Exchange the authorization code for a session."""
        token = await self._token(
            {
                "grant_type": "authorization_code",
                "code": code,
                "redirect_uri": login.redirect_uri,
                "client_id": self._client_id,
                "code_verifier": login.code_verifier,
            },
            refused="Spotify refused the login",
        )
        if not token.refresh_token:
            raise SpotifyApiError("Spotify returned no refresh token for the login")
        now = self._now()
        return SpotifySession(
            access_token=token.access_token,
            refresh_token=token.refresh_token,
            expires_at=now + timedelta(seconds=token.expires_in),
            authorized_at=now,
            client_id=self._client_id,
        )

    async def refresh(self, session: SpotifySession) -> SpotifySession:
        """Return a session with a new access token, and a new refresh token when Spotify sends one.

        Raises `SpotifyAuthRequiredError` when the user must log in again.
        """
        # Spotify binds a refresh token to the app that requested it.
        if session.client_id != self._client_id:
            raise SpotifyAuthRequiredError(
                f"The Spotify login belongs to another client ID; {SPOTIFY_LOGIN_HINT}"
            )
        token = await self._token(
            {
                "grant_type": "refresh_token",
                "refresh_token": session.refresh_token,
                "client_id": self._client_id,
            },
            refused="The Spotify login expired or was revoked",
        )
        log.info("spotify session refreshed")
        return SpotifySession(
            access_token=token.access_token,
            refresh_token=token.refresh_token or session.refresh_token,
            expires_at=self._now() + timedelta(seconds=token.expires_in),
            authorized_at=session.authorized_at,
            client_id=session.client_id,
        )

    async def app_token(self) -> AppToken:
        """Request an app token with the client credentials."""
        if not self._client_secret:
            raise SpotifyAuthRequiredError(f"Spotify has no client secret; {SPOTIFY_SETUP_HINT}")
        basic = base64.b64encode(f"{self._client_id}:{self._client_secret}".encode()).decode()
        token = await self._token(
            {"grant_type": "client_credentials"},
            refused="Spotify refused the app token",
            headers={"Authorization": f"Basic {basic}"},
        )
        return AppToken(token.access_token, self._now() + timedelta(seconds=token.expires_in))

    async def _token(
        self,
        form: Mapping[str, str],
        *,
        refused: str,
        headers: Mapping[str, str] | None = None,
    ) -> TokenResponse:
        response = await self._http.request("POST", TOKEN_URL, data=form, headers=headers)
        if not response.is_success:
            raise _token_error(response, refused)
        try:
            data = response.json()
        except ValueError as error:
            raise SpotifyApiError("Spotify returned invalid JSON for a token request") from error
        return parse_model(TokenResponse, data, "a token request")


class AppTokens:
    """`Credentials` of the app; keeps the token in memory until shortly before it expires."""

    hint = SPOTIFY_SETUP_HINT

    def __init__(self, fetch: Callable[[], Awaitable[AppToken]], *, now: Now = utcnow) -> None:
        self._fetch = fetch
        self._now = now
        self._token: AppToken | None = None
        self._guard = asyncio.Lock()

    async def current(self) -> str:
        """Return the cached token, requesting one when needed."""
        async with self._guard:
            token = self._token
            if token is None or token.expires_at <= self._now() + APP_TOKEN_MARGIN:
                token = self._token = await self._fetch()
            return token.access_token

    async def refresh(self, rejected: str) -> str:
        """Return a token other than `rejected`, requesting it unless another task did."""
        async with self._guard:
            token = self._token
            if token is None or token.access_token == rejected:
                token = self._token = await self._fetch()
            return token.access_token


def _token_error(response: httpx.Response, refused: str) -> SpotifyApiError:
    try:
        code = TokenError.model_validate(response.json()).error
    except ValueError:
        code = ""
    if code == "invalid_grant":
        return SpotifyAuthRequiredError(f"{refused}; {SPOTIFY_LOGIN_HINT}")
    if code in {"invalid_client", "unauthorized_client"}:
        return SpotifyAuthRequiredError(f"Spotify rejected the client; {SPOTIFY_SETUP_HINT}")
    detail = f"HTTP {response.status_code}, {code}" if code else f"HTTP {response.status_code}"
    return SpotifyApiError(f"{refused} ({detail})")
