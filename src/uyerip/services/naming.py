import re
import unicodedata
from collections.abc import Collection, Mapping
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path
from string import Formatter
from typing import Final
from uuid import uuid4

from uyerip.services.errors import InvalidInputError
from uyerip.services.models import (
    Album,
    AlbumType,
    ItemKind,
    ItemRef,
    Playlist,
    PlaylistContext,
    PlaylistLayout,
    Quality,
    Track,
    full_title,
)

type FieldValues = Mapping[str, str | int]

# Names of staged files; the library store removes abandoned ones by this prefix.
TEMPORARY_PREFIX: Final = ".uyerip-part-"

# Must match ALBUM_FIELDS, TRACK_FIELDS, and PLAYLIST_FIELDS in uyerip.config.settings.
ALBUM_FIELDS: Final = frozenset(
    {
        "albumartist",
        "album",
        "year",
        "date",
        "quality",
        "bit_depth",
        "sample_rate",
        "album_id",
        "explicit",
    }
)
TRACK_FIELDS: Final = ALBUM_FIELDS | {
    "title",
    "artist",
    "tracknumber",
    "discnumber",
    "tracktotal",
    "disctotal",
    "isrc",
    "track_id",
    "version",
    "composer",
}
PLAYLIST_FIELDS: Final = frozenset({"playlist", "playlist_id", "owner"})

# Bytes kept free in a track stem for the extension and a collision mark " (99)".
STEM_RESERVE_BYTES: Final = 16

# Longest `ConversionOptions.copy_suffix` in bytes.
MAX_COPY_SUFFIX_BYTES: Final = 32

MIN_NAME_BYTES: Final = 32
MAX_NAME_BYTES: Final = 255

PLACEHOLDER: Final = "_"
RESERVED_NAMES: Final = frozenset(
    {"CON", "PRN", "AUX", "NUL"}
    | {f"COM{number}" for number in range(1, 10)}
    | {f"LPT{number}" for number in range(1, 10)}
)

_FORBIDDEN_CHARS: Final = re.compile(r'[/\\:*?"<>|]')


LAYOUT_FIELDS: Final = (
    TRACK_FIELDS | PLAYLIST_FIELDS | {"ext", "codec", "sequence", "playlist_position"}
)
LAYOUT_CONDITIONS: Final = frozenset(
    {"source", "release_type", "playlist_layout", "multi_disc", "quality", "ext", "codec"}
)
_SEQUENCE_PREFIX: Final = re.compile(r"^\{sequence(?::0?[1-9][0-9]*d)?\}(?=[ ._\-])")


def validate_path_template(template: str) -> str:
    """Validate a relative path template one component at a time."""
    parts = template.split("/")
    if any(
        part in {"", ".", ".."} or "\\" in part or ":" in part.split("{", 1)[0] for part in parts
    ):
        raise InvalidInputError(f"Invalid relative path template: {template!r}")
    for part in parts:
        validate_template(part, LAYOUT_FIELDS)
    if "{sequence" in template and (
        "{sequence" in "/".join(parts[:-1])
        or _SEQUENCE_PREFIX.match(parts[-1]) is None
        or parts[-1].count("{sequence") > 1
    ):
        raise InvalidInputError("sequence must start the file name and be followed by a separator")
    return template


@dataclass(frozen=True, slots=True)
class LayoutRule:
    """A path template selected when every condition matches."""

    track: str
    when: tuple[tuple[str, str | bool], ...] = ()

    def __post_init__(self) -> None:
        validate_path_template(self.track)
        for key, value in self.when:
            if key not in LAYOUT_CONDITIONS or (key == "multi_disc") != isinstance(value, bool):
                raise InvalidInputError(f"Invalid layout condition: {key}={value!r}")


