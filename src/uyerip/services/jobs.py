from dataclasses import dataclass, field
from enum import StrEnum
from pathlib import Path
from typing import Any, ClassVar, Final

from uyerip.services._serial import SCHEMA_VERSION, Reader
from uyerip.services.errors import InvalidInputError
from uyerip.services.models import (
    ItemRef,
    PlaylistLayout,
    Quality,
    RunReport,
    TrackOutcome,
)
from uyerip.services.naming import (
    MAX_COPY_SUFFIX_BYTES,
    LayoutOptions,
    LayoutRule,
    NamingOptions,
    SinglesNumbering,
)

ARTWORK_SIZES: Final = (80, 160, 320, 640, 1280)


class Codec(StrEnum):
    """Conversion target codec."""

    FLAC = "FLAC"
    ALAC = "ALAC"
    MP3 = "MP3"
    AAC = "AAC"
    OPUS = "OPUS"
    VORBIS = "VORBIS"

    @property
    def extension(self) -> str:
        """File extension without the dot."""
        return _CODEC_EXTENSIONS[self]

    @property
    def lossless(self) -> bool:
        """Whether the codec is lossless."""
        return self in {Codec.FLAC, Codec.ALAC}


_CODEC_EXTENSIONS: Final = {
    Codec.FLAC: "flac",
    Codec.ALAC: "m4a",
    Codec.MP3: "mp3",
    Codec.AAC: "m4a",
    Codec.OPUS: "opus",
    Codec.VORBIS: "ogg",
}
_MP3_CBR_RATES: Final = frozenset(
    {8, 16, 24, 32, 40, 48, 56, 64, 80, 96, 112, 128, 144, 160, 192, 224, 256, 320}
)
_MAX_MP3_VBR_QUALITY: Final = 9


class ConversionMode(StrEnum):
    """What happens to the original after conversion."""

    COPY = "copy"
    REPLACE = "replace"


@dataclass(frozen=True, slots=True)
class ConversionOptions:
    """Post-download conversion; mirrors the `conversion` settings without `enabled`."""

    codec: Codec = Codec.MP3
    mode: ConversionMode = ConversionMode.COPY
    lossy_bitrate: int = 320
    sample_rate: int | None = None
    bit_depth: int | None = None
    copy_suffix: str = ""
    mp3_cbr: bool = False
    mp3_vbr_quality: int | None = None

    def __post_init__(self) -> None:
        if self.lossy_bitrate <= 0:
            raise InvalidInputError(f"lossy_bitrate must be positive, got {self.lossy_bitrate}")
        self._validate_mp3_encoding()
        if self.sample_rate is not None and self.sample_rate <= 0:
            raise InvalidInputError(f"sample_rate must be positive, got {self.sample_rate}")
        if self.bit_depth not in {None, 16, 24}:
            raise InvalidInputError(f"bit_depth must be 16 or 24, got {self.bit_depth}")
        if len(self.copy_suffix.encode()) > MAX_COPY_SUFFIX_BYTES:
            raise InvalidInputError(
                f"copy_suffix must be at most {MAX_COPY_SUFFIX_BYTES} bytes: {self.copy_suffix!r}"
            )
        if "/" in self.copy_suffix or "\\" in self.copy_suffix:
            raise InvalidInputError(
                f"copy_suffix must not contain separators: {self.copy_suffix!r}"
            )

    def _validate_mp3_encoding(self) -> None:
        quality = self.mp3_vbr_quality
        if self.mp3_cbr and self.lossy_bitrate not in _MP3_CBR_RATES:
            raise InvalidInputError(f"Unsupported MP3 CBR bitrate: {self.lossy_bitrate} kbps")
        if quality is not None and not 0 <= quality <= _MAX_MP3_VBR_QUALITY:
            raise InvalidInputError(f"MP3 VBR quality must be between 0 and {_MAX_MP3_VBR_QUALITY}")
        if (self.mp3_cbr or quality is not None) and self.codec is not Codec.MP3:
            raise InvalidInputError("MP3 encoding options require the MP3 codec")
        if self.mp3_cbr and quality is not None:
            raise InvalidInputError("MP3 CBR and VBR cannot be combined")

    def to_dict(self) -> dict[str, Any]:
        """Convert to a JSON-compatible dict."""
        return {
            "codec": self.codec.value,
            "mode": self.mode.value,
            "lossy_bitrate": self.lossy_bitrate,
            "sample_rate": self.sample_rate,
            "bit_depth": self.bit_depth,
            "copy_suffix": self.copy_suffix,
            "mp3_cbr": self.mp3_cbr,
            "mp3_vbr_quality": self.mp3_vbr_quality,
        }

    @classmethod
    def from_dict(
        cls, data: object, defaults: ConversionOptions | None = None
    ) -> ConversionOptions:
        """Validate a dict; missing keys take values from `defaults`."""
        base = defaults or cls()
        reader = Reader(data, "conversion")
        return cls(
            codec=reader.choice("codec", Codec, base.codec),
            mode=reader.choice("mode", ConversionMode, base.mode),
            lossy_bitrate=reader.integer("lossy_bitrate", base.lossy_bitrate),
            sample_rate=reader.optional_integer("sample_rate", base.sample_rate),
            bit_depth=reader.optional_integer("bit_depth", base.bit_depth),
            copy_suffix=reader.text("copy_suffix", base.copy_suffix),
            mp3_cbr=reader.flag("mp3_cbr", base.mp3_cbr),
            mp3_vbr_quality=reader.optional_integer("mp3_vbr_quality", base.mp3_vbr_quality),
        )


