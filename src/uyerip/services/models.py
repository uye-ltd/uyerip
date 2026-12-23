import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from enum import StrEnum
from pathlib import Path
from typing import Any, Final

from uyerip.services._serial import SCHEMA_VERSION, Reader
from uyerip.services.errors import InvalidInputError

TIDAL_BROWSE_URL: Final = "https://tidal.com/browse"
SPOTIFY_URL: Final = "https://open.spotify.com"

# Also written to download journals.
SKIP_ALREADY_DOWNLOADED: Final = "already downloaded"

# Spotify asks for a new login six months after the authorization.
SPOTIFY_LOGIN_LIFETIME: Final = timedelta(days=180)

_NUMERIC_ID: Final = re.compile(r"\d+")
UUID_PATTERN: Final = re.compile(r"[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12}", re.IGNORECASE)
_MIX_ID: Final = re.compile(r"[0-9a-z]+", re.IGNORECASE)
_SPOTIFY_ID: Final = re.compile(r"[0-9A-Za-z]{22}")


class Quality(StrEnum):
    """Stream quality, ordered from lowest to highest."""

    LOW = "LOW"
    HIGH = "HIGH"
    LOSSLESS = "LOSSLESS"

    @property
    def rank(self) -> int:
        """Position in the order LOW < HIGH < LOSSLESS."""
        return _QUALITY_ORDER.index(self)

    def fallbacks(self) -> tuple[Quality, ...]:
        """Qualities to try, from this one down to LOW."""
        return _QUALITY_ORDER[self.rank :: -1]


_QUALITY_ORDER: Final = (Quality.LOW, Quality.HIGH, Quality.LOSSLESS)


def quality_format(quality: Quality) -> tuple[str, str]:
    """Return the expected file extension and codec for a stream quality."""
    return ("flac", "flac") if quality is Quality.LOSSLESS else ("m4a", "aac")


class MediaRole(StrEnum):
    """Whether an owned file is the original stream or a conversion."""

    ORIGINAL = "original"
    CONVERTED = "converted"


def best_quality(qualities: Sequence[Quality]) -> Quality | None:
    """Return the highest quality, or None for an empty sequence."""
    return max(qualities, key=lambda quality: quality.rank, default=None)


class Service(StrEnum):
    """Music service that a reference belongs to."""

    TIDAL = "tidal"
    SPOTIFY = "spotify"


class ItemKind(StrEnum):
    """Kind of item a reference points to."""

    TRACK = "track"
    ALBUM = "album"
    PLAYLIST = "playlist"
    MIX = "mix"
    ARTIST = "artist"
    FAVORITES = "favorites"


SPOTIFY_KINDS: Final = (ItemKind.TRACK, ItemKind.ALBUM, ItemKind.ARTIST, ItemKind.PLAYLIST)


class FavoritesKind(StrEnum):
    """Collection of the user's favorites."""

    TRACKS = "tracks"
    ALBUMS = "albums"
    PLAYLISTS = "playlists"


@dataclass(frozen=True, slots=True)
class ItemRef:
    """Reference to an item of a service; for favorites the ID is a `FavoritesKind` value."""

    kind: ItemKind
    id: str
    service: Service = Service.TIDAL

    def __post_init__(self) -> None:
        if self.service is Service.SPOTIFY:
            if self.kind not in SPOTIFY_KINDS:
                raise InvalidInputError(f"Spotify {self.kind} references are not supported")
            if _SPOTIFY_ID.fullmatch(self.id) is None:
                raise InvalidInputError(f"Invalid Spotify {self.kind} ID {self.id!r}")
        elif not _valid_id(self.kind, self.id):
            raise InvalidInputError(f"Invalid {self.kind} ID {self.id!r}")

    def __str__(self) -> str:
        text = f"{self.kind}:{self.id}"
        return text if self.service is Service.TIDAL else f"{self.service}:{text}"

    @property
    def url(self) -> str | None:
        """Canonical URL of the item on its service; None for favorites."""
        if self.service is Service.SPOTIFY:
            return f"{SPOTIFY_URL}/{self.kind}/{self.id}"
        if self.kind is ItemKind.FAVORITES:
            return None
        return f"{TIDAL_BROWSE_URL}/{self.kind}/{self.id}"

    @classmethod
    def parse(cls, text: str) -> ItemRef:
        """Parse the `kind:id` form, or `spotify:kind:id` for a Spotify item."""
        service, rest = Service.TIDAL, text.strip()
        prefix, _, tail = rest.partition(":")
        if tail and prefix.strip().lower() == Service.SPOTIFY:
            service, rest = Service.SPOTIFY, tail
        kind, separator, item_id = rest.partition(":")
        if not separator:
            raise InvalidInputError(f"Expected 'kind:id', got {text!r}")
        try:
            item_kind = ItemKind(kind.strip().lower())
        except ValueError:
            allowed = ", ".join(ItemKind if service is Service.TIDAL else SPOTIFY_KINDS)
            raise InvalidInputError(
                f"Unknown item kind {kind!r} in {text!r}; expected one of {allowed}"
            ) from None
        item_id = item_id.strip()
        if service is Service.TIDAL and item_kind in {ItemKind.FAVORITES, ItemKind.PLAYLIST}:
            item_id = item_id.lower()
        return cls(item_kind, item_id, service)


