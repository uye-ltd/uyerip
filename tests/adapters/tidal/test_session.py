import asyncio
import dataclasses
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta

import pytest

from uyerip.adapters.tidal.session import TidalSessionManager
from uyerip.services.errors import AuthRequiredError
from uyerip.services.models import DeviceLogin, TidalSession

NOW = datetime(2026, 12, 18, 12, 0, tzinfo=UTC)
FRESH = TidalSession(
    access_token="access-0",
    refresh_token="refresh",
    expires_at=NOW + timedelta(days=1),
    user_id="1001",
    country_code="US",
)


class MemoryStore:
    def __init__(self, session: TidalSession | None) -> None:
        self.session = session
        self.saved: list[TidalSession] = []

    def load(self) -> TidalSession | None:
        return self.session

    def save(self, session: TidalSession) -> None:
        self.session = session
        self.saved.append(session)

    def clear(self) -> bool:
        existed = self.session is not None
        self.session = None
        return existed


class CountingAuth:
    def __init__(self) -> None:
        self.refreshed: list[str] = []

    async def start_device_login(self) -> DeviceLogin:
        raise NotImplementedError

    async def poll_device_login(self, login: DeviceLogin) -> TidalSession | None:
        raise NotImplementedError

    async def refresh(self, session: TidalSession) -> TidalSession:
        await asyncio.sleep(0)
        self.refreshed.append(session.access_token)
        return dataclasses.replace(
            session,
            access_token=f"access-{len(self.refreshed)}",
            expires_at=NOW + timedelta(days=7),
        )


class RecordingLock:
    def __init__(self) -> None:
        self.events: list[str] = []

    @asynccontextmanager
    async def hold(self) -> AsyncIterator[None]:
        self.events.append("acquire")
        try:
            yield
        finally:
            self.events.append("release")


def manager(store: MemoryStore, auth: CountingAuth, lock: RecordingLock) -> TidalSessionManager:
    return TidalSessionManager(store, auth, lock.hold, now=lambda: NOW)


async def test_fresh_session_is_loaded_once() -> None:
    store, auth, lock = MemoryStore(FRESH), CountingAuth(), RecordingLock()
    sessions = manager(store, auth, lock)

    assert await sessions.current() == FRESH
    store.session = None
    assert await sessions.current() == FRESH
    assert auth.refreshed == []
    assert lock.events == []


async def test_missing_session_requires_login() -> None:
    with pytest.raises(AuthRequiredError, match="Not logged in"):
        await manager(MemoryStore(None), CountingAuth(), RecordingLock()).current()


async def test_expiring_session_is_refreshed_under_lock_and_saved() -> None:
    expiring = dataclasses.replace(FRESH, expires_at=NOW + timedelta(minutes=5))
    store, auth, lock = MemoryStore(expiring), CountingAuth(), RecordingLock()

    session = await manager(store, auth, lock).current()

    assert session.access_token == "access-1"
    assert store.saved == [session]
    assert lock.events == ["acquire", "release"]


async def test_session_refreshed_by_another_process_is_reused() -> None:
    expiring = dataclasses.replace(FRESH, expires_at=NOW + timedelta(minutes=5))
    store, auth, lock = MemoryStore(expiring), CountingAuth(), RecordingLock()
    sessions = manager(store, auth, lock)
    await sessions.current()
    other = dataclasses.replace(FRESH, access_token="from-other-process")
    store.session = other

    assert await sessions.refresh(dataclasses.replace(FRESH, access_token="access-1")) == other
    assert auth.refreshed == ["access-0"]


async def test_concurrent_401s_refresh_once() -> None:
    store, auth, lock = MemoryStore(FRESH), CountingAuth(), RecordingLock()
    sessions = manager(store, auth, lock)
    rejected = await sessions.current()

    results = await asyncio.gather(*(sessions.refresh(rejected) for _ in range(5)))

    assert {session.access_token for session in results} == {"access-1"}
    assert auth.refreshed == ["access-0"]


async def test_without_refresh_token_used_until_expiry() -> None:
    desktop = dataclasses.replace(FRESH, refresh_token=None, expires_at=NOW + timedelta(minutes=1))
    store, auth, lock = MemoryStore(desktop), CountingAuth(), RecordingLock()
    sessions = manager(store, auth, lock)

    assert await sessions.current() == desktop
    with pytest.raises(AuthRequiredError, match="session expired; run 'uyerip auth login'"):
        await sessions.refresh(desktop)
    assert lock.events == ["acquire", "release"]


async def test_expired_without_refresh_token_requires_login() -> None:
    expired = dataclasses.replace(FRESH, refresh_token=None, expires_at=NOW)

    with pytest.raises(AuthRequiredError, match="session expired"):
        await manager(MemoryStore(expired), CountingAuth(), RecordingLock()).current()


async def test_stale_stored_session_is_refreshed() -> None:
    expiring = dataclasses.replace(FRESH, expires_at=NOW + timedelta(minutes=5))
    store, auth, lock = MemoryStore(expiring), CountingAuth(), RecordingLock()
    sessions = manager(store, auth, lock)
    await sessions.current()
    store.session = dataclasses.replace(expiring, access_token="other-but-expiring")

    session = await sessions.refresh(dataclasses.replace(FRESH, access_token="access-1"))

    assert session.access_token == "access-2"
    assert auth.refreshed == ["access-0", "other-but-expiring"]


async def test_refresh_does_not_restore_a_session_removed_by_logout() -> None:
    store, auth, lock = MemoryStore(FRESH), CountingAuth(), RecordingLock()
    sessions = manager(store, auth, lock)
    rejected = await sessions.current()
    store.clear()

    with pytest.raises(AuthRequiredError, match="Not logged in"):
        await sessions.refresh(rejected)

    assert auth.refreshed == []
    assert store.saved == []
    assert store.session is None