@dataclass(frozen=True, slots=True)
class ArtworkOptions:
    """Cover art handling; mirrors the `artwork` settings."""

    embed: bool = True
    embed_px: int = 1280
    save: bool = True
    save_px: int = 1280
    file_name: str = "cover.jpg"

    def __post_init__(self) -> None:
        for size in (self.embed_px, self.save_px):
            if size not in ARTWORK_SIZES:
                raise InvalidInputError(f"Artwork size must be one of {ARTWORK_SIZES}, got {size}")
        if self.file_name in {"", ".", ".."} or "/" in self.file_name or "\\" in self.file_name:
            raise InvalidInputError(f"Cover file name must be a basename: {self.file_name!r}")


@dataclass(frozen=True, slots=True)
class MetadataOptions:
    """Tags and sidecars; mirrors the `metadata` settings."""

    embed_lyrics: bool = True
    credits: bool = True
    replaygain: bool = True
    exclude_tags: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class ArtistOptions:
    """Discography filters; mirrors the `artist` settings."""

    include_eps_singles: bool = True
    main_artist_only: bool = False
    dedupe_titles: bool = True


@dataclass(frozen=True, slots=True)
class DownloadOptions:
    """Per-request download behavior; the runtime builds the defaults from settings."""

    quality: Quality = Quality.LOSSLESS
    force: bool = False
    strict_quality: bool = False
    verification_retries: int = 2
    output_dir: Path | None = None
    playlist_layout: PlaylistLayout = PlaylistLayout.FOLDER
    album_as_playlist: bool = True
    renumber: bool = True
    conversion: ConversionOptions | None = None
    dry_run: bool = False
    max_concurrent: int = 6
    layout: LayoutOptions = field(default_factory=LayoutOptions)
    naming: NamingOptions = field(default_factory=NamingOptions)
    artwork: ArtworkOptions = field(default_factory=ArtworkOptions)
    metadata: MetadataOptions = field(default_factory=MetadataOptions)
    artist: ArtistOptions = field(default_factory=ArtistOptions)
    require_flac: bool = False
    verify_existing: bool = True
    match_by_title: bool = False

    def __post_init__(self) -> None:
        if self.verification_retries < 0:
            raise InvalidInputError("verification_retries must be nonnegative")
        if self.max_concurrent < 1:
            raise InvalidInputError(f"max_concurrent must be positive, got {self.max_concurrent}")
        if self.require_flac and self.quality is not Quality.LOSSLESS:
            raise InvalidInputError("FLAC requires lossless stream quality")

    def to_dict(self) -> dict[str, Any]:
        """Convert to a JSON-compatible dict."""
        return {
            "quality": self.quality.value,
            "force": self.force,
            "strict_quality": self.strict_quality,
            "verification_retries": self.verification_retries,
            "output_dir": None if self.output_dir is None else str(self.output_dir),
            "playlist_layout": self.playlist_layout.value,
            "album_as_playlist": self.album_as_playlist,
            "renumber": self.renumber,
            "conversion": None if self.conversion is None else self.conversion.to_dict(),
            "dry_run": self.dry_run,
            "max_concurrent": self.max_concurrent,
            "layout": {
                "enabled": self.layout.enabled,
                "track": self.layout.track,
                "rules": [
                    {"track": rule.track, "when": dict(rule.when)} for rule in self.layout.rules
                ],
                "singles_numbering": self.layout.singles_numbering.value,
            },
            "naming": _naming_to_dict(self.naming),
            "artwork": _artwork_to_dict(self.artwork),
            "metadata": _metadata_to_dict(self.metadata),
            "artist": _artist_to_dict(self.artist),
            "require_flac": self.require_flac,
            "verify_existing": self.verify_existing,
            "match_by_title": self.match_by_title,
        }

    @classmethod
    def from_dict(cls, data: object, defaults: DownloadOptions | None = None) -> DownloadOptions:
        """Validate a dict; missing keys, also in nested groups, take values from `defaults`."""
        base = defaults or cls()
        reader = Reader(data, "options")
        return cls(
            quality=reader.choice("quality", Quality, base.quality),
            force=reader.flag("force", base.force),
            strict_quality=reader.flag("strict_quality", base.strict_quality),
            verification_retries=reader.integer("verification_retries", base.verification_retries),
            output_dir=reader.optional_path("output_dir", base.output_dir),
            playlist_layout=reader.choice("playlist_layout", PlaylistLayout, base.playlist_layout),
            album_as_playlist=reader.flag("album_as_playlist", base.album_as_playlist),
            renumber=reader.flag("renumber", base.renumber),
            conversion=_conversion_from(reader, base.conversion),
            dry_run=reader.flag("dry_run", base.dry_run),
            max_concurrent=reader.integer("max_concurrent", base.max_concurrent),
            layout=_layout_from(reader, base.layout),
            naming=_naming_from(reader, base.naming),
            artwork=_artwork_from(reader, base.artwork),
            metadata=_metadata_from(reader, base.metadata),
            artist=_artist_from(reader, base.artist),
            require_flac=reader.flag("require_flac", base.require_flac),
            verify_existing=reader.flag("verify_existing", base.verify_existing),
            match_by_title=reader.flag("match_by_title", base.match_by_title),
        )