class SinglesNumbering(StrEnum):
    """Choose how numbered singles are placed in the library."""

    APPEND = "append"
    CHRONOLOGICAL = "chronological"

    @classmethod
    def parse(cls, value: str) -> SinglesNumbering:
        """Read a numbering policy from its string value."""
        try:
            return cls(value)
        except ValueError as exc:
            raise InvalidInputError(f"Unknown singles numbering: {value!r}") from exc


@dataclass(frozen=True, slots=True)
class LayoutOptions:
    """Built-in layout, user templates, and single numbering policy."""

    enabled: bool = False
    track: str | None = None
    rules: tuple[LayoutRule, ...] = ()
    singles_numbering: SinglesNumbering = SinglesNumbering.APPEND

    def __post_init__(self) -> None:
        if self.track is not None:
            validate_path_template(self.track)
        object.__setattr__(
            self, "singles_numbering", SinglesNumbering.parse(self.singles_numbering)
        )


@dataclass(frozen=True, slots=True)
class NamingOptions:
    """Name templates and layout switches; mirrors the `naming` and `downloads` settings."""

    album_folder: str = "{albumartist} - {year} - {album}"
    track_file: str = "{tracknumber:02d}. {artist} - {title}"
    playlist_folder: str = "{playlist}"
    ascii_only: bool = False
    max_name_bytes: int = 200
    disc_subdirectories: bool = True
    singles_in_album_folder: bool = False

    def __post_init__(self) -> None:
        validate_template(self.album_folder, ALBUM_FIELDS)
        validate_template(self.track_file, TRACK_FIELDS)
        validate_template(self.playlist_folder, PLAYLIST_FIELDS)
        if not MIN_NAME_BYTES <= self.max_name_bytes <= MAX_NAME_BYTES:
            raise InvalidInputError(
                f"max_name_bytes must be between {MIN_NAME_BYTES} and {MAX_NAME_BYTES}, "
                f"got {self.max_name_bytes}"
            )


@dataclass(frozen=True, slots=True)
class TrackPlacement:
    """Inputs that decide where one track is stored."""

    track: Track
    album: Album
    quality: Quality | None = None
    album_quality: Quality | None = None
    composer: str | None = None
    playlist: PlaylistContext | None = None


def validate_template(template: str, allowed: frozenset[str]) -> str:
    """Reject malformed templates, positional fields, and unknown field names."""
    try:
        parsed = list(Formatter().parse(template))
    except ValueError as error:
        raise InvalidInputError(f"Malformed name template {template!r}: {error}") from error

    for _, field_name, _, _ in parsed:
        if field_name is not None and field_name not in allowed:
            raise InvalidInputError(
                f"Unknown field {field_name!r} in name template {template!r}; "
                f"allowed: {', '.join(sorted(allowed))}"
            )
    return template


def uses_field(template: str, field: str) -> bool:
    """Whether a valid template reads a field, also inside a format spec."""
    return any(
        name == field or (spec is not None and uses_field(spec, field))
        for _, name, spec, _ in Formatter().parse(template)
    )


def album_fields(album: Album, quality: Quality | None = None) -> dict[str, str | int]:
    """Template values for an album; bit depth and sample rate are known only for LOSSLESS.

    Unknown values are empty strings; numbers stay integers so format specs such as `:02d` work.
    """
    effective = quality or album.quality
    lossless = effective is Quality.LOSSLESS
    return {
        "albumartist": album.albumartist,
        "album": full_title(album.title, album.version),
        "year": "" if album.year is None else str(album.year),
        "date": "" if album.release_date is None else album.release_date.isoformat(),
        "quality": "" if effective is None else effective.value,
        "bit_depth": 16 if lossless else "",
        "sample_rate": 44100 if lossless else "",
        "album_id": album.id,
        "explicit": "E" if album.explicit else "",
    }


