import base64
import json
import re
from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Final

from uyerip.services.errors import AuthRequiredError
from uyerip.services.models import TidalSession
from uyerip.utils.log import get_logger

DESKTOP_STORAGE: Final = (
    Path.home()
    / "Library/Application Support/TIDAL/IndexedDB"
    / "https_desktop.tidal.com_0.indexeddb.leveldb"
)

_ACCESS_TOKEN: Final = re.compile(r'"accessToken"\s*:\s*"(eyJ[^"]+)"')
_REFRESH_TOKEN: Final = re.compile(r'"refreshToken"\s*:\s*"(eyJ[^"]+)"')

_JWT_MIN_PARTS: Final = 2

# LevelDB may interleave framing bytes with the value; JWTs use only these characters.
_NOT_JWT: Final = re.compile(r"[^A-Za-z0-9._\-]")

log = get_logger()


@dataclass(frozen=True, slots=True)
class _Jwt:
    token: str
    claims: dict[str, object]

    @property
    def exp(self) -> int:
        value = self.claims.get("exp")
        return value if isinstance(value, int) else 0

    def text(self, claim: str) -> str | None:
        value = self.claims.get(claim)
        if isinstance(value, bool) or not isinstance(value, int | str):
            return None
        return str(value) or None


def decode_jwt_claims(token: str) -> dict[str, object]:
    """Decode the payload of a JWT without verifying it; raises `ValueError` when malformed."""
    parts = token.split(".")
    if len(parts) < _JWT_MIN_PARTS:
        raise ValueError("not a JWT")
    payload = parts[1] + "=" * (-len(parts[1]) % 4)
    try:
        claims = json.loads(base64.urlsafe_b64decode(payload))
    except ValueError as error:
        raise ValueError("invalid JWT payload") from error
    if not isinstance(claims, dict):
        raise ValueError("JWT payload is not an object")
    return claims


def _scan(files: Iterable[Path], pattern: re.Pattern[str]) -> Iterator[_Jwt]:
    seen: set[str] = set()
    for path in files:
        try:
            raw = path.read_bytes().decode("utf-8", errors="replace")
        except OSError as error:
            raise AuthRequiredError(f"Unable to read Tidal Desktop storage file {path}") from error
        for match in pattern.finditer(raw):
            token = _NOT_JWT.sub("", match.group(1))
            if token in seen:
                continue
            seen.add(token)
            try:
                yield _Jwt(token, decode_jwt_claims(token))
            except ValueError:
                log.debug("skipped malformed desktop token", file=path.name)


def import_desktop_session(
    directory: Path = DESKTOP_STORAGE,
    *,
    now: Callable[[], datetime] = lambda: datetime.now(UTC),
) -> TidalSession:
    """Build a session from the newest access token stored by the Tidal Desktop app (macOS).

    A refresh token of the same user is kept when the app stored one. The user ID and country
    come from the token claims (`uid`, `cc`) and the client ID from `cid`.
    """
    try:
        files = (
            sorted([*directory.glob("*.log"), *directory.glob("*.ldb")])
            if directory.is_dir()
            else []
        )
    except OSError as error:
        raise AuthRequiredError(f"Unable to list Tidal Desktop storage in {directory}") from error
    if not files:
        raise AuthRequiredError(
            f"No Tidal Desktop storage in {directory}; install Tidal Desktop and log in, "
            "or run 'uyerip auth login'"
        )

    access = [jwt for jwt in _scan(files, _ACCESS_TOKEN) if jwt.text("uid")]
    if not access:
        raise AuthRequiredError(
            "No access token in Tidal Desktop storage; open Tidal Desktop and log in, "
            "or run 'uyerip auth login'"
        )
    best = max(access, key=lambda jwt: jwt.exp)
    user_id = best.text("uid") or ""
    refresh = [jwt for jwt in _scan(files, _REFRESH_TOKEN) if jwt.text("uid") in {None, user_id}]
    refresh_token = max(refresh, key=lambda jwt: jwt.exp).token if refresh else None

    expires_at = datetime.fromtimestamp(best.exp, UTC)
    if refresh_token is None and expires_at <= now():
        raise AuthRequiredError(
            f"The newest Tidal Desktop token expired at {expires_at:%Y-%m-%d %H:%M} UTC; "
            "open Tidal Desktop to renew it, or run 'uyerip auth login'"
        )
    return TidalSession(
        access_token=best.token,
        refresh_token=refresh_token,
        expires_at=expires_at,
        user_id=user_id,
        country_code=best.text("cc") or "",
        client_id=best.text("cid"),
    )