def _layout_from(parent: Reader, base: LayoutOptions) -> LayoutOptions:
    if not parent.has("layout"):
        return base
    reader = parent.child("layout")
    rules = base.rules
    if reader.has("rules"):
        parsed = []
        for raw in reader.items("rules"):
            rule = Reader(raw, "layout rule")
            conditions = rule.get("when")
            if not isinstance(conditions, dict) or any(
                not isinstance(key, str) or not isinstance(value, (str, bool))
                for key, value in conditions.items()
            ):
                raise reader.error("rules", "expected condition values")
            parsed.append(LayoutRule(rule.text("track"), tuple(conditions.items())))
        rules = tuple(parsed)
    return LayoutOptions(
        reader.flag("enabled", base.enabled),
        reader.optional_text("track", base.track),
        rules,
        SinglesNumbering.parse(reader.text("singles_numbering", base.singles_numbering.value)),
    )


def _conversion_from(reader: Reader, base: ConversionOptions | None) -> ConversionOptions | None:
    if not reader.has("conversion"):
        return base
    value = reader.get("conversion")
    return None if value is None else ConversionOptions.from_dict(value, base)


def _naming_to_dict(options: NamingOptions) -> dict[str, Any]:
    return {
        "album_folder": options.album_folder,
        "track_file": options.track_file,
        "playlist_folder": options.playlist_folder,
        "ascii_only": options.ascii_only,
        "max_name_bytes": options.max_name_bytes,
        "disc_subdirectories": options.disc_subdirectories,
        "singles_in_album_folder": options.singles_in_album_folder,
    }


