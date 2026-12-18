import contextlib
import fcntl
import json
import os
import tempfile
from datetime import datetime
from pathlib import Path
from types import TracebackType
from typing import Final, Self

from uyerip.services.errors import AuthRequiredError
from uyerip.services.models import TidalSession

SCHEMA_VERSION: Final = 1
FILE_MODE: Final = 0o600
DIR_MODE: Final = 0o700


class FileLock:
    """Advisory exclusive lock on a file (`fcntl.flock`), shared across processes."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self._fd: int | None = None

    def acquire(self) -> None:
        """Block until the lock is held."""
        if self._fd is not None:
            raise RuntimeError("lock is already held")
        self.path.parent.mkdir(parents=True, exist_ok=True, mode=DIR_MODE)
        fd = os.open(self.path, os.O_RDWR | os.O_CREAT, FILE_MODE)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX)
        except BaseException:
            os.close(fd)
            raise
        self._fd = fd

    def release(self) -> None:
        """Release the lock; does nothing when it is not held."""
        fd, self._fd = self._fd, None
        if fd is None:
            return
        try:
            fcntl.flock(fd, fcntl.LOCK_UN)
        finally:
            os.close(fd)

    def __enter__(self) -> Self:
        self.acquire()
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        self.release()


class JsonSessionStore:
    """`SessionStore` in a JSON file with mode 0600, replaced atomically."""

    def __init__(self, path: Path) -> None:
        self.path = path

    def lock(self) -> FileLock:
        """Return the lock on `<file>.lock` that guards refreshing the session."""
        return FileLock(self.path.with_name(f"{self.path.name}.lock"))

    def load(self) -> TidalSession | None:
        """Return the stored session, or None when there is no file."""
        try:
            text = self.path.read_text(encoding="utf-8")
        except FileNotFoundError:
            return None
        try:
            return _from_dict(json.loads(text))
        except (ValueError, KeyError, TypeError) as error:
            raise AuthRequiredError(
                f"Session file {self.path} is corrupt; run 'uyerip auth login' "
                "or 'uyerip auth import-desktop'"
            ) from error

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

    def clear(self) -> None:
        """Remove the stored session."""
        self.path.unlink(missing_ok=True)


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
