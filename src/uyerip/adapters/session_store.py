import asyncio
import contextlib
import json
import os
import tempfile
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import datetime
from pathlib import Path
from typing import Final

from uyerip.adapters.files import file_lock, run_file_mutation
from uyerip.services.errors import LOGIN_HINT, AuthRequiredError
from uyerip.services.models import TidalSession

SCHEMA_VERSION: Final = 1
FILE_MODE: Final = 0o600
DIR_MODE: Final = 0o700


class JsonSessionStore:
    """`SessionStore` in a JSON file with mode 0600, replaced atomically."""

    def __init__(self, path: Path) -> None:
        self.path = path

    @asynccontextmanager
    async def lock(self) -> AsyncIterator[None]:
        """Return the lock on `<file>.lock` that guards session mutations."""
        await asyncio.to_thread(self.path.parent.mkdir, parents=True, exist_ok=True, mode=DIR_MODE)
        async with file_lock(self.path.with_name(f"{self.path.name}.lock")):
            yield

    def load(self) -> TidalSession | None:
        """Return the stored session, or None when there is no file."""
        try:
            text = self.path.read_text(encoding="utf-8")
        except FileNotFoundError:
            return None
        try:
            return _from_dict(json.loads(text))
        except (ValueError, KeyError, TypeError) as error:
            raise AuthRequiredError(f"Session file {self.path} is corrupt; {LOGIN_HINT}") from error

    def save(self, session: TidalSession) -> None:
        """Write the session to a temporary file and replace the old one."""
        self.path.parent.mkdir(parents=True, exist_ok=True, mode=DIR_MODE)
        data = json.dumps(_to_dict(session), indent=2)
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

    def clear(self) -> bool:
        """Remove the session file and return whether it existed."""
        try:
            self.path.unlink()
        except FileNotFoundError:
            return False
        return True

    async def save_locked(self, session: TidalSession) -> None:
        """Store the session under the inter-process lock."""
        async with self.lock():
            await run_file_mutation(self.save, session)

    async def clear_locked(self) -> bool:
        """Remove the session file under the inter-process lock."""
        async with self.lock():
            return await run_file_mutation(self.clear)


def _to_dict(session: TidalSession) -> dict[str, object]:
    return {
        "schema_version": SCHEMA_VERSION,
        "access_token": session.access_token,
        "refresh_token": session.refresh_token,
        "expires_at": session.expires_at.isoformat(),
        "user_id": session.user_id,
        "country_code": session.country_code,
        "client_id": session.client_id,
    }


def _from_dict(data: dict[str, object]) -> TidalSession:
    if data["schema_version"] != SCHEMA_VERSION:
        raise ValueError("unsupported session schema version")
    expires_at = datetime.fromisoformat(_text(data["expires_at"]))
    if expires_at.tzinfo is None:
        raise ValueError("expires_at has no time zone")
    refresh_token = data.get("refresh_token")
    client_id = data.get("client_id")
    return TidalSession(
        access_token=_text(data["access_token"]),
        refresh_token=None if refresh_token is None else _text(refresh_token),
        expires_at=expires_at,
        user_id=_text(data["user_id"]),
        country_code=_text(data["country_code"]),
        client_id=None if client_id is None else _text(client_id),
    )


def _text(value: object) -> str:
    if not isinstance(value, str):
        raise TypeError("expected a string")
    return value
