import asyncio
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from dataclasses import replace
from datetime import timedelta

import pytest

from tests.services.fakes import NOW, EventToken, FakeClock
from uyerip.services.auth import (
    AuthStatus,
    SpotifyAuthStatus,
    import_desktop,
    logout,
    spotify_login,
    spotify_status,
    start_login,
    status,
    wait_for_login,
)
from uyerip.services.errors import AuthRequiredError, RunCancelledError, SpotifyAuthRequiredError
from uyerip.services.models import DeviceLogin, SpotifyLogin, SpotifySession, TidalSession

SESSION = TidalSession("access", "refresh", NOW + timedelta(hours=1), "42", "US")
LOGIN = DeviceLogin(
    "https://link.tidal.com/ABCDE", "ABCDE", "device", 0, NOW + timedelta(minutes=5)
)


class MemoryStore:
    def __init__(self, session: TidalSession | None = None) -> None:
        self.session = session

    def load(self) -> TidalSession | None:
        return self.session

    def save(self, session: TidalSession) -> None:
        self.session = session

    def clear(self) -> bool:
        existed = self.session is not None
        self.session = None
        return existed

    async def save_locked(self, session: TidalSession) -> None:
        self.save(session)

    async def clear_locked(self) -> bool:
        return self.clear()


class Renewal:
    def __init__(self, refreshed: TidalSession | None = None) -> None:
        self.refreshed = refreshed
        self.calls: list[tuple[str, TidalSession]] = []

    async def refresh(self, session: TidalSession) -> TidalSession:
        self.calls.append(("refresh", session))
        assert self.refreshed is not None, "a valid session must not be refreshed"
        return self.refreshed

    async def complete_session(self, session: TidalSession) -> TidalSession:
        self.calls.append(("complete", session))
        return SESSION


class PollingAuth:
    def __init__(self, pending: int) -> None:
        self.pending = pending
        self.polls = 0

    async def start_device_login(self) -> DeviceLogin:
        return LOGIN

    async def poll_device_login(self, login: DeviceLogin) -> TidalSession | None:
        self.polls += 1
        await asyncio.sleep(0)
        return None if self.polls <= self.pending else SESSION

    async def refresh(self, session: TidalSession) -> TidalSession:
        return session


async def test_login_polls_until_approved() -> None:
    auth = PollingAuth(pending=2)
    store = MemoryStore()

    login = await start_login(auth)
    session = await wait_for_login(auth, login, store.save_locked, FakeClock(), EventToken())

    assert (session, store.session, auth.polls) == (SESSION, SESSION, 3)


async def test_login_expires() -> None:
    expired = DeviceLogin("u", "c", "d", 0, NOW)

    with pytest.raises(AuthRequiredError, match="expired"):
        await wait_for_login(
            PollingAuth(9), expired, MemoryStore().save_locked, FakeClock(), EventToken()
        )


async def test_login_cancelled() -> None:
    token = EventToken()
    waiting = DeviceLogin("u", "c", "d", 60, NOW + timedelta(minutes=5))
    asyncio.get_running_loop().call_later(0.01, token.cancel)

    with pytest.raises(RunCancelledError):
        await wait_for_login(PollingAuth(9), waiting, MemoryStore().save_locked, FakeClock(), token)


async def test_import_desktop_completes_and_saves() -> None:
    store = MemoryStore()
    renewal = Renewal()
    partial = TidalSession("desktop", None, NOW + timedelta(hours=1), "", "")

    async def load() -> TidalSession:
        return partial

    imported = await import_desktop(
        load, renewal, store.save_locked, FakeClock(), margin=timedelta(minutes=10)
    )

    assert renewal.calls == [("complete", partial)]
    assert (imported, store.session) == (SESSION, SESSION)


@pytest.mark.parametrize("lifetime", [timedelta(hours=-1), timedelta(minutes=5)])
async def test_import_desktop_refreshes_an_expiring_session(lifetime: timedelta) -> None:
    store = MemoryStore()
    stale = TidalSession("stale", "desktop-refresh", NOW + lifetime, "42", "")
    fresh = replace(stale, access_token="fresh", expires_at=NOW + timedelta(hours=1))
    renewal = Renewal(fresh)

    async def load() -> TidalSession:
        return stale

    await import_desktop(
        load, renewal, store.save_locked, FakeClock(), margin=timedelta(minutes=10)
    )

    assert renewal.calls == [("refresh", stale), ("complete", fresh)]
    assert store.session == SESSION