def _valid_id(kind: ItemKind, item_id: str) -> bool:
    match kind:
        case ItemKind.PLAYLIST:
            return UUID_PATTERN.fullmatch(item_id) is not None
        case ItemKind.MIX:
            return _MIX_ID.fullmatch(item_id) is not None
        case ItemKind.FAVORITES:
            return item_id in set(FavoritesKind)
        case _:
            return _NUMERIC_ID.fullmatch(item_id) is not None


class AlbumType(StrEnum):
    """Release type reported by Tidal."""

    ALBUM = "ALBUM"
    EP = "EP"
    SINGLE = "SINGLE"
    COMPILATION = "COMPILATION"


class PlaylistLayout(StrEnum):
    """Where playlist tracks are stored."""

    FOLDER = "folder"
    LIBRARY = "library"


def full_title(title: str, version: str | None) -> str:
    """Append the version in parentheses, as Tidal clients display it."""
    title = title.strip()
    version = (version or "").strip()
    if not version or title.endswith(f"({version})"):
        return title
    return f"{title} ({version})"


def join_artists(artists: Sequence[Artist]) -> str:
    """Join artist names with ', '."""
    return ", ".join(artist.name for artist in artists)


@dataclass(frozen=True, slots=True)
class Artist:
    """Tidal artist."""

    id: str
    name: str


@dataclass(frozen=True, slots=True)
class AlbumRef:
    """Album fields embedded in a track response; the full `Album` is fetched once per ID."""

    id: str
    title: str
    cover_id: str | None = None


@dataclass(frozen=True, slots=True)
class Album:
    """Tidal album with the fields used for tags and names."""

    id: str
    title: str
    artists: tuple[Artist, ...]
    albumartist: str
    release_date: date | None = None
    tracktotal: int = 1
    disctotal: int = 1
    copyright: str | None = None
    upc: str | None = None
    cover_id: str | None = None
    explicit: bool = False
    quality: Quality | None = None
    type: AlbumType = AlbumType.ALBUM
    version: str | None = None

    @property
    def year(self) -> int | None:
        """Release year."""
        return None if self.release_date is None else self.release_date.year

    @property
    def ref(self) -> ItemRef:
        """Reference to this album."""
        return ItemRef(ItemKind.ALBUM, self.id)


@dataclass(frozen=True, slots=True)
class Track:
    """Tidal track; `title` already includes the version (see `full_title`)."""

    id: str
    title: str
    artists: tuple[Artist, ...]
    artist: str
    album: AlbumRef
    tracknumber: int = 1
    discnumber: int = 1
    version: str | None = None
    isrc: str | None = None
    explicit: bool = False
    duration: int = 0
    quality: Quality | None = None
    streamable: bool = True

    @property
    def ref(self) -> ItemRef:
        """Reference to this track."""
        return ItemRef(ItemKind.TRACK, self.id)


@dataclass(frozen=True, slots=True)
class Playlist:
    """Tidal playlist; the ID is a UUID."""

    id: str
    title: str
    owner: str | None = None
    tracks_count: int = 0
    description: str | None = None
    cover_id: str | None = None


@dataclass(frozen=True, slots=True)
class Mix:
    """Tidal mix."""

    id: str
    title: str


