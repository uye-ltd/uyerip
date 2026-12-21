import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from uyerip.config import settings as config
from uyerip.services.errors import InvalidInputError
from uyerip.services.jobs import (
    ArtistOptions,
    ArtworkOptions,
    Codec,
    ConversionMode,
    ConversionOptions,
    DownloadOptions,
    DownloadRequest,
    ItemResolved,
    MetadataOptions,
    ProgressEvent,
    RunFinished,
    TrackFinished,
    TrackProgress,
    TrackStarted,
    event_from_dict,
)
from uyerip.services.models import (
    ItemKind,
    ItemRef,
    OutcomeStatus,
    PlaylistLayout,
    Quality,
    RunReport,
    TrackOutcome,
)
from uyerip.services.naming import LayoutOptions, LayoutRule, NamingOptions

NOW = datetime(2026, 12, 18, 12, 0, tzinfo=UTC)
TRACK_REF = ItemRef(ItemKind.TRACK, "1")
OUTCOME = TrackOutcome(TRACK_REF, "Song", OutcomeStatus.FAILED, reason="not streamable")
REPORT = RunReport("req-1", (OUTCOME,), NOW, NOW)
FULL_OPTIONS = DownloadOptions(
    quality=Quality.HIGH,
    force=True,
    strict_quality=True,
    verification_retries=1,
    output_dir=Path("/srv/music"),
    playlist_layout=PlaylistLayout.LIBRARY,
    album_as_playlist=False,
    renumber=False,
    conversion=ConversionOptions(
        codec=Codec.OPUS,
        mode=ConversionMode.REPLACE,
        lossy_bitrate=192,
        sample_rate=48000,
        bit_depth=24,
        copy_suffix=".opus",
    ),
    dry_run=True,
    max_concurrent=2,
    layout=LayoutOptions(
        track="{title}", rules=(LayoutRule("{artist}/{title}", (("source", "track"),)),)
    ),
    naming=NamingOptions(album_folder="{album}", ascii_only=True, max_name_bytes=100),
    artwork=ArtworkOptions(embed=False, embed_px=640, save=False, save_px=320, file_name="f.jpg"),
    metadata=MetadataOptions(embed_lyrics=False, exclude_tags=("COMMENT",)),
    artist=ArtistOptions(include_eps_singles=False, main_artist_only=True, dedupe_titles=False),
    match_by_title=True,
)


def _json(data: dict[str, Any]) -> dict[str, Any]:
    result: dict[str, Any] = json.loads(json.dumps(data))
    return result


@pytest.mark.parametrize(
    ("codec", "extension", "lossless"),
    [
        (Codec.FLAC, "flac", True),
        (Codec.ALAC, "m4a", True),
        (Codec.MP3, "mp3", False),
        (Codec.AAC, "m4a", False),
        (Codec.OPUS, "opus", False),
        (Codec.VORBIS, "ogg", False),
    ],
)
def test_codec_table(codec: Codec, extension: str, lossless: bool) -> None:
    assert (codec.extension, codec.lossless) == (extension, lossless)


def test_defaults_match_config() -> None:
    assert ArtworkOptions() == ArtworkOptions(**config.ArtworkSettings().model_dump())
    metadata: dict[str, Any] = config.MetadataSettings().model_dump() | {"exclude_tags": ()}
    assert MetadataOptions() == MetadataOptions(**metadata)
    assert ArtistOptions() == ArtistOptions(**config.ArtistSettings().model_dump())
    assert DownloadOptions().max_concurrent == config.DownloadSettings().max_concurrent


@pytest.mark.parametrize(
    ("change", "message"),
    [
        ({"mp3_cbr": True, "lossy_bitrate": 123}, "Unsupported MP3 CBR"),
        ({"mp3_vbr_quality": 10}, "MP3 VBR quality"),
        ({"codec": Codec.FLAC, "mp3_vbr_quality": 3}, "require the MP3 codec"),
        ({"mp3_cbr": True, "mp3_vbr_quality": 3}, "cannot be combined"),
        ({"lossy_bitrate": 0}, "lossy_bitrate"),
        ({"sample_rate": -1}, "sample_rate"),
        ({"bit_depth": 20}, "bit_depth"),
        ({"copy_suffix": "a/b"}, "separators"),
    ],
)
def test_conversion_options_reject(change: dict[str, Any], message: str) -> None:
    with pytest.raises(InvalidInputError, match=message):
        ConversionOptions(**change)