def track_fields(placement: TrackPlacement, tracknumber: int | None = None) -> dict[str, str | int]:
    """Template values for a track, including its album's values."""
    track, album = placement.track, placement.album
    return album_fields(album, placement.quality) | {
        "title": track.title,
        "artist": track.artist,
        "tracknumber": track.tracknumber if tracknumber is None else tracknumber,
        "discnumber": track.discnumber,
        "tracktotal": album.tracktotal,
        "disctotal": album.disctotal,
        "isrc": track.isrc or "",
        "track_id": track.id,
        "version": track.version or "",
        "composer": placement.composer or "",
    }


def playlist_fields(playlist: Playlist) -> dict[str, str | int]:
    """Template values for a playlist."""
    return {"playlist": playlist.title, "playlist_id": playlist.id, "owner": playlist.owner or ""}


def render(template: str, fields: FieldValues) -> str:
    """Fill a template, raising `InvalidInputError` for unknown fields or bad format specs."""
    try:
        return template.format_map(fields)
    except (KeyError, ValueError, IndexError, TypeError) as error:
        raise InvalidInputError(f"Cannot render name template {template!r}: {error}") from error


def sanitize_component(name: str, *, ascii_only: bool = False) -> str:
    """Make one path component safe on common file systems; never returns an empty string."""
    text = unicodedata.normalize("NFC", name)
    if ascii_only:
        text = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode("ascii")
    text = "".join(char for char in text if unicodedata.category(char) != "Cc")
    text = _FORBIDDEN_CHARS.sub(PLACEHOLDER, text)
    text = text.strip().rstrip(". ")
    if not text:
        return PLACEHOLDER
    if text.split(".", 1)[0].rstrip().upper() in RESERVED_NAMES:
        return f"{PLACEHOLDER}{text}"
    return text


def truncate_bytes(stem: str, max_bytes: int, suffix: str = "") -> str:
    """Return `stem + suffix` cut to `max_bytes` UTF-8 bytes, keeping the suffix whole."""
    budget = max_bytes - len(suffix.encode())
    if budget < 1:
        raise InvalidInputError(f"Suffix {suffix!r} does not fit in {max_bytes} bytes")
    encoded = stem.encode()
    if len(encoded) <= budget:
        return f"{stem}{suffix}"
    cut = encoded[:budget].decode("utf-8", errors="ignore").rstrip(". ")
    return f"{cut or PLACEHOLDER}{suffix}"


def component(text: str, options: NamingOptions, suffix: str = "", reserve: int = 0) -> str:
    """Sanitize and truncate one path component, leaving `reserve` bytes free."""
    return truncate_bytes(
        sanitize_component(text, ascii_only=options.ascii_only),
        options.max_name_bytes - reserve,
        suffix,
    )


def resolve_collision(path: Path, taken: Collection[str]) -> Path:
    """Return `path`, or the first free `stem (N)suffix` for N >= 2.

    `taken` holds case-folded paths.
    """
    candidate = path
    number = 2
    while str(candidate).casefold() in taken:
        candidate = path.with_name(f"{path.stem} ({number}){path.suffix}")
        number += 1
    return candidate


def temporary_path(path: Path) -> Path:
    """New staging file name next to `path`, with the same suffix."""
    return path.with_name(f"{TEMPORARY_PREFIX}{uuid4().hex}{path.suffix}")


def album_directory(
    root: Path, album: Album, options: NamingOptions, quality: Quality | None = None
) -> Path:
    """Album folder; singles go to `root` unless `singles_in_album_folder` is set."""
    if album.type is AlbumType.SINGLE and not options.singles_in_album_folder:
        return root
    return root / component(render(options.album_folder, album_fields(album, quality)), options)


def playlist_directory(root: Path, playlist: Playlist, options: NamingOptions) -> Path:
    """Playlist folder."""
    return root / component(render(options.playlist_folder, playlist_fields(playlist)), options)


def uses_disc_directory(album: Album, options: NamingOptions) -> bool:
    """Whether tracks of the album go into `Disc N` subfolders."""
    return options.disc_subdirectories and album.disctotal > 1