@dataclass(frozen=True, slots=True)
class TrackCandidate:
    """Tidal track that may match a Spotify track.

    A track on several albums is one candidate per album. `title` includes the version (see
    `full_title`); `duration` is in seconds.
    """

    id: str
    title: str
    artists: tuple[Artist, ...]
    album_id: str
    album_title: str
    album_tracktotal: int
    duration: float = 0
    explicit: bool = False
    streamable: bool = True


@dataclass(frozen=True, slots=True)
class AlbumCandidate:
    """Tidal album that may match a Spotify album; `title` includes the version."""

    id: str
    title: str
    artists: tuple[Artist, ...]
    tracktotal: int
    upc: str | None = None
    streamable: bool = True


@dataclass(frozen=True, slots=True)
class SpotifyTrack:
    """Spotify track with the fields used for matching; `duration` is in seconds."""

    id: str
    title: str
    artists: tuple[str, ...]
    isrc: str | None = None
    duration: float = 0
    explicit: bool = False
    album_title: str = ""
    album_tracktotal: int = 0

    @property
    def ref(self) -> ItemRef:
        """Reference to this track."""
        return ItemRef(ItemKind.TRACK, self.id, Service.SPOTIFY)


@dataclass(frozen=True, slots=True)
class SpotifyAlbum:
    """Spotify album; `track_ids` are in album order and may hold only the first tracks."""

    id: str
    title: str
    artists: tuple[str, ...]
    upc: str | None = None
    tracktotal: int = 0
    track_ids: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class SpotifyArtist:
    """Spotify artist with some of the artist's own releases."""

    id: str
    name: str
    releases: tuple[SpotifyAlbum, ...] = ()


@dataclass(frozen=True, slots=True)
class SpotifyEntry:
    """One playlist entry at its 1-based position in the Spotify playlist.

    `id` is None for a local file or a track that Spotify no longer has. `track` is None when the
    source of the list has no ISRCs; the track is then loaded by ID.
    """

    position: int
    title: str
    artists: tuple[str, ...] = ()
    id: str | None = None
    track: SpotifyTrack | None = None


@dataclass(frozen=True, slots=True)
class SpotifyPlaylist:
    """Spotify playlist; `entries` omit episodes but keep the positions of the other entries.

    `total` is the full length, or 0 when unknown. `truncated` means that entries after the last
    one are missing.
    """

    id: str
    title: str
    owner: str | None = None
    entries: tuple[SpotifyEntry, ...] = ()
    total: int = 0
    truncated: bool = False


@dataclass(frozen=True, slots=True)
class SearchHit:
    """One search result."""

    ref: ItemRef
    title: str
    subtitle: str = ""
    year: int | None = None
    quality: Quality | None = None
    explicit: bool = False


@dataclass(frozen=True, slots=True)
class StreamInfo:
    """Playable stream of one track at the quality Tidal granted."""

    urls: tuple[str, ...]
    codec: str
    extension: str
    quality: Quality
    bit_depth: int | None = None
    sample_rate: int | None = None
    # Decrypted key material: AES key (16 bytes) followed by the CTR nonce (8 bytes).
    encryption_key: bytes | None = field(default=None, repr=False)
    replay_gain: float | None = None
    peak: float | None = None
    album_replay_gain: float | None = None
    album_peak: float | None = None


@dataclass(frozen=True, slots=True)
class Credits:
    """Track contributors by role."""

    composers: tuple[str, ...] = ()
    lyricists: tuple[str, ...] = ()
    producers: tuple[str, ...] = ()
    other: Mapping[str, tuple[str, ...]] = field(default_factory=dict[str, tuple[str, ...]])


@dataclass(frozen=True, slots=True)
class Lyrics:
    """Plain and time-synced (LRC) lyrics."""

    plain: str | None = None
    synced: str | None = None


@dataclass(frozen=True, slots=True)
class PlaylistContext:
    """Playlist a track was resolved from and how it shapes the track's tags and path."""

    playlist: Playlist
    ref: ItemRef
    position: int
    layout: PlaylistLayout = PlaylistLayout.FOLDER
    album_as_playlist: bool = True
    renumber: bool = True

    @property
    def shapes_tags(self) -> bool:
        """Whether playlist-based tags apply; only in the folder layout."""
        return self.layout is PlaylistLayout.FOLDER