@pytest.mark.parametrize(
    ("change", "message"),
    [
        ({"embed_px": 100}, "Artwork size"),
        ({"save_px": 2000}, "Artwork size"),
        ({"file_name": "a/b.jpg"}, "basename"),
        ({"file_name": ".."}, "basename"),
    ],
)
def test_artwork_options_reject(change: dict[str, Any], message: str) -> None:
    with pytest.raises(InvalidInputError, match=message):
        ArtworkOptions(**change)


def test_request_round_trip() -> None:
    request = DownloadRequest(
        "req-1", (TRACK_REF, ItemRef(ItemKind.FAVORITES, "albums")), FULL_OPTIONS
    )

    data = _json(request.to_dict())

    assert data["refs"] == ["track:1", "favorites:albums"]
    assert DownloadRequest.from_dict(data) == request


def test_audio_format_options_round_trip() -> None:
    options = DownloadOptions(require_flac=True, conversion=ConversionOptions(mp3_vbr_quality=2))

    assert DownloadOptions.from_dict(_json(options.to_dict())) == options
    assert DownloadOptions.from_dict({"conversion": {"codec": "MP3"}}) == DownloadOptions(
        conversion=ConversionOptions()
    )


def test_request_without_options_uses_defaults() -> None:
    data = {"schema_version": 1, "request_id": "r", "refs": ["album:5"]}

    assert DownloadRequest.from_dict(data).options == DownloadOptions()
    assert DownloadRequest.from_dict(data, FULL_OPTIONS).options == FULL_OPTIONS


def test_payload_from_before_spotify_support_loads() -> None:
    data = _json(DownloadRequest("r", (TRACK_REF,)).to_dict())
    del data["options"]["match_by_title"]

    assert DownloadRequest.from_dict(data) == DownloadRequest("r", (TRACK_REF,))


def test_spotify_request_round_trip() -> None:
    text = "spotify:album:4uLU6hMCjMI75M1A2tKUQC"
    request = DownloadRequest("r", (ItemRef.parse(text),))

    data = _json(request.to_dict())

    assert data["refs"] == [text]
    assert DownloadRequest.from_dict(data) == request


def test_partial_options_fill_from_defaults() -> None:
    data = {
        "schema_version": 1,
        "request_id": "r",
        "refs": ["album:5"],
        "options": {
            "quality": "LOW",
            "naming": {"ascii_only": False},
            "conversion": {"lossy_bitrate": 128},
        },
    }

    options = DownloadRequest.from_dict(data, FULL_OPTIONS).options

    assert options.quality is Quality.LOW
    assert options.naming == NamingOptions(album_folder="{album}", max_name_bytes=100)
    assert options.conversion is not None
    assert (options.conversion.codec, options.conversion.lossy_bitrate) == (Codec.OPUS, 128)
    assert options.artwork == FULL_OPTIONS.artwork


def test_partial_option_groups_fill_from_defaults() -> None:
    data = {"metadata": {"credits": False}, "artwork": {"save": True}, "artist": {}}

    options = DownloadOptions.from_dict(data, FULL_OPTIONS)

    assert options.metadata == MetadataOptions(
        embed_lyrics=False, credits=False, exclude_tags=("COMMENT",)
    )
    assert options.artwork.save
    assert options.artwork.save_px == 320
    assert options.artist == FULL_OPTIONS.artist


def test_null_conversion_disables_it() -> None:
    options = DownloadOptions.from_dict({"conversion": None}, FULL_OPTIONS)

    assert options.conversion is None
    assert DownloadOptions.from_dict({"conversion": {}}).conversion == ConversionOptions()


