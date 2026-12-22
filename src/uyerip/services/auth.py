import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import datetime, timedelta

from uyerip.services.concurrency import until_cancelled
from uyerip.services.errors import AuthRequiredError
from uyerip.services.models import DeviceLogin, SpotifySession, TidalSession
from uyerip.services.ports import (
    AuthGateway,
    CancelToken,
    Clock,
    LoginListener,
    SessionRenewal,
    SessionStore,
    SpotifyAuthGateway,
)


@dataclass(frozen=True, slots=True)
class AuthStatus:
    """Stored session summary without secrets."""

    logged_in: bool
    user_id: str | None = None
    country_code: str | None = None
    expires_at: datetime | None = None
    has_refresh_token: bool = False
    expired: bool = False


@dataclass(frozen=True, slots=True)
class SpotifyAuthStatus:
    """Stored Spotify session summary without secrets."""

    logged_in: bool
    authorized_at: datetime | None = None
    login_expires_at: datetime | None = None
    expired: bool = False


async def start_login(auth: AuthGateway) -> DeviceLogin:
    """Start a device-code login; show its URL and code to the user."""
    return await auth.start_device_login()


async def wait_for_login(
    auth: AuthGateway,
    login: DeviceLogin,
    save: Callable[[TidalSession], Awaitable[None]],
    clock: Clock,
    cancel: CancelToken,
) -> TidalSession:
    """Poll until the user approves the login, then store the session.

    Raises `AuthRequiredError` when the code expires and `RunCancelledError` when cancelled.
    """
    while True:
        session = await until_cancelled(auth.poll_device_login(login), cancel)
        if session is not None:
            await save(session)
            return session
        if clock.now() >= login.expires_at:
            raise AuthRequiredError("The login code expired; run the login again")
        await until_cancelled(asyncio.sleep(login.interval), cancel)


async def import_desktop(
    load: Callable[[], Awaitable[TidalSession]],
    renewal: SessionRenewal,
    save: Callable[[TidalSession], Awaitable[None]],
    clock: Clock,
    *,
    margin: timedelta,
) -> TidalSession:
    """Import a session from the Tidal Desktop app, complete it, and store it.

    A session that expires within `margin` and has a refresh token is refreshed first.
    """
    session = await load()
    if session.refresh_token and session.expires_within(clock.now(), margin):
        session = await renewal.refresh(session)
    session = await renewal.complete_session(session)
    await save(session)
    return session


def status(store: SessionStore[TidalSession], clock: Clock) -> AuthStatus:
    """Describe the stored session."""
    session = store.load()
    if session is None:
        return AuthStatus(logged_in=False)
    return AuthStatus(
        logged_in=True,
        user_id=session.user_id,
        country_code=session.country_code,
        expires_at=session.expires_at,
        has_refresh_token=session.refresh_token is not None,
        expired=session.expires_at <= clock.now(),
    )


async def logout(clear: Callable[[], Awaitable[bool]]) -> bool:
    """Remove the stored session; returns whether there was one."""
    return await clear()


async def spotify_login(
    auth: SpotifyAuthGateway,
    listener: LoginListener,
    show: Callable[[str], None],
    save: Callable[[SpotifySession], Awaitable[None]],
    cancel: CancelToken,
) -> SpotifySession:
    """Log in to Spotify in the browser and store the session.

    `show` receives the authorization URL once the listener is ready. Raises
    `SpotifyAuthRequiredError` when the login is declined or not approved in time, and
    `RunCancelledError` when cancelled.
    """
    login = auth.start_login(listener.redirect_uri)
    async with listener.listen(login.state) as wait_for_code:
        show(login.authorization_url)
        code = await until_cancelled(wait_for_code(), cancel)

    session = await until_cancelled(auth.finish_login(login, code), cancel)
    await save(session)
    return session


def spotify_status(store: SessionStore[SpotifySession], clock: Clock) -> SpotifyAuthStatus:
    """Describe the stored Spotify session."""
    session = store.load()
    if session is None:
        return SpotifyAuthStatus(logged_in=False)
    return SpotifyAuthStatus(
        logged_in=True,
        authorized_at=session.authorized_at,
        login_expires_at=session.login_expires_at,
        expired=session.login_expires_at <= clock.now(),
    )