@dataclass(frozen=True, slots=True)
class TrackJob:
    """Everything needed to download one track; `warnings` are copied to its outcome."""

    ref: ItemRef
    track: Track
    album: Album
    directory: Path
    stem: str
    quality: Quality
    planned_quality: Quality | None = None
    playlist: PlaylistContext | None = None
    cover_id: str | None = None

    # Set only when a path template uses them; tags read them from the resolver.
    credits: Credits | None = None

    source: ItemRef | None = None
    warnings: tuple[str, ...] = ()

    def path(self, extension: str) -> Path:
        """Final file path for a stream extension such as `flac` or `m4a`."""
        return self.directory / f"{self.stem}.{extension}"

    @property
    def tag_album(self) -> str:
        """Album tag: the playlist title when the playlist replaces the album."""
        context = self.playlist
        if context is not None and context.shapes_tags and context.album_as_playlist:
            return context.playlist.title
        return self.album.title

    @property
    def tag_tracknumber(self) -> int:
        """Track number tag: the playlist position when renumbering."""
        context = self.playlist
        if context is not None and context.shapes_tags and context.renumber:
            return context.position
        return self.track.tracknumber

    @property
    def tag_tracktotal(self) -> int:
        """Track total tag: the playlist length when renumbering."""
        context = self.playlist
        if context is not None and context.shapes_tags and context.renumber:
            return context.playlist.tracks_count
        return self.album.tracktotal


@dataclass(frozen=True, slots=True)
class TrackTags:
    """Input for a tagger: the job, its stream, and optional extras."""

    job: TrackJob
    stream: StreamInfo
    cover: bytes | None = field(default=None, repr=False)
    lyrics: Lyrics | None = None
    credits: Credits | None = None
    replaygain: bool = True
    exclude_tags: frozenset[str] = frozenset()
    identity: MediaIdentity | None = None


class OutcomeStatus(StrEnum):
    """Result of one track."""

    DOWNLOADED = "downloaded"
    SKIPPED = "skipped"
    FAILED = "failed"
    PLANNED = "planned"


@dataclass(frozen=True, slots=True)
class TrackOutcome:
    """Result of one track, or of an item that failed to resolve.

    `source` is the requested reference the track came from; `warnings` are non-fatal problems.
    """

    ref: ItemRef
    title: str
    status: OutcomeStatus
    reason: str | None = None
    path: Path | None = None
    extra_paths: tuple[Path, ...] = ()
    quality: Quality | None = None
    source: ItemRef | None = None
    warnings: tuple[str, ...] = ()
    error_kind: str | None = None

    def to_dict(self) -> dict[str, Any]:
        """Convert to a JSON-compatible dict."""
        return {
            "schema_version": SCHEMA_VERSION,
            "ref": str(self.ref),
            "title": self.title,
            "status": self.status.value,
            "reason": self.reason,
            "path": None if self.path is None else str(self.path),
            "extra_paths": [str(path) for path in self.extra_paths],
            "quality": None if self.quality is None else self.quality.value,
            "source": None if self.source is None else str(self.source),
            "warnings": list(self.warnings),
            **({} if self.error_kind is None else {"error_kind": self.error_kind}),
        }

    @classmethod
    def from_dict(cls, data: object) -> TrackOutcome:
        """Validate and convert a dict made by `to_dict`."""
        reader = Reader(data, "outcome")
        reader.check_schema()
        extra_paths = reader.texts("extra_paths")
        if not all(extra_paths):
            raise reader.error("extra_paths", "expected non-empty paths")
        source = reader.optional_text("source", None)
        return cls(
            ref=ItemRef.parse(reader.text("ref")),
            title=reader.text("title"),
            status=reader.choice("status", OutcomeStatus),
            reason=reader.optional_text("reason"),
            path=reader.optional_path("path"),
            extra_paths=tuple(Path(path) for path in extra_paths),
            quality=reader.optional_choice("quality", Quality),
            source=None if source is None else ItemRef.parse(source),
            warnings=reader.texts("warnings", ()),
            error_kind=reader.optional_text("error_kind", None),
        )