@pytest.mark.parametrize("value", ["append", "chronological"])
def test_singles_numbering_wire_value(value: str) -> None:
    options = DownloadOptions.from_dict({"layout": {"singles_numbering": value}})

    assert options.layout.singles_numbering.value == value
    serialized = options.to_dict()["layout"]["singles_numbering"]
    assert type(serialized) is str
    assert serialized == value


def _request_dict(**change: object) -> dict[str, Any]:
    return _json(DownloadRequest("req-1", (TRACK_REF,), FULL_OPTIONS).to_dict()) | change


@pytest.mark.parametrize(
    ("data", "message"),
    [
        ("not a dict", "expected an object"),
        ({"request_id": "r", "refs": ["track:1"]}, "schema_version"),
        (_request_dict(request_id=""), "non-empty"),
        (_request_dict(refs=[]), "at least one"),
        (_request_dict(refs=["https://tidal.com/track/1"]), "Unknown item kind"),
        (_request_dict(refs="track:1"), "expected a list"),
        (_request_dict(options=[]), "expected an object"),
        (
            _request_dict(options={"layout": {"rules": [{"when": {"source": 1}}]}}),
            "expected condition values",
        ),
        (
            _request_dict(options={"layout": {"singles_numbering": "unknown"}}),
            "Unknown singles numbering",
        ),
        (_request_dict(options={"quality": "LOW", "require_flac": True}), "FLAC requires lossless"),
        (_request_dict(options={"quality": "HI_RES"}), "options.quality"),
        (_request_dict(options={"force": "yes"}), "expected a boolean"),
        (_request_dict(options={"verification_retries": -1}), "must be nonnegative"),
        (_request_dict(options={"max_concurrent": 0}), "max_concurrent must be positive"),
        (_request_dict(options={"output_dir": ""}), "non-empty path"),
        (_request_dict(options={"conversion": {"codec": "WAV"}}), "conversion.codec"),
        (_request_dict(options={"conversion": {"sample_rate": "x"}}), "expected an integer"),
        (_request_dict(options={"naming": {"max_name_bytes": True}}), "expected an integer"),
        (_request_dict(options={"naming": {"album_folder": "{nope}"}}), "Unknown field"),
        (_request_dict(options={"artwork": {"embed_px": 1}}), "Artwork size"),
        (_request_dict(options={"metadata": {"exclude_tags": [1]}}), "list of strings"),
        (_request_dict(options={"artist": {"dedupe_titles": None}}), "expected a boolean"),
    ],
)
def test_request_from_dict_rejects(data: object, message: str) -> None:
    with pytest.raises(InvalidInputError, match=message):
        DownloadRequest.from_dict(data)


@pytest.mark.parametrize(
    "event",
    [
        ItemResolved("req-1", ItemRef(ItemKind.ALBUM, "5"), "Album", 12),
        TrackStarted("req-1", TRACK_REF, "Song"),
        TrackProgress("req-1", TRACK_REF, 1024, 4096),
        TrackProgress("req-1", TRACK_REF, 1024),
        TrackFinished("req-1", OUTCOME),
        RunFinished(REPORT),
    ],
)
def test_event_round_trip(event: ProgressEvent) -> None:
    data = _json(event.to_dict())

    assert data["type"] == event.TYPE
    assert data["request_id"] == "req-1"
    assert event_from_dict(data) == event


@pytest.mark.parametrize(
    ("data", "message"),
    [
        ({"schema_version": 1, "type": "paused", "request_id": "r"}, "unknown event type"),
        ({"schema_version": 1, "type": "track_started", "request_id": "r"}, "missing"),
        (
            RunFinished(REPORT).to_dict() | {"request_id": "other"},
            "differs",
        ),
        (
            TrackProgress("r", TRACK_REF, 1).to_dict() | {"total": 1.5},
            "expected an integer",
        ),
    ],
)
def test_event_from_dict_rejects(data: dict[str, Any], message: str) -> None:
    with pytest.raises(InvalidInputError, match=message):
        event_from_dict(data)


def test_copy_suffix_is_limited_in_bytes() -> None:
    ConversionOptions(copy_suffix="é" * 16)
    with pytest.raises(InvalidInputError, match="copy_suffix"):
        ConversionOptions(copy_suffix="é" * 17)
