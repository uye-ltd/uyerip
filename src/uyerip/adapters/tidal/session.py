import asyncio
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Final, Protocol

from uyerip.services.errors import AuthRequiredError
from uyerip.services.models import TidalSession
from uyerip.services.ports import AuthGateway, SessionStore

REFRESH_MARGIN: Final = timedelta(minutes=10)
LOGIN_HINT: Final = "run 'uyerip auth login' or 'uyerip auth import-desktop'"


class InterProcessLock(Protocol):
    """Blocking lock shared with other processes, such as `FileLock`."""

    def acquire(self) -> None:
        """Block until the lock is held."""
        ...

    def release(self) -> None:
        """Release the lock."""
        ...


def _utcnow() -> datetime:
    return datetime.now(UTC)


class TidalSessionManager:
    """Load, refresh, and save the Tidal session; the `Credentials` of `TidalApi`.

    Refreshes when the token expires within `margin` or Tidal rejects it, holding the
    inter-process lock so that two processes never refresh at the same time.
    """

    def __init__(
        self,
        store: SessionStore,
        auth: AuthGateway,
        lock: Callable[[], InterProcessLock],
        *,
        margin: timedelta = REFRESH_MARGIN,
        now: Callable[[], datetime] = _utcnow,
    ) -> None:
        self._store = store
        self._auth = auth
        self._lock = lock
        self._margin = margin
        self._now = now
        self._session: TidalSession | None = None
        self._guard = asyncio.Lock()

    async def current(self) -> TidalSession:
        """Return a session that is not about to expire, refreshing it when possible."""
        async with self._guard:
            session = self._session
            if session is None:
                session = await asyncio.to_thread(self._load)
            if self._needs_refresh(session):
                session = await self._refresh_locked(session)
            self._session = session
            return session

    async def refresh(self, rejected: TidalSession) -> TidalSession:
        """Return a session newer than `rejected`, refreshing it unless another task did."""
        async with self._guard:
            cached = self._session
            if cached is not None and cached.access_token != rejected.access_token:
                return cached
            session = await self._refresh_locked(rejected)
            self._session = session
            return session

    def _needs_refresh(self, session: TidalSession) -> bool:
        # Without a refresh token the session is used until it actually expires.
        margin = self._margin if session.refresh_token else timedelta()
        return session.expires_within(self._now(), margin)

    def _load(self) -> TidalSession:
        session = self._store.load()
        if session is None:
            raise AuthRequiredError(f"Not logged in to Tidal; {LOGIN_HINT}")
        return session

    async def _refresh_locked(self, session: TidalSession) -> TidalSession:
        lock = self._lock()
        await asyncio.to_thread(lock.acquire)
        try:
            # Another process may have refreshed while this one waited for the lock.
            stored = await asyncio.to_thread(self._store.load)
            if stored is not None and stored.access_token != session.access_token:
                session = stored
                if not self._needs_refresh(session):
                    return session

            if not session.refresh_token:
                raise AuthRequiredError(f"The Tidal session expired; {LOGIN_HINT}")

            refreshed = await self._auth.refresh(session)
            await asyncio.to_thread(self._store.save, refreshed)
            return refreshed
        finally:
            lock.release()
