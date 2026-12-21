import asyncio
from collections.abc import Callable
from contextlib import AbstractAsyncContextManager
from datetime import timedelta
from typing import Final

from uyerip.adapters.files import run_file_mutation
from uyerip.adapters.transfer import Now, utcnow
from uyerip.services.errors import SPOTIFY_LOGIN_HINT, SpotifyAuthRequiredError
from uyerip.services.models import SpotifySession
from uyerip.services.ports import SessionStore, SpotifyAuthGateway

REFRESH_MARGIN: Final = timedelta(minutes=5)


class SpotifySessionManager:
    """`Credentials` of the logged-in user: load, refresh, and save the Spotify session.

    Refreshes when the token expires within `margin` or Spotify rejects it, holding the
    inter-process lock so that two processes never use the same refresh token.
    """

    hint = SPOTIFY_LOGIN_HINT

    def __init__(
        self,
        store: SessionStore[SpotifySession],
        auth: SpotifyAuthGateway,
        lock: Callable[[], AbstractAsyncContextManager[None]],
        *,
        margin: timedelta = REFRESH_MARGIN,
        now: Now = utcnow,
    ) -> None:
        self._store = store
        self._auth = auth
        self._lock = lock
        self._margin = margin
        self._now = now
        self._session: SpotifySession | None = None
        self._refused: tuple[SpotifySession, str] | None = None
        self._guard = asyncio.Lock()

    async def current(self) -> str:
        """Return an access token that is not about to expire, refreshing it when needed."""
        async with self._guard:
            session = self._session or await self._load()
            if session.expires_within(self._now(), self._margin):
                session = await self._refresh_locked(session.access_token)
            self._session = session
            return session.access_token

    async def refresh(self, rejected: str) -> str:
        """Return a token newer than `rejected`, refreshing it unless another task did."""
        async with self._guard:
            session = self._session
            if session is None or session.access_token == rejected:
                session = self._session = await self._refresh_locked(rejected)
            return session.access_token

    async def _load(self) -> SpotifySession:
        session = await asyncio.to_thread(self._store.load)
        if session is None:
            raise SpotifyAuthRequiredError(f"Not logged in to Spotify; {SPOTIFY_LOGIN_HINT}")
        return session

    async def _refresh_locked(self, stale: str) -> SpotifySession:
        async with self._lock():
            # Another process may have refreshed, logged in, or logged out in the meantime.
            session = await self._load()
            fresh = not session.expires_within(self._now(), self._margin)
            if session.access_token != stale and fresh:
                return session

            # Spotify's refusal is final for a login, so it is not requested for every item.
            if self._refused is not None and self._refused[0] == session:
                raise SpotifyAuthRequiredError(self._refused[1])
            try:
                refreshed = await self._auth.refresh(session)
            except SpotifyAuthRequiredError as error:
                self._refused = (session, str(error))
                raise
            await run_file_mutation(self._store.save, refreshed)
            return refreshed
