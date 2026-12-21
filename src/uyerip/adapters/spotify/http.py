from dataclasses import replace
from typing import Final, Protocol

import httpx

from uyerip.adapters.http import Limiter, Params, RetryingHttp
from uyerip.adapters.spotify.schemas import ApiError
from uyerip.adapters.transfer import RetryPolicy
from uyerip.services.errors import NotFoundError, SpotifyApiError, SpotifyAuthRequiredError
from uyerip.utils.log import get_logger

API_HOST: Final = "api.spotify.com"
API_URL: Final = f"https://{API_HOST}/v1"

log = get_logger()


class SpotifyHttp(RetryingHttp):
    """`RetryingHttp` for Spotify; raises `SpotifyApiError`.

    A `Retry-After` above the maximum delay, which Spotify sends for hours at a time, fails at once.
    """

    def __init__(
        self,
        client: httpx.AsyncClient,
        *,
        retry: RetryPolicy | None = None,
        limiter: Limiter | None = None,
    ) -> None:
        policy = replace(retry or RetryPolicy(), fail_on_long_retry_after=True)
        super().__init__(
            client,
            service="Spotify",
            error=SpotifyApiError,
            retry=policy,
            limiter=limiter,
        )


class Credentials(Protocol):
    """Source of the access token for Web API requests."""

    @property
    def hint(self) -> str:
        """What the user can do when Spotify rejects the token."""
        ...

    async def current(self) -> str:
        """Return a usable token; raises `SpotifyAuthRequiredError` when there is none."""
        ...

    async def refresh(self, rejected: str) -> str:
        """Return a token newer than `rejected`, which Spotify refused with HTTP 401."""
        ...


class SpotifyApi:
    """Authenticated requests to the Spotify Web API with one token refresh on 401."""

    def __init__(self, http: SpotifyHttp, credentials: Credentials) -> None:
        self._http = http
        self._credentials = credentials

    async def get(self, path: str, params: Params | None = None) -> object:
        """Return the decoded JSON of `request(path)`; raises on an error status."""
        return self.read(await self.request(path, params), path)

    async def request(self, path: str, params: Params | None = None) -> httpx.Response:
        """Send `GET {API_URL}/{path}`, or a paging URL given in full.

        Raises `SpotifyApiError` for a URL outside the Web API, because the request has the token.
        """
        url = _checked_url(path) if "://" in path else f"{API_URL}/{path}"
        token = await self._credentials.current()
        response = await self._send(url, params, token)
        if response.status_code == httpx.codes.UNAUTHORIZED:
            log.info("spotify token rejected, refreshing", path=path)
            token = await self._credentials.refresh(token)
            response = await self._send(url, params, token)
        return response

    def read(self, response: httpx.Response, what: str) -> object:
        """Return the decoded JSON of a response; raises on an error status."""
        status = response.status_code
        if status == httpx.codes.NOT_FOUND:
            raise NotFoundError(f"Not found on Spotify: {what}")
        if status == httpx.codes.UNAUTHORIZED:
            raise SpotifyAuthRequiredError(
                f"Spotify rejected the access token; {self._credentials.hint}"
            )
        if not response.is_success:
            detail = _error_message(response) or response.reason_phrase
            raise SpotifyApiError(f"Spotify returned HTTP {status} for {what}: {detail}")
        try:
            return response.json()
        except ValueError as error:
            raise SpotifyApiError(f"Spotify returned invalid JSON for {what}") from error

    async def _send(self, url: str, params: Params | None, token: str) -> httpx.Response:
        headers = {"Authorization": f"Bearer {token}"}
        return await self._http.request("GET", url, params=params, headers=headers)


def _checked_url(text: str) -> str:
    try:
        url = httpx.URL(text)
    except httpx.InvalidURL as error:
        raise SpotifyApiError("Spotify returned an invalid paging URL") from error
    if (url.scheme, url.host, url.port, url.userinfo) != ("https", API_HOST, None, b""):
        raise SpotifyApiError(f"Spotify returned a paging URL outside {API_HOST}")
    return str(url)


def _error_message(response: httpx.Response) -> str | None:
    try:
        return ApiError.model_validate(response.json()).error.message
    except ValueError:
        return None