def _naming_from(parent: Reader, base: NamingOptions) -> NamingOptions:
    if not parent.has("naming"):
        return base
    reader = parent.child("naming")
    return NamingOptions(
        album_folder=reader.text("album_folder", base.album_folder),
        track_file=reader.text("track_file", base.track_file),
        playlist_folder=reader.text("playlist_folder", base.playlist_folder),
        ascii_only=reader.flag("ascii_only", base.ascii_only),
        max_name_bytes=reader.integer("max_name_bytes", base.max_name_bytes),
        disc_subdirectories=reader.flag("disc_subdirectories", base.disc_subdirectories),
        singles_in_album_folder=reader.flag(
            "singles_in_album_folder",
            base.singles_in_album_folder,
        ),
    )


def _artwork_to_dict(options: ArtworkOptions) -> dict[str, Any]:
    return {
        "embed": options.embed,
        "embed_px": options.embed_px,
        "save": options.save,
        "save_px": options.save_px,
        "file_name": options.file_name,
    }


def _artwork_from(parent: Reader, base: ArtworkOptions) -> ArtworkOptions:
    if not parent.has("artwork"):
        return base
    reader = parent.child("artwork")
    return ArtworkOptions(
        embed=reader.flag("embed", base.embed),
        embed_px=reader.integer("embed_px", base.embed_px),
        save=reader.flag("save", base.save),
        save_px=reader.integer("save_px", base.save_px),
        file_name=reader.text("file_name", base.file_name),
    )


def _metadata_to_dict(options: MetadataOptions) -> dict[str, Any]:
    return {
        "embed_lyrics": options.embed_lyrics,
        "credits": options.credits,
        "replaygain": options.replaygain,
        "exclude_tags": list(options.exclude_tags),
    }


def _metadata_from(parent: Reader, base: MetadataOptions) -> MetadataOptions:
    if not parent.has("metadata"):
        return base
    reader = parent.child("metadata")
    return MetadataOptions(
        embed_lyrics=reader.flag("embed_lyrics", base.embed_lyrics),
        credits=reader.flag("credits", base.credits),
        replaygain=reader.flag("replaygain", base.replaygain),
        exclude_tags=reader.texts("exclude_tags", base.exclude_tags),
    )


def _artist_to_dict(options: ArtistOptions) -> dict[str, Any]:
    return {
        "include_eps_singles": options.include_eps_singles,
        "main_artist_only": options.main_artist_only,
        "dedupe_titles": options.dedupe_titles,
    }


def _artist_from(parent: Reader, base: ArtistOptions) -> ArtistOptions:
    if not parent.has("artist"):
        return base
    reader = parent.child("artist")
    return ArtistOptions(
        include_eps_singles=reader.flag("include_eps_singles", base.include_eps_singles),
        main_artist_only=reader.flag("main_artist_only", base.main_artist_only),
        dedupe_titles=reader.flag("dedupe_titles", base.dedupe_titles),
    )


def _refs_from(reader: Reader) -> tuple[ItemRef, ...]:
    refs = tuple(ItemRef.parse(text) for text in reader.texts("refs"))
    if not refs:
        raise reader.error("refs", "expected at least one reference")
    return refs


@dataclass(frozen=True, slots=True)
class DownloadRequest:
    """One unit of work for any interface: references to download and how."""

    request_id: str
    refs: tuple[ItemRef, ...]
    options: DownloadOptions = field(default_factory=DownloadOptions)

    def to_dict(self) -> dict[str, Any]:
        """Convert to a JSON-compatible dict; references use the `kind:id` form."""
        return {
            "schema_version": SCHEMA_VERSION,
            "request_id": self.request_id,
            "refs": [str(ref) for ref in self.refs],
            "options": self.options.to_dict(),
        }

    @classmethod
    def from_dict(cls, data: object, defaults: DownloadOptions | None = None) -> DownloadRequest:
        """Validate a dict; missing option keys take values from `defaults`."""
        reader = Reader(data, "request")
        reader.check_schema()
        request_id = reader.text("request_id")
        if not request_id:
            raise reader.error("request_id", "expected a non-empty string")
        base = defaults or DownloadOptions()
        options = (
            DownloadOptions.from_dict(reader.get("options"), base)
            if reader.has("options")
            else base
        )
        return cls(request_id=request_id, refs=_refs_from(reader), options=options)