@dataclass(frozen=True, slots=True)
class RunReport:
    """Outcomes of one download request; `cancelled` marks a partial report."""

    request_id: str
    outcomes: tuple[TrackOutcome, ...]
    started_at: datetime
    finished_at: datetime
    cancelled: bool = False
    renames: tuple[tuple[Path, Path], ...] = ()

    def count(self, status: OutcomeStatus) -> int:
        """Number of outcomes with a status."""
        return sum(1 for outcome in self.outcomes if outcome.status is status)

    @property
    def downloaded(self) -> int:
        """Number of downloaded tracks."""
        return self.count(OutcomeStatus.DOWNLOADED)

    @property
    def skipped(self) -> int:
        """Number of skipped tracks."""
        return self.count(OutcomeStatus.SKIPPED)

    @property
    def planned(self) -> int:
        """Number of tracks planned by a dry run."""
        return self.count(OutcomeStatus.PLANNED)

    @property
    def failed(self) -> int:
        """Number of failed tracks and items."""
        return self.count(OutcomeStatus.FAILED)

    @property
    def ok(self) -> bool:
        """Whether nothing failed."""
        return self.failed == 0

    @property
    def duration(self) -> timedelta:
        """Time between start and finish."""
        return self.finished_at - self.started_at

    def to_dict(self) -> dict[str, Any]:
        """Convert to a JSON-compatible dict."""
        return {
            "schema_version": SCHEMA_VERSION,
            "request_id": self.request_id,
            "outcomes": [outcome.to_dict() for outcome in self.outcomes],
            "started_at": self.started_at.isoformat(),
            "finished_at": self.finished_at.isoformat(),
            "cancelled": self.cancelled,
            "renames": [{"from": str(old), "to": str(new)} for old, new in self.renames],
            "downloaded": self.downloaded,
            "skipped": self.skipped,
            "planned": self.planned,
            "failed": self.failed,
        }

    @classmethod
    def from_dict(cls, data: object) -> RunReport:
        """Validate and convert a dict made by `to_dict`; the counts are recomputed."""
        reader = Reader(data, "report")
        reader.check_schema()
        renames = []
        if reader.has("renames"):
            for raw in reader.items("renames"):
                rename = Reader(raw, "rename")
                renames.append((Path(rename.text("from")), Path(rename.text("to"))))
        return cls(
            request_id=reader.text("request_id"),
            outcomes=tuple(TrackOutcome.from_dict(item) for item in reader.items("outcomes")),
            started_at=reader.timestamp("started_at"),
            finished_at=reader.timestamp("finished_at"),
            cancelled=reader.flag("cancelled", default=False),
            renames=tuple(renames),
        )


@dataclass(frozen=True, slots=True)
class MediaIdentity:
    """Download metadata embedded in an audio file."""

    track_id: str
    album_id: str
    release_type: AlbumType
    release_date: date | None
    source: str
    saved_at: datetime
    quality: Quality
    role: MediaRole
    numbered: bool
    codec: str | None = None
    profile: str | None = None
    placement: str | None = None
    bit_depth: int | None = None
    sample_rate: int | None = None
    isrc: str | None = None
    layout_key: str | None = None
    relative_placement: str | None = None
    legacy_naming: tuple[tuple[str, str], ...] = field(default=(), compare=False)


@dataclass(frozen=True, slots=True)
class TidalSession:
    """OAuth session of a Tidal account."""

    access_token: str = field(repr=False)
    refresh_token: str | None = field(repr=False)
    expires_at: datetime
    user_id: str
    country_code: str
    client_id: str | None = None

    def expires_within(self, now: datetime, margin: timedelta) -> bool:
        """Whether the access token expires before `now + margin`."""
        return self.expires_at <= now + margin


@dataclass(frozen=True, slots=True)
class SpotifySession:
    """OAuth session of a Spotify account; `authorized_at` is when the user approved the login."""

    access_token: str = field(repr=False)
    refresh_token: str = field(repr=False)
    expires_at: datetime
    authorized_at: datetime
    client_id: str

    @property
    def login_expires_at(self) -> datetime:
        """Approximate time after which Spotify requires a new login."""
        return self.authorized_at + SPOTIFY_LOGIN_LIFETIME

    def expires_within(self, now: datetime, margin: timedelta) -> bool:
        """Whether the access token expires before `now + margin`."""
        return self.expires_at <= now + margin


@dataclass(frozen=True, slots=True)
class SpotifyLogin:
    """Pending Spotify login; the user approves it at `authorization_url`."""

    authorization_url: str = field(repr=False)
    redirect_uri: str
    state: str = field(repr=False)
    code_verifier: str = field(repr=False)


@dataclass(frozen=True, slots=True)
class DeviceLogin:
    """Pending device-code login shown to the user."""

    verification_url: str
    user_code: str
    device_code: str = field(repr=False)
    interval: float
    expires_at: datetime