def track_location(
    root: Path, placement: TrackPlacement, options: NamingOptions, extra_reserve: int = 0
) -> tuple[Path, str]:
    """Directory and file stem of a track, leaving `extra_reserve` bytes beyond the default free.

    In the playlist `folder` layout the track goes to the playlist folder and is numbered by its
    position when renumbering. Otherwise it goes to its album folder, in `Disc N` when enabled.
    """
    context = placement.playlist
    if context is not None and context.layout is PlaylistLayout.FOLDER:
        directory = playlist_directory(root, context.playlist, options)
        tracknumber = context.position if context.renumber else None
    else:
        directory = album_directory(root, placement.album, options, placement.album_quality)
        if uses_disc_directory(placement.album, options):
            directory /= f"Disc {placement.track.discnumber}"
        tracknumber = None

    name = render(options.track_file, track_fields(placement, tracknumber))
    return directory, component(name, options, reserve=STEM_RESERVE_BYTES + extra_reserve)


DIRECT_SOURCES: Final = frozenset({"track", "favorites:tracks"})


def layout_source(source: ItemRef | None) -> str:
    """Return the layout rule source key for a request."""
    if source is None:
        return ""
    return str(source) if source.kind is ItemKind.FAVORITES else source.kind.value


def select_template(layout: LayoutOptions, conditions: Mapping[str, str | bool]) -> str | None:
    """Select the first matching template, declining unknown legacy disc layouts."""
    for rule in layout.rules:
        if all(
            conditions.get(key) == value
            for key, value in rule.when
            if key != "multi_disc" or key in conditions
        ):
            if "multi_disc" not in conditions and any(key == "multi_disc" for key, _ in rule.when):
                return None
            return rule.track
    return layout.track


# Placement, format and sequence can vary independently during download.


def layout_path(  # noqa: PLR0913
    root: Path,
    placement: TrackPlacement,
    naming: NamingOptions,
    layout: LayoutOptions,
    *,
    source: str,
    extension: str,
    codec: str | None = None,
    sequence: int = 0,
    reserve: int = 0,
) -> tuple[Path, bool]:
    """Render the path stem and indicate whether it uses folder sequencing."""
    context = placement.playlist
    folder = context is not None and context.layout is PlaylistLayout.FOLDER
    album = placement.album
    multi_disc = uses_disc_directory(album, naming)
    quality = placement.quality.value if placement.quality is not None else ""
    conditions = {
        "source": source,
        "release_type": album.type.value.lower(),
        "playlist_layout": context.layout.value if context is not None else "",
        "multi_disc": album.disctotal > 1,
        "quality": quality,
        "ext": extension,
        "codec": (codec or ("AAC" if extension == "m4a" else extension)).upper(),
    }
    template = select_template(layout, conditions)
    if template is None:
        if folder:
            template = "{playlist}/{tracknumber:02d}. {artist} - {title}"
        elif source in DIRECT_SOURCES:
            template = "{artist} - {title}"
        elif album.type is AlbumType.SINGLE:
            template = "{albumartist}/Singles/{sequence:02d}. {title}"
        else:
            title = "{year} - {album}" if album.year is not None else "{album}"
            disc = "Disc {discnumber}/" if multi_disc else ""
            template = f"{{albumartist}}/{title}/{disc}{{tracknumber:02d}}. {{title}}"
    number = context.position if context is not None and folder and context.renumber else None
    fields = track_fields(placement, number)
    fields.update(
        {
            "ext": extension,
            "codec": conditions["codec"],
            "sequence": sequence,
            "playlist_position": context.position if context is not None else 0,
            "playlist": "",
            "playlist_id": "",
            "owner": "",
        }
    )
    if context is not None:
        fields.update(playlist_fields(context.playlist))
    parts = template.split("/")
    directory = root.joinpath(*(component(render(part, fields), naming) for part in parts[:-1]))
    stem = component(render(parts[-1], fields), naming, reserve=STEM_RESERVE_BYTES + reserve)
    return directory / stem, _SEQUENCE_PREFIX.match(parts[-1]) is not None
