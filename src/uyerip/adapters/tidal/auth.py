import base64
from collections.abc import Mapping
from datetime import UTC, datetime, timedelta
from typing import Final

import httpx
from pydantic import BaseModel

from uyerip.adapters.tidal.http import API_URL, AUTH_URL, Now, TidalHttp, parse_error
from uyerip.adapters.tidal.schemas import (
    DeviceAuthorization,
    SessionModel,
    TokenError,
    TokenResponse,
)
from uyerip.services.errors import AuthRequiredError, TidalApiError
from uyerip.services.models import DeviceLogin, TidalSession
from uyerip.utils.log import get_logger

# Device-flow client credentials from tiddl, which Tidal allows to stream LOSSLESS as BTS;
# settings can override them.
CLIENT_ID: Final = base64.b64decode("NE4zbjZRMXg5NUxMNUs3cA==").decode("iso-8859-1")
CLIENT_SECRET: Final = base64.b64decode(
    "b0tPWGZKVzM3MWNYNnhhWjBQeWhnR05CZE5MbEJaZDRBS0tZb3VnTWppaz0="
).decode("iso-8859-1")

SCOPE: Final = "r_usr+w_usr+w_sub"
DEVICE_GRANT: Final = "urn:ietf:params:oauth:grant-type:device_code"

# HTTP 400 with this sub-status while polling means the user has not approved yet.
_PENDING_SUB_STATUS: Final = 1002

log = get_logger()


def _utcnow() -> datetime:
    return datetime.now(UTC)


def _parse[M: BaseModel](model: type[M], response: httpx.Response, what: str) -> M:
    try:
        return model.model_validate(response.json())
    except ValueError as error:
        raise TidalApiError(f"Unexpected Tidal response for {what}") from error


class TidalAuth:
    """`AuthGateway` for the Tidal OAuth device flow and refresh grant."""

    def __init__(
        self,
        http: TidalHttp,
        *,
        client_id: str | None = None,
        client_secret: str | None = None,
        now: Now = _utcnow,
    ) -> None:
        self._http = http
        self._client_id = client_id or CLIENT_ID
        self._client_secret = client_secret or CLIENT_SECRET
        self._now = now

    async def start_device_login(self) -> DeviceLogin:
        """Start a device-code login."""
        response = await self._post(
            "device_authorization",
            {"client_id": self._client_id, "scope": SCOPE},
            with_secret=False,
        )
        if response.is_error:
            raise TidalApiError(f"Tidal refused the device login (HTTP {response.status_code})")
        device = _parse(DeviceAuthorization, response, "device authorization")
        url = device.verification_uri_complete or device.verification_uri
        if "://" not in url:
            url = f"https://{url}"
        return DeviceLogin(
            verification_url=url,
            user_code=device.user_code,
            device_code=device.device_code,
            interval=device.interval,
            expires_at=self._now() + timedelta(seconds=device.expires_in),
        )

    async def poll_device_login(self, login: DeviceLogin) -> TidalSession | None:
        """Return the session once the user approved, or None while pending."""
        response = await self._post(
            "token",
            {
                "client_id": self._client_id,
                "device_code": login.device_code,
                "grant_type": DEVICE_GRANT,
                "scope": SCOPE,
            },
        )
        if response.status_code == httpx.codes.BAD_REQUEST:
            error = _token_error(response)
            if error.sub_status == _PENDING_SUB_STATUS and self._now() < login.expires_at:
                return None
            raise AuthRequiredError("The device login expired or was denied; start it again")
        if response.is_error:
            raise TidalApiError(f"Tidal refused the device login (HTTP {response.status_code})")

        token = _parse(TokenResponse, response, "device login")
        return await self._session(token, refresh_token=None, client_id=self._client_id)

    async def refresh(self, session: TidalSession) -> TidalSession:
        """Return a session with a new access token; raises `AuthRequiredError` when refused."""
        if not session.refresh_token:
            raise AuthRequiredError(
                "The session has no refresh token; run 'uyerip auth login' "
                "or 'uyerip auth import-desktop'"
            )
        client_id = session.client_id or self._client_id
        response = await self._post(
            "token",
            {
                "client_id": client_id,
                "refresh_token": session.refresh_token,
                "grant_type": "refresh_token",
                "scope": SCOPE,
            },
            with_secret=client_id == self._client_id,
        )
        if response.status_code in {
            httpx.codes.BAD_REQUEST,
            httpx.codes.UNAUTHORIZED,
            httpx.codes.FORBIDDEN,
        }:
            raise AuthRequiredError("Tidal refused the refresh token; run 'uyerip auth login'")
        if response.is_error:
            raise TidalApiError(f"Tidal token refresh failed (HTTP {response.status_code})")

        token = _parse(TokenResponse, response, "token refresh")
        log.info("tidal session refreshed", user_id=session.user_id)
        return await self._session(
            token,
            refresh_token=session.refresh_token,
            client_id=session.client_id,
            previous=session,
        )

    async def complete_session(self, session: TidalSession) -> TidalSession:
        """Fill the user ID and country code from `sessions`, which also checks the token."""
        response = await self._http.request(
            "GET",
            f"{API_URL}/sessions",
            headers={"Authorization": f"Bearer {session.access_token}"},
        )
        if response.status_code == httpx.codes.UNAUTHORIZED:
            raise AuthRequiredError("Tidal rejected the access token; log in again")
        if response.is_error:
            detail = parse_error(response).user_message or response.reason_phrase
            raise TidalApiError(
                f"Tidal session check failed (HTTP {response.status_code}): {detail}"
            )
        info = _parse(SessionModel, response, "sessions")
        return TidalSession(
            access_token=session.access_token,
            refresh_token=session.refresh_token,
            expires_at=session.expires_at,
            user_id=str(info.user_id),
            country_code=info.country_code,
            client_id=session.client_id,
        )

    async def _session(
        self,
        token: TokenResponse,
        *,
        refresh_token: str | None,
        client_id: str | None,
        previous: TidalSession | None = None,
    ) -> TidalSession:
        if token.user is not None:
            user_id, country_code = str(token.user.user_id), token.user.country_code
        elif previous is not None:
            user_id, country_code = previous.user_id, previous.country_code
        else:
            user_id, country_code = "", ""
        session = TidalSession(
            access_token=token.access_token,
            refresh_token=token.refresh_token or refresh_token,
            expires_at=self._now() + timedelta(seconds=token.expires_in),
            user_id=user_id,
            country_code=country_code,
            client_id=client_id,
        )
        if not user_id:
            return await self.complete_session(session)
        return session

    async def _post(
        self,
        endpoint: str,
        data: Mapping[str, str],
        *,
        with_secret: bool = True,
    ) -> httpx.Response:
        # CloudFront in front of auth.tidal.com answers 403 to any Basic Authorization
        # header on /token, so the client secret goes in the form body instead.
        form = dict(data)
        if with_secret:
            form["client_secret"] = self._client_secret
        return await self._http.request("POST", f"{AUTH_URL}/{endpoint}", data=form)


def _token_error(response: httpx.Response) -> TokenError:
    try:
        return TokenError.model_validate(response.json())
    except ValueError:
        return TokenError()
