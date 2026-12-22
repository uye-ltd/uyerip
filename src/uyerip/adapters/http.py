from collections.abc import Mapping
from email.utils import parsedate_to_datetime
from typing import Final, Protocol

import httpx

from uyerip.adapters.transfer import RetryPolicy
from uyerip.services.errors import ServiceError
from uyerip.utils.log import get_logger

RETRY_STATUSES: Final = frozenset({429, 500, 502, 503, 504})

type Params = Mapping[str, str | int]

log = get_logger()


class Limiter(Protocol):
    """Rate limiter awaited before each attempt."""

    async def acquire(self) -> None:
        """Wait until a request may be sent."""
        ...


class RetryingHttp:
    """Send requests with rate limiting and retries on 429, 5xx, and network errors.

    `service` names the remote service in messages and log events, and `error` is raised on
    failure.
    """

    def __init__(
        self,
        client: httpx.AsyncClient,
        *,
        service: str,
        error: type[ServiceError],
        retry: RetryPolicy | None = None,
        limiter: Limiter | None = None,
    ) -> None:
        self.client = client
        self._service = service
        self._network_event = f"{service.lower()} request failed, retrying"
        self._status_event = f"{service.lower()} request throttled or failed, retrying"
        self._error = error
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
        """Return the response; raises the service's error once retries are exhausted."""
        attempt = 0
        while True:
            if self._limiter is not None:
                await self._limiter.acquire()
            try:
                response = await self.client.request(
                    method, url, params=params, data=data, headers=headers
                )
            except httpx.RequestError as error:
                # A redirect loop fails the same way every time.
                permanent = isinstance(error, httpx.TooManyRedirects)
                if permanent or attempt >= self._retry.max_retries:
                    raise self._error(f"Network error from {self._service}: {error!r}") from error
                delay = self._retry.delay(attempt)
                log.warning(
                    self._network_event,
                    method=method,
                    url=url,
                    error=type(error).__name__,
                    attempt=attempt + 1,
                    delay=round(delay, 2),
                )
            else:
                if response.status_code not in RETRY_STATUSES:
                    return response
                delay = self._status_delay(response, attempt)
                log.warning(
                    self._status_event,
                    method=method,
                    url=url,
                    status=response.status_code,
                    attempt=attempt + 1,
                    delay=round(delay, 2),
                )
            await self._retry.sleep(delay)
            attempt += 1

    def _status_delay(self, response: httpx.Response, attempt: int) -> float:
        """Delay before retrying a failed response; raises when it is not to be retried."""
        failure = f"{self._service} returned HTTP {response.status_code}"
        retry_after = self._retry_after(response)
        if (
            self._retry.fail_on_long_retry_after
            and retry_after is not None
            and retry_after > self._retry.max_delay
        ):
            raise self._error(f"{failure} and asks to retry after {retry_after:.0f} s")
        if attempt >= self._retry.max_retries:
            raise self._error(f"{failure} after {attempt + 1} attempts")
        if retry_after is None:
            return self._retry.delay(attempt)
        return min(self._retry.max_delay, retry_after)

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
        return seconds if seconds > 0 else None
