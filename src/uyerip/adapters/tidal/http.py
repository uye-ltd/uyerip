import asyncio
import random
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from typing import Final, Protocol

import httpx

from uyerip.adapters.tidal.limiter import Sleep, TokenBucket
from uyerip.adapters.tidal.schemas import ApiError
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
AUTH_URL: Final = "https://auth.tidal.com/v1/oauth2"

RETRY_STATUSES: Final = frozenset({429, 500, 502, 503, 504})

# Tidal reports token problems on 401 with sub-statuses 11000-11999.
_TOKEN_SUB_STATUSES: Final = range(11000, 12000)

# 401 with this sub-status means "asset is not ready for playback", not a token problem.
_ASSET_NOT_READY: Final = 4005

type Params = Mapping[str, str | int]
type Now = Callable[[], datetime]

log = get_logger()


def build_client(*, connect_timeout: float, read_timeout: float) -> httpx.AsyncClient:
    """Create the shared HTTP client with connect and read timeouts."""
    timeout = httpx.Timeout(read_timeout, connect=connect_timeout)
    return httpx.AsyncClient(timeout=timeout, follow_redirects=True)


def utcnow() -> datetime:
    """Return the current UTC time; the default clock of the Tidal adapters."""
    return datetime.now(UTC)


@dataclass(frozen=True, slots=True)
class RetryPolicy:
    """Retry limits and the injectable sleep, jitter, and clock."""

    max_retries: int = 5
    base_delay: float = 1.0
    max_delay: float = 60.0
    sleep: Sleep = asyncio.sleep
    jitter: Callable[[], float] = random.random
    now: Now = utcnow

    def delay(self, attempt: int) -> float:
        """Exponential delay for a zero-based attempt, capped, with jitter of a factor 0.5 to 1."""
        delay = min(self.max_delay, self.base_delay * 2.0**attempt)
        return delay * (0.5 + self.jitter() / 2)


class TidalHttp:
    """Send requests with rate limiting and retries on 429, 5xx, and network errors."""

    def __init__(
        self,
        client: httpx.AsyncClient,
        *,
        retry: RetryPolicy | None = None,
        limiter: TokenBucket | None = None,
    ) -> None:
        self.client = client
        self._retry = retry or RetryPolicy()
        self._limiter = limiter

    async def request(
        self,
        method: str,
        url: str,
        *,
        params: Params | None = None,
        data: Mapping[str, str] | None = None,
        headers: Mapping[str, str] | None = None,
    ) -> httpx.Response:
        """Return the response; raises `TidalApiError` once retries are exhausted."""
        attempt = 0
        while True:
            if self._limiter is not None:
                await self._limiter.acquire()
            try:
                response = await self.client.request(
                    method, url, params=params, data=data, headers=headers
                )
            except httpx.TransportError as error:
                if attempt >= self._retry.max_retries:
                    raise TidalApiError(f"Network error from Tidal: {error!r}") from error
                delay = self._retry.delay(attempt)
                log.warning(
                    "tidal request failed, retrying",
                    method=method,
                    url=url,
                    error=type(error).__name__,
                    attempt=attempt + 1,
                    delay=round(delay, 2),
                )
            else:
                if response.status_code not in RETRY_STATUSES:
                    return response
                if attempt >= self._retry.max_retries:
                    raise TidalApiError(
                        f"Tidal returned HTTP {response.status_code} after {attempt + 1} attempts"
                    )
                delay = self._retry_after(response) or self._retry.delay(attempt)
                log.warning(
                    "tidal request throttled or failed, retrying",
                    method=method,
                    url=url,
                    status=response.status_code,
                    attempt=attempt + 1,
                    delay=round(delay, 2),
                )
            await self._retry.sleep(delay)
            attempt += 1

    def _retry_after(self, response: httpx.Response) -> float | None:
        value = response.headers.get("Retry-After")
        if value is None:
            return None
        try:
            seconds = float(value)
        except ValueError:
            try:
                moment = parsedate_to_datetime(value)
            except TypeError, ValueError:
                return None
            seconds = (moment - self._retry.now()).total_seconds()
        # A past date or non-positive delay falls back to the computed backoff.
        return min(self._retry.max_delay, seconds) if seconds > 0 else None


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
    detail = error.user_message or response.reason_phrase
    if error.sub_status is not None:
        detail = f"{detail} (subStatus {error.sub_status})"
    if status == httpx.codes.NOT_FOUND:
        raise NotFoundError(f"Not found on Tidal: {path}")
    if status == httpx.codes.UNAUTHORIZED and error.sub_status == _ASSET_NOT_READY:
        raise AssetNotReadyError(f"Not streamable: {detail}")
    raise TidalApiError(f"Tidal returned HTTP {status} for {path}: {detail}")
