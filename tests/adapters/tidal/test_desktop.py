import base64
import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Never

import pytest

from uyerip.adapters.tidal.desktop import decode_jwt_claims, import_desktop_session
from uyerip.services.errors import AuthRequiredError

NOW = datetime(2026, 12, 18, 12, 0, tzinfo=UTC)
LATER = int(datetime(2026, 12, 25, tzinfo=UTC).timestamp())
EARLIER = int(datetime(2026, 12, 1, tzinfo=UTC).timestamp())


def fake_jwt(**claims: object) -> str:
    def part(data: dict[str, object]) -> str:
        return base64.urlsafe_b64encode(json.dumps(data).encode()).decode().rstrip("=")

    return f"{part({'alg': 'none'})}.{part(claims)}.fake-signature"


def write(directory: Path, name: str, *chunks: str) -> None:
    directory.mkdir(parents=True, exist_ok=True)
    (directory / name).write_bytes(b"\x00\x01".join(chunk.encode() for chunk in chunks))


def test_picks_latest_access_token_and_matching_refresh_token(tmp_path: Path) -> None:
    newest = fake_jwt(uid=1001, cc="NL", exp=LATER, cid=4242)
    write(
        tmp_path,
        "000003.log",
        f'"accessToken":"{fake_jwt(uid=1001, cc="NL", exp=EARLIER)}"',
        f'"accessToken" : "{newest}"',
        f'"refreshToken":"{fake_jwt(uid=2002, exp=LATER + 10)}"',
    )
    write(
        tmp_path,
        "000004.ldb",
        f'"accessToken":"{newest}"',
        f'"refreshToken":"{fake_jwt(uid=1001, exp=LATER)}"',
        '"accessToken":"eyJbroken"',
    )
    write(tmp_path, "ignored.txt", f'"accessToken":"{fake_jwt(uid=9, exp=LATER + 99)}"')

    session = import_desktop_session(tmp_path, now=lambda: NOW)

    assert session.access_token == newest
    assert session.refresh_token == fake_jwt(uid=1001, exp=LATER)
    assert session.expires_at == datetime(2026, 12, 25, tzinfo=UTC)
    assert (session.user_id, session.country_code, session.client_id) == ("1001", "NL", "4242")


def test_framing_bytes_inside_token_are_dropped(tmp_path: Path) -> None:
    token = fake_jwt(uid=1, cc="US", exp=LATER)
    write(tmp_path, "1.log", f'"accessToken":"{token[:10]}\x7f{token[10:]}"')

    assert import_desktop_session(tmp_path, now=lambda: NOW).access_token == token


def test_expired_without_refresh_token(tmp_path: Path) -> None:
    write(tmp_path, "1.log", f'"accessToken":"{fake_jwt(uid=1, cc="US", exp=EARLIER)}"')

    with pytest.raises(AuthRequiredError, match="expired at 2026-12-01 00:00 UTC"):
        import_desktop_session(tmp_path, now=lambda: NOW)


def test_expired_with_refresh_token_is_returned(tmp_path: Path) -> None:
    write(
        tmp_path,
        "1.log",
        f'"accessToken":"{fake_jwt(uid=1, exp=EARLIER)}"',
        f'"refreshToken":"{fake_jwt(exp=LATER)}"',
    )

    session = import_desktop_session(tmp_path, now=lambda: NOW)

    assert session.refresh_token is not None
    assert (session.country_code, session.client_id) == ("", None)


def test_missing_directory(tmp_path: Path) -> None:
    with pytest.raises(AuthRequiredError, match="No Tidal Desktop storage"):
        import_desktop_session(tmp_path / "missing")


def test_no_tokens(tmp_path: Path) -> None:
    write(
        tmp_path,
        "1.log",
        '"accessToken":"eyJ.not-json.x"',
        f'"accessToken":"{fake_jwt(exp=LATER)}"',
    )

    with pytest.raises(AuthRequiredError, match="No access token"):
        import_desktop_session(tmp_path)


@pytest.mark.parametrize(
    "token", ["eyJonlyheader", "a.!!!.c", f"a.{base64.urlsafe_b64encode(b'[1]').decode()}.c"]
)
def test_decode_jwt_claims_rejects_malformed(token: str) -> None:
    with pytest.raises(ValueError, match="JWT"):
        decode_jwt_claims(token)


@pytest.mark.parametrize("operation", ["glob", "read_bytes"])
def test_desktop_storage_io_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, operation: str
) -> None:
    (tmp_path / "data.ldb").touch()

    def fail(path: Path, *args: object) -> Never:
        raise PermissionError(13, "Permission denied", path)

    monkeypatch.setattr(Path, operation, fail)
    with pytest.raises(AuthRequiredError, match=str(tmp_path)):
        import_desktop_session(tmp_path)
