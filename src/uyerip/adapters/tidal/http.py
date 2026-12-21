from typing import Final, Protocol

import httpx

from uyerip.adapters.http import Params, RetryingHttp
from uyerip.adapters.tidal.limiter import TokenBucket
from uyerip.adapters.tidal.schemas import ApiError
from uyerip.adapters.transfer import RetryPolicy
from uyerip.services.errors import (
    LOGIN_HINT,
    AssetNotReadyError,
    AuthRequiredError,
    NotFoundError,
    TidalApiError,
)
from uyerip.services.models import TidalSession
from uyerip.utils.log import get_logger

API_URL: Final = "https://api.tidal.com/v1"
OPEN_API_URL: Final = "https://openapi.tidal.com/v2"
AUTH_URL: Final = "https://auth.tidal.com/v1/oauth2"

# Tidal reports token problems on 401 with sub-statuses 11000-11999.
_TOKEN_SUB_STATUSES: Final = range(11000, 12000)

# 401 with this sub-status means "asset is not ready for playback", not a token problem.
_ASSET_NOT_READY: Final = 4005

log = get_logger()


def build_client(*, connect_timeout: float, read_timeout: float) -> httpx.AsyncClient:
    """Create the shared HTTP client with connect and read timeouts."""
    timeout = httpx.Timeout(read_timeout, connect=connect_timeout)
    return httpx.AsyncClient(timeout=timeout, follow_redirects=True)


class TidalHttp(RetryingHttp):
    """`RetryingHttp` for Tidal; raises `TidalApiError`."""

    def __init__(
        self,
        client: httpx.AsyncClient,
        *,
        retry: RetryPolicy | None = None,
        limiter: TokenBucket | None = None,
    ) -> None:
        super().__init__(client, service="Tidal", error=TidalApiError, retry=retry, limiter=limiter)


class Credentials(Protocol):
    """Source of the current Tidal session for authenticated requests."""

    async def current(self) -> TidalSession:
        """Return a usable session; raises `AuthRequiredError` when there is none."""
        ...

    async def refresh(self, rejected: TidalSession) -> TidalSession:
        """Return a session newer than `rejected`, which Tidal refused with HTTP 401."""
        ...


class TidalApi:
    """Authenticated JSON requests to the Tidal API with `countryCode` and refresh on 401."""

    def __init__(
        self,
        http: TidalHttp,
        credentials: Credentials,
        *,
        country_code: str | None = None,
        base_url: str = API_URL,
    ) -> None:
        self._http = http
        self._credentials = credentials
        self._country_code = country_code
        self._base_url = base_url.rstrip("/")

    async def session(self) -> TidalSession:
        """Return the current session, such as for the user ID."""
        return await self._credentials.current()

    async def get(self, path: str, params: Params | None = None) -> object:
        """Return the decoded JSON of `GET {base}/{path}`."""
        session = await self._credentials.current()
        response = await self._send(path, params, session)
        if response.status_code == httpx.codes.UNAUTHORIZED and _is_token_error(response):
            log.info("tidal token rejected, refreshing", path=path)
            session = await self._credentials.refresh(session)
            response = await self._send(path, params, session)
            if response.status_code == httpx.codes.UNAUTHORIZED and _is_token_error(response):
                raise AuthRequiredError(f"Tidal rejected the session; {LOGIN_HINT}")
        _raise_for_status(response, path)
        try:
            return response.json()
        except ValueError as error:
            raise TidalApiError(f"Tidal returned invalid JSON for {path}") from error

    async def _send(
        self,
        path: str,
        params: Params | None,
        session: TidalSession,
    ) -> httpx.Response:
        query: dict[str, str | int] = dict(params or {})
        query["countryCode"] = self._country_code or session.country_code
        response = await self._http.request(
            "GET",
            f"{self._base_url}/{path}",
            params=query,
            headers={"Authorization": f"Bearer {session.access_token}"},
        )
        log.debug("tidal request", path=path, status=response.status_code)
        return response


def parse_error(response: httpx.Response) -> ApiError:
    """Read Tidal's error body; an unreadable body gives an empty error."""
    try:
        return ApiError.model_validate(response.json())
    except ValueError:
        return ApiError()


def _is_token_error(response: httpx.Response) -> bool:
    sub_status = parse_error(response).sub_status
    return sub_status is None or sub_status in _TOKEN_SUB_STATUSES


def _raise_for_status(response: httpx.Response, path: str) -> None:
    status = response.status_code
    if status < httpx.codes.BAD_REQUEST:
        return

    error = parse_error(response)
    detail = error.user_message or error.error_details or response.reason_phrase
    if error.sub_status is not None:
        detail = f"{detail} (subStatus {error.sub_status})"
    if status == httpx.codes.NOT_FOUND:
        raise NotFoundError(f"Not found on Tidal: {path}")
    if status == httpx.codes.UNAUTHORIZED and error.sub_status == _ASSET_NOT_READY:
        raise AssetNotReadyError(f"Not streamable: {detail}")
    raise TidalApiError(f"Tidal returned HTTP {status} for {path}: {detail}")
