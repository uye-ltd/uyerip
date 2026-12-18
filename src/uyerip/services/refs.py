import re
from collections.abc import Iterable
from typing import Final
from urllib.parse import urlsplit

from uyerip.services.errors import InvalidInputError
from uyerip.services.models import ItemKind, ItemRef

TIDAL_HOSTS: Final = frozenset(
    {"tidal.com", "www.tidal.com", "listen.tidal.com", "open.tidal.com", "play.tidal.com"}
)
URL_KINDS: Final = frozenset(
    {ItemKind.TRACK, ItemKind.ALBUM, ItemKind.PLAYLIST, ItemKind.MIX, ItemKind.ARTIST}
)

_SCHEME: Final = re.compile(r"^[a-z][a-z0-9+.-]*://", re.IGNORECASE)
_UUID: Final = re.compile(r"[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12}", re.IGNORECASE)


def parse_ref(text: str, default_kind: ItemKind | None = None) -> ItemRef:
    """Parse a Tidal URL, a `kind:id` reference, or a bare ID into an `ItemRef`.

    A bare playlist UUID needs no kind; a bare numeric ID uses `default_kind`.
    """
    value = text.strip()
    if not value:
        raise InvalidInputError("Empty reference")
    if _SCHEME.match(value) or value.lower().split("/", 1)[0] in TIDAL_HOSTS:
        return _parse_url(value)
    if ":" in value:
        return ItemRef.parse(value)
    if _UUID.fullmatch(value):
        return ItemRef(ItemKind.PLAYLIST, value.lower())
    if value.isdigit():
        if default_kind is None:
            raise InvalidInputError(f"Bare ID {value!r} needs a kind, such as 'track:{value}'")
        return ItemRef(default_kind, value)
    raise InvalidInputError(f"Not a Tidal URL or reference: {value!r}")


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
    if parts.scheme.lower() not in {"http", "https"} or host not in TIDAL_HOSTS:
        raise InvalidInputError(f"Not a Tidal URL: {text!r}")

    segments = [segment for segment in parts.path.split("/") if segment]
    if segments and segments[0].lower() == "browse":
        segments = segments[1:]
    if segments and segments[-1].lower() == "u":
        segments = segments[:-1]

    kind, item_id = _kind_and_id(segments, text)
    if kind is ItemKind.PLAYLIST:
        item_id = item_id.lower()
    return ItemRef(kind, item_id)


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
