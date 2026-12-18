from pathlib import Path
from typing import Any

import pytest

from uyerip.config import Settings
from uyerip.runtime import OptionOverrides, default_options, resolve_options
from uyerip.runtime.options import parse_conversion_spec
from uyerip.services.errors import InvalidInputError
from uyerip.services.jobs import Codec, ConversionMode
from uyerip.services.models import PlaylistLayout, Quality


def settings_from(**sections: dict[str, Any]) -> Settings:
    return Settings.model_validate(sections)


def test_default_options_follow_settings(tmp_path: Path) -> None:
    settings = settings_from(
        tidal={"quality": "HIGH"},
        downloads={"folder": tmp_path, "max_concurrent": 3, "disc_subdirectories": False},
        naming={"album_folder": "{album}", "ascii_only": True, "max_name_bytes": 100},
        playlists={"layout": "library", "album_as_playlist": False, "renumber": False},
        artist={"main_artist_only": True},
        artwork={"embed_px": 640, "file_name": "front.jpg"},
        metadata={"credits": False, "exclude_tags": ["isrc"]},
        database={"enabled": False},
    )

    options = default_options(settings)

    assert options.quality is Quality.HIGH
    assert options.output_dir == tmp_path
    assert options.max_concurrent == 3
    assert options.use_db is False
    assert options.playlist_layout is PlaylistLayout.LIBRARY
    assert (options.album_as_playlist, options.renumber) == (False, False)
    assert options.naming.album_folder == "{album}"
    assert options.naming.ascii_only is True
    assert options.naming.max_name_bytes == 100
    assert options.naming.disc_subdirectories is False
    assert options.artist.main_artist_only is True
    assert (options.artwork.embed_px, options.artwork.file_name) == (640, "front.jpg")
    assert options.metadata.credits is False
    assert options.metadata.exclude_tags == ("isrc",)
    assert options.conversion is None
    assert options.force is False
    assert options.dry_run is False


def test_default_options_enable_conversion_from_settings() -> None:
    settings = settings_from(
        conversion={
            "enabled": True,
            "codec": "OPUS",
            "mode": "replace",
            "lossy_bitrate": 128,
            "sample_rate": 48000,
            "bit_depth": 16,
            "copy_suffix": " [opus]",
        }
    )

    conversion = default_options(settings).conversion

    assert conversion is not None
    assert conversion.codec is Codec.OPUS
    assert conversion.mode is ConversionMode.REPLACE
    assert (conversion.lossy_bitrate, conversion.sample_rate, conversion.bit_depth) == (
        128,
        48000,
        16,
    )
    assert conversion.copy_suffix == " [opus]"


def test_resolve_without_overrides_returns_defaults() -> None:
    settings = Settings()

    assert resolve_options(settings) == default_options(settings)
    assert resolve_options(settings, OptionOverrides()) == default_options(settings)


def test_resolve_applies_direct_overrides(tmp_path: Path) -> None:
    overrides = OptionOverrides(
        quality=Quality.LOW,
        output_dir=tmp_path,
        force=True,
        use_db=False,
        playlist_layout=PlaylistLayout.LIBRARY,
        album_as_playlist=False,
        renumber=False,
        dry_run=True,
    )

    options = resolve_options(Settings(), overrides)

    assert options.quality is Quality.LOW
    assert options.output_dir == tmp_path
    assert options.force is True
    assert options.use_db is False
    assert options.playlist_layout is PlaylistLayout.LIBRARY
    assert (options.album_as_playlist, options.renumber) == (False, False)
    assert options.dry_run is True


def test_resolve_keeps_explicit_false_over_default() -> None:
    settings = settings_from(playlists={"renumber": True})

    assert resolve_options(settings, OptionOverrides(renumber=False)).renumber is False


@pytest.mark.parametrize(
    ("spec", "codec", "bitrate"),
    [("opus", Codec.OPUS, None), ("MP3:192", Codec.MP3, 192), (" flac ", Codec.FLAC, None)],
)
def test_parse_conversion_spec(spec: str, codec: Codec, bitrate: int | None) -> None:
    assert parse_conversion_spec(spec) == (codec, bitrate)


@pytest.mark.parametrize(
    ("spec", "message"),
    [("wav", "Unknown codec"), ("mp3:fast", "Bitrate must be a number")],
)
def test_parse_conversion_spec_rejects_bad_input(spec: str, message: str) -> None:
    with pytest.raises(InvalidInputError, match=message):
        parse_conversion_spec(spec)


def test_convert_override_takes_settings_for_the_rest() -> None:
    settings = settings_from(
        conversion={"lossy_bitrate": 256, "mode": "replace", "sample_rate": 44100}
    )

    conversion = resolve_options(settings, OptionOverrides(convert="opus")).conversion

    assert conversion is not None
    assert conversion.codec is Codec.OPUS
    assert conversion.lossy_bitrate == 256
    assert conversion.mode is ConversionMode.REPLACE
    assert conversion.sample_rate == 44100


def test_convert_override_with_bitrate_and_mode() -> None:
    overrides = OptionOverrides(convert="aac:96", conversion_mode=ConversionMode.COPY)

    conversion = resolve_options(Settings(), overrides).conversion

    assert conversion is not None
    assert (conversion.codec, conversion.lossy_bitrate) == (Codec.AAC, 96)
    assert conversion.mode is ConversionMode.COPY


def test_mp3_preset_is_a_320_copy() -> None:
    settings = settings_from(conversion={"codec": "OPUS", "mode": "replace", "lossy_bitrate": 96})

    conversion = resolve_options(settings, OptionOverrides(mp3_preset=True)).conversion

    assert conversion is not None
    assert (conversion.codec, conversion.lossy_bitrate) == (Codec.MP3, 320)
    assert conversion.mode is ConversionMode.COPY


def test_mp3_preset_accepts_replace_mode() -> None:
    overrides = OptionOverrides(mp3_preset=True, conversion_mode=ConversionMode.REPLACE)

    conversion = resolve_options(Settings(), overrides).conversion

    assert conversion is not None
    assert conversion.mode is ConversionMode.REPLACE


def test_mp3_preset_conflicts_with_convert() -> None:
    with pytest.raises(InvalidInputError, match="preset cannot be combined"):
        resolve_options(Settings(), OptionOverrides(mp3_preset=True, convert="opus"))


def test_mode_changes_the_conversion_that_settings_enable() -> None:
    settings = settings_from(conversion={"enabled": True, "codec": "FLAC"})

    conversion = resolve_options(
        settings, OptionOverrides(conversion_mode=ConversionMode.REPLACE)
    ).conversion

    assert conversion is not None
    assert (conversion.codec, conversion.mode) == (Codec.FLAC, ConversionMode.REPLACE)


def test_mode_without_conversion_is_rejected() -> None:
    with pytest.raises(InvalidInputError, match="needs a conversion"):
        resolve_options(Settings(), OptionOverrides(conversion_mode=ConversionMode.COPY))


def test_zero_bitrate_is_rejected() -> None:
    with pytest.raises(InvalidInputError, match="lossy_bitrate"):
        resolve_options(Settings(), OptionOverrides(convert="mp3:0"))