@dataclass(frozen=True, slots=True)
class ItemResolved:
    """A reference was resolved into tracks."""

    TYPE: ClassVar[str] = "item_resolved"

    request_id: str
    ref: ItemRef
    title: str
    track_count: int

    def to_dict(self) -> dict[str, Any]:
        """Convert to a JSON-compatible dict."""
        return _event_dict(
            self.TYPE,
            self.request_id,
            ref=str(self.ref),
            title=self.title,
            track_count=self.track_count,
        )


@dataclass(frozen=True, slots=True)
class TrackStarted:
    """A track download started."""

    TYPE: ClassVar[str] = "track_started"

    request_id: str
    ref: ItemRef
    title: str

    def to_dict(self) -> dict[str, Any]:
        """Convert to a JSON-compatible dict."""
        return _event_dict(self.TYPE, self.request_id, ref=str(self.ref), title=self.title)


@dataclass(frozen=True, slots=True)
class TrackProgress:
    """Bytes received for a track; `total` is None when unknown."""

    TYPE: ClassVar[str] = "track_progress"

    request_id: str
    ref: ItemRef
    received: int
    total: int | None = None

    def to_dict(self) -> dict[str, Any]:
        """Convert to a JSON-compatible dict."""
        return _event_dict(
            self.TYPE,
            self.request_id,
            ref=str(self.ref),
            received=self.received,
            total=self.total,
        )


@dataclass(frozen=True, slots=True)
class TrackFinished:
    """A track finished with an outcome."""

    TYPE: ClassVar[str] = "track_finished"

    request_id: str
    outcome: TrackOutcome

    def to_dict(self) -> dict[str, Any]:
        """Convert to a JSON-compatible dict."""
        return _event_dict(self.TYPE, self.request_id, outcome=self.outcome.to_dict())


@dataclass(frozen=True, slots=True)
class RunFinished:
    """A request finished."""

    TYPE: ClassVar[str] = "run_finished"

    report: RunReport

    @property
    def request_id(self) -> str:
        """ID of the finished request."""
        return self.report.request_id

    def to_dict(self) -> dict[str, Any]:
        """Convert to a JSON-compatible dict."""
        return _event_dict(self.TYPE, self.request_id, report=self.report.to_dict())


type ProgressEvent = ItemResolved | TrackStarted | TrackProgress | TrackFinished | RunFinished


def _event_dict(event_type: str, request_id: str, **fields: object) -> dict[str, Any]:
    return {"schema_version": SCHEMA_VERSION, "type": event_type, "request_id": request_id} | fields


def event_from_dict(data: object) -> ProgressEvent:
    """Validate and convert a dict made by an event's `to_dict`."""
    reader = Reader(data, "event")
    reader.check_schema()
    event_type = reader.text("type")
    request_id = reader.text("request_id")
    match event_type:
        case ItemResolved.TYPE:
            return ItemResolved(
                request_id,
                ItemRef.parse(reader.text("ref")),
                reader.text("title"),
                reader.integer("track_count"),
            )
        case TrackStarted.TYPE:
            return TrackStarted(request_id, ItemRef.parse(reader.text("ref")), reader.text("title"))
        case TrackProgress.TYPE:
            return TrackProgress(
                request_id,
                ItemRef.parse(reader.text("ref")),
                reader.integer("received"),
                reader.optional_integer("total"),
            )
        case TrackFinished.TYPE:
            return TrackFinished(request_id, TrackOutcome.from_dict(reader.get("outcome")))
        case RunFinished.TYPE:
            report = RunReport.from_dict(reader.get("report"))
            if report.request_id != request_id:
                raise reader.error("report", "request_id differs from the event's")
            return RunFinished(report)
        case _:
            raise reader.error("type", f"unknown event type {event_type!r}")