async def test_status_and_logout() -> None:
    store = MemoryStore(SESSION)
    clock = FakeClock()

    assert status(store, clock) == AuthStatus(
        logged_in=True,
        user_id="42",
        country_code="US",
        expires_at=SESSION.expires_at,
        has_refresh_token=True,
    )
    assert await logout(store.clear_locked)
    assert status(store, clock) == AuthStatus(logged_in=False)
    assert not await logout(store.clear_locked)
    store.session = TidalSession("a", None, NOW, "1", "DE")
    assert status(store, clock).expired


SPOTIFY_SESSION = SpotifySession("access", "refresh", NOW + timedelta(hours=1), NOW, "client")


class SpotifyBrowser:
    """Spotify login whose listener receives `code`, an error, or nothing."""

    redirect_uri = "http://127.0.0.1:8888/callback"

    def __init__(self, code: str | Exception | None) -> None:
        self.code = code
        self.events: list[str] = []

    def start_login(self, redirect_uri: str) -> SpotifyLogin:
        return SpotifyLogin("https://accounts.spotify.com/x", redirect_uri, "state", "verifier")

    async def finish_login(self, login: SpotifyLogin, code: str) -> SpotifySession:
        self.events.append(f"finish {login.code_verifier} {code}")
        return SPOTIFY_SESSION

    async def refresh(self, session: SpotifySession) -> SpotifySession:
        return session

    @asynccontextmanager
    async def listen(self, state: str) -> AsyncIterator[Callable[[], Awaitable[str]]]:
        self.events.append(f"listen {state}")
        try:
            yield self.wait
        finally:
            self.events.append("close")

    async def wait(self) -> str:
        if isinstance(self.code, Exception):
            raise self.code
        if self.code is None:
            await asyncio.Event().wait()
        return self.code or ""

    def show(self, url: str) -> None:
        self.events.append(f"show {url}")

    async def save(self, session: SpotifySession) -> None:
        self.events.append("save")


async def test_spotify_login() -> None:
    browser = SpotifyBrowser("code")

    session = await spotify_login(browser, browser, browser.show, browser.save, EventToken())

    assert session == SPOTIFY_SESSION
    assert browser.events == [
        "listen state",
        "show https://accounts.spotify.com/x",
        "close",
        "finish verifier code",
        "save",
    ]


async def test_spotify_login_declined() -> None:
    browser = SpotifyBrowser(SpotifyAuthRequiredError("declined"))

    with pytest.raises(SpotifyAuthRequiredError, match="declined"):
        await spotify_login(browser, browser, browser.show, browser.save, EventToken())
    assert browser.events[-1] == "close"


async def test_spotify_login_cancelled() -> None:
    browser = SpotifyBrowser(None)
    token = EventToken()
    asyncio.get_running_loop().call_later(0.01, token.cancel)

    with pytest.raises(RunCancelledError):
        await spotify_login(browser, browser, browser.show, browser.save, token)
    assert browser.events[-1] == "close"


class SpotifyStore:
    def __init__(self, session: SpotifySession | None) -> None:
        self.session = session

    def load(self) -> SpotifySession | None:
        return self.session

    def save(self, session: SpotifySession) -> None:
        self.session = session

    def clear(self) -> bool:
        raise NotImplementedError


def test_spotify_status() -> None:
    old = replace(SPOTIFY_SESSION, authorized_at=NOW - timedelta(days=181))

    assert spotify_status(SpotifyStore(None), FakeClock()) == SpotifyAuthStatus(logged_in=False)
    assert spotify_status(SpotifyStore(SPOTIFY_SESSION), FakeClock()) == SpotifyAuthStatus(
        logged_in=True, authorized_at=NOW, login_expires_at=NOW + timedelta(days=180)
    )
    assert spotify_status(SpotifyStore(old), FakeClock()).expired
