import asyncio
import contextlib
import json
import os
import tempfile
from collections.abc import AsyncIterator, Callable, Mapping
from contextlib import AsyncExitStack, asynccontextmanager
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Final

from uyerip.adapters.files import file_lock, run_file_mutation
from uyerip.services.errors import (
    LOGIN_HINT,
    SPOTIFY_LOGIN_HINT,
    AuthRequiredError,
    ServiceError,
    SpotifyAuthRequiredError,
    StorageError,
)
from uyerip.services.models import SpotifySession, TidalSession

SCHEMA_VERSION: Final = 1
FILE_MODE: Final = 0o600
DIR_MODE: Final = 0o700


@dataclass(frozen=True, slots=True)
class SessionFormat[S]:
    """JSON fields of one session type and the error for a corrupt file.

    `decode` raises `ValueError`, `KeyError`, or `TypeError` for invalid data.
    """

    encode: Callable[[S], Mapping[str, object]]
    decode: Callable[[Mapping[str, object]], S]
    error: type[ServiceError]
    login_hint: str


class JsonSessionStore[S]:
    """`SessionStore` in a JSON file with mode 0600, replaced atomically."""

    def __init__(self, path: Path, session_format: SessionFormat[S]) -> None:
        self.path = path
        self._format = session_format

    @asynccontextmanager
    async def lock(self) -> AsyncIterator[None]:
        """Return the lock on `<file>.lock` that guards session mutations."""
        async with AsyncExitStack() as stack:
            # Only taking the lock is guarded; errors of the caller's block pass through.
            try:
                await asyncio.to_thread(
                    self.path.parent.mkdir, parents=True, exist_ok=True, mode=DIR_MODE
                )
                await stack.enter_async_context(
                    file_lock(self.path.with_name(f"{self.path.name}.lock"))
                )
            except OSError as error:
                raise StorageError(f"Cannot lock session file {self.path}: {error}") from error
            yield

    def load(self) -> S | None:
        """Return the stored session, or None when there is no file."""
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
            if data["schema_version"] != SCHEMA_VERSION:
                raise ValueError("unsupported session schema version")
            return self._format.decode(data)
        except FileNotFoundError:
            return None
        except OSError as error:
            raise self._format.error(f"Cannot read session file {self.path}: {error}") from error
        except (ValueError, KeyError, TypeError) as error:
            raise self._format.error(
                f"Session file {self.path} is corrupt; {self._format.login_hint}"
            ) from error

    def save(self, session: S) -> None:
        """Write the session to a temporary file and replace the old one."""
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True, mode=DIR_MODE)
            data = json.dumps(
                {"schema_version": SCHEMA_VERSION, **self._format.encode(session)}, indent=2
            )
            fd, temp_name = tempfile.mkstemp(prefix=f".{self.path.name}.", dir=self.path.parent)
            try:
                with os.fdopen(fd, "w", encoding="utf-8") as file:
                    os.fchmod(file.fileno(), FILE_MODE)
                    file.write(data)
                    file.flush()
                    os.fsync(file.fileno())
                os.replace(temp_name, self.path)
            except BaseException:
                with contextlib.suppress(FileNotFoundError):
                    os.unlink(temp_name)
                raise
        except OSError as error:
            raise StorageError(f"Cannot write session file {self.path}: {error}") from error

    def clear(self) -> bool:
        """Remove the session file and return whether it existed."""
        try:
            self.path.unlink()
        except FileNotFoundError:
            return False
        except OSError as error:
            raise StorageError(f"Cannot remove session file {self.path}: {error}") from error
        return True

    async def save_locked(self, session: S) -> None:
        """Store the session under the inter-process lock."""
        async with self.lock():
            await run_file_mutation(self.save, session)

    async def clear_locked(self) -> bool:
        """Remove the session file under the inter-process lock."""
        async with self.lock():
            return await run_file_mutation(self.clear)


def _encode_tidal(session: TidalSession) -> dict[str, object]:
    return {
        "access_token": session.access_token,
        "refresh_token": session.refresh_token,
        "expires_at": session.expires_at.isoformat(),
        "user_id": session.user_id,
        "country_code": session.country_code,
        "client_id": session.client_id,
    }


def _decode_tidal(data: Mapping[str, object]) -> TidalSession:
    refresh_token = data.get("refresh_token")
    client_id = data.get("client_id")
    return TidalSession(
        access_token=_text(data["access_token"]),
        refresh_token=None if refresh_token is None else _text(refresh_token),
        expires_at=_moment(data["expires_at"]),
        user_id=_text(data["user_id"]),
        country_code=_text(data["country_code"]),
        client_id=None if client_id is None else _text(client_id),
    )


def _encode_spotify(session: SpotifySession) -> dict[str, object]:
    return {
        "access_token": session.access_token,
        "refresh_token": session.refresh_token,
        "expires_at": session.expires_at.isoformat(),
        "authorized_at": session.authorized_at.isoformat(),
        "client_id": session.client_id,
    }


def _decode_spotify(data: Mapping[str, object]) -> SpotifySession:
    return SpotifySession(
        access_token=_text(data["access_token"]),
        refresh_token=_text(data["refresh_token"]),
        expires_at=_moment(data["expires_at"]),
        authorized_at=_moment(data["authorized_at"]),
        client_id=_text(data["client_id"]),
    )


def _moment(value: object) -> datetime:
    moment = datetime.fromisoformat(_text(value))
    if moment.tzinfo is None:
        raise ValueError("a time has no time zone")
    return moment


def _text(value: object) -> str:
    if not isinstance(value, str):
        raise TypeError("expected a string")
    return value


TIDAL_SESSIONS: Final = SessionFormat(_encode_tidal, _decode_tidal, AuthRequiredError, LOGIN_HINT)
SPOTIFY_SESSIONS: Final = SessionFormat(
    _encode_spotify,
    _decode_spotify,
    SpotifyAuthRequiredError,
    SPOTIFY_LOGIN_HINT,
)
