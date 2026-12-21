import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import datetime

from uyerip.services.concurrency import until_cancelled
from uyerip.services.errors import AuthRequiredError
from uyerip.services.models import DeviceLogin, TidalSession
from uyerip.services.ports import AuthGateway, CancelToken, Clock, SessionStore

type SessionCompleter = Callable[[TidalSession], Awaitable[TidalSession]]


@dataclass(frozen=True, slots=True)
class AuthStatus:
    """Stored session summary without secrets."""

    logged_in: bool
    user_id: str | None = None
    country_code: str | None = None
    expires_at: datetime | None = None
    has_refresh_token: bool = False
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
    complete: SessionCompleter,
    save: Callable[[TidalSession], Awaitable[None]],
) -> TidalSession:
    """Import a session from the Tidal Desktop app, complete it, and store it."""
    session = await complete(await load())
    await save(session)
    return session


def status(store: SessionStore, clock: Clock) -> AuthStatus:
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
