import re
from collections.abc import Iterable
from typing import Final
from urllib.parse import urlsplit

from uyerip.services.errors import InvalidInputError
from uyerip.services.models import SPOTIFY_KINDS, UUID_PATTERN, ItemKind, ItemRef, Service

TIDAL_HOSTS: Final = frozenset(
    {"tidal.com", "www.tidal.com", "listen.tidal.com", "open.tidal.com", "play.tidal.com"}
)
SPOTIFY_HOST: Final = "open.spotify.com"
SPOTIFY_SHORT_HOSTS: Final = frozenset({"spotify.link", "spotify.app.link"})
URL_KINDS: Final = frozenset(
    {ItemKind.TRACK, ItemKind.ALBUM, ItemKind.PLAYLIST, ItemKind.MIX, ItemKind.ARTIST}
)

_SCHEME: Final = re.compile(r"^[a-z][a-z0-9+.-]*://", re.IGNORECASE)
_SPOTIFY_LOCALE: Final = re.compile(r"intl-[a-z-]+")
_HOSTS: Final = TIDAL_HOSTS | SPOTIFY_SHORT_HOSTS | {SPOTIFY_HOST}


def parse_ref(text: str, default_kind: ItemKind | None = None) -> ItemRef:
    """Parse a Tidal or Spotify URL, a `kind:id` reference, or a bare ID into an `ItemRef`.

    A bare playlist UUID needs no kind; a bare numeric ID uses `default_kind`.
    """
    value = text.strip()
    if not value:
        raise InvalidInputError("Empty reference")
    if _SCHEME.match(value) or value.lower().split("/", 1)[0] in _HOSTS:
        return _parse_url(value)
    if value.lower().startswith("spotify:"):
        return _spotify_ref(value.split(":")[1:], value)
    if ":" in value:
        return ItemRef.parse(value)
    if UUID_PATTERN.fullmatch(value):
        return ItemRef(ItemKind.PLAYLIST, value.lower())
    if value.isdigit():
        if default_kind is None:
            raise InvalidInputError(f"Bare ID {value!r} needs a kind, such as 'track:{value}'")
        return ItemRef(default_kind, value)
    raise InvalidInputError(f"Not a Tidal or Spotify URL or reference: {value!r}")


def parse_refs(lines: Iterable[str], default_kind: ItemKind | None = None) -> list[ItemRef]:
    """Parse one reference per line, skipping blank lines and `#` comments."""
    refs: list[ItemRef] = []
    for line in lines:
        value = line.strip()
        if value and not value.startswith("#"):
            refs.append(parse_ref(value, default_kind))
    return refs


def _parse_url(text: str) -> ItemRef:
    url = text if _SCHEME.match(text) else f"https://{text}"
    try:
        parts = urlsplit(url)
        host = parts.hostname
    except ValueError:
        raise InvalidInputError(f"Malformed URL {text!r}") from None
    if parts.scheme.lower() not in {"http", "https"} or host not in _HOSTS:
        raise InvalidInputError(f"Not a Tidal or Spotify URL: {text!r}")
    if host in SPOTIFY_SHORT_HOSTS:
        raise InvalidInputError(
            f"Spotify short links are not supported: {text!r}; open the link and copy the full URL"
        )

    segments = [segment for segment in parts.path.split("/") if segment]
    if host == SPOTIFY_HOST:
        return _spotify_ref(segments, text)
    if segments and segments[0].lower() == "browse":
        segments = segments[1:]
    if segments and segments[-1].lower() == "u":
        segments = segments[:-1]

    kind, item_id = _kind_and_id(segments, text)
    if kind is ItemKind.PLAYLIST:
        item_id = item_id.lower()
    return ItemRef(kind, item_id)


def _spotify_ref(segments: list[str], text: str) -> ItemRef:
    if segments and _SPOTIFY_LOCALE.fullmatch(segments[0].lower()):
        segments = segments[1:]
    if segments and segments[0].lower() == "embed":
        segments = segments[1:]

    # Old playlist links have the form `user/{name}/playlist/{id}`.
    if len(segments) > 2 and segments[0].lower() == "user":  # noqa: PLR2004
        segments = segments[2:]

    kind = segments[0].strip().lower() if segments else ""
    if len(segments) < 2 or kind not in SPOTIFY_KINDS:  # noqa: PLR2004
        allowed = ", ".join(SPOTIFY_KINDS)
        raise InvalidInputError(f"Unsupported Spotify link {text!r}; expected one of {allowed}")
    return ItemRef(ItemKind(kind), segments[1].strip(), Service.SPOTIFY)


def _kind_and_id(segments: list[str], text: str) -> tuple[ItemKind, str]:
    lowered = [segment.lower() for segment in segments]

    # `/album/{aid}/track/{tid}` points to the track.
    if "track" in lowered[1:]:
        index = lowered.index("track", 1)
        if index + 1 < len(segments):
            return ItemKind.TRACK, segments[index + 1]

    if len(segments) > 1 and lowered[0] in URL_KINDS:
        return ItemKind(lowered[0]), segments[1]
    raise InvalidInputError(f"Unsupported Tidal URL {text!r}; expected /{{kind}}/{{id}}")
