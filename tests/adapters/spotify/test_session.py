import asyncio
import dataclasses
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta

import pytest

from uyerip.adapters.spotify.session import SpotifySessionManager
from uyerip.services.errors import SpotifyAuthRequiredError
from uyerip.services.models import SpotifyLogin, SpotifySession

NOW = datetime(2026, 12, 22, 12, 0, tzinfo=UTC)
FRESH = SpotifySession("access-0", "refresh-0", NOW + timedelta(hours=1), NOW, "client")
EXPIRING = dataclasses.replace(FRESH, expires_at=NOW + timedelta(minutes=4))


class Backend:
    """Session store, lock, and token endpoint that rotates the refresh token."""

    def __init__(self, session: SpotifySession | None) -> None:
        self.session = session
        self.refreshed: list[str] = []
        self.locked = False
        self.refused = False

    def load(self) -> SpotifySession | None:
        return self.session

    def save(self, session: SpotifySession) -> None:
        assert self.locked
        self.session = session

    def clear(self) -> bool:
        raise NotImplementedError

    def start_login(self, redirect_uri: str) -> SpotifyLogin:
        raise NotImplementedError

    async def finish_login(self, login: SpotifyLogin, code: str) -> SpotifySession:
        raise NotImplementedError

    async def refresh(self, session: SpotifySession) -> SpotifySession:
        assert self.locked
        await asyncio.sleep(0)
        self.refreshed.append(session.refresh_token)
        if self.refused:
            raise SpotifyAuthRequiredError("login expired")
        number = len(self.refreshed)
        return dataclasses.replace(
            session,
            access_token=f"access-{number}",
            refresh_token=f"refresh-{number}",
            expires_at=NOW + timedelta(hours=1),
        )

    @asynccontextmanager
    async def lock(self) -> AsyncIterator[None]:
        self.locked = True
        try:
            yield
        finally:
            self.locked = False


def manager(backend: Backend) -> SpotifySessionManager:
    return SpotifySessionManager(backend, backend, backend.lock, now=lambda: NOW)


async def test_fresh_session_is_not_refreshed() -> None:
    backend = Backend(FRESH)

    assert await manager(backend).current() == "access-0"
    assert backend.refreshed == []


async def test_missing_session_requires_login() -> None:
    with pytest.raises(SpotifyAuthRequiredError, match="run 'uyerip spotify login'"):
        await manager(Backend(None)).current()


async def test_rotated_refresh_token_is_saved_and_used() -> None:
    backend = Backend(EXPIRING)
    sessions = manager(backend)

    assert await sessions.current() == "access-1"
    assert backend.session is not None
    assert backend.session.refresh_token == "refresh-1"
    assert await sessions.refresh("access-1") == "access-2"
    assert backend.refreshed == ["refresh-0", "refresh-1"]


async def test_concurrent_rejections_refresh_once() -> None:
    backend = Backend(FRESH)
    sessions = manager(backend)
    token = await sessions.current()

    tokens = await asyncio.gather(*(sessions.refresh(token) for _ in range(5)))

    assert set(tokens) == {"access-1"}
    assert len(backend.refreshed) == 1


async def test_session_of_another_process_is_reused() -> None:
    backend = Backend(FRESH)
    sessions = manager(backend)
    await sessions.current()
    backend.session = dataclasses.replace(FRESH, access_token="from-other-process")

    assert await sessions.refresh("access-0") == "from-other-process"
    assert backend.refreshed == []


async def test_logout_during_a_run_is_not_undone() -> None:
    backend = Backend(FRESH)
    sessions = manager(backend)
    await sessions.current()
    backend.session = None

    with pytest.raises(SpotifyAuthRequiredError, match="Not logged in"):
        await sessions.refresh("access-0")
    assert backend.session is None


async def test_refused_login_is_requested_once_until_a_new_login() -> None:
    backend = Backend(EXPIRING)
    backend.refused = True
    sessions = manager(backend)

    for _ in range(3):
        with pytest.raises(SpotifyAuthRequiredError, match="login expired"):
            await sessions.current()
    assert len(backend.refreshed) == 1

    backend.session = dataclasses.replace(FRESH, access_token="new-login")
    assert await sessions.current() == "new-login"
