from pathlib import Path
from typing import Any

import pytest

from uyerip.config import Settings
from uyerip.runtime import OptionOverrides, default_options, resolve_options
from uyerip.services.errors import InvalidInputError
from uyerip.services.jobs import Codec, ConversionMode
from uyerip.services.models import PlaylistLayout, Quality
from uyerip.services.naming import SinglesNumbering


def settings_from(**sections: dict[str, Any]) -> Settings:
    return Settings.model_validate(sections)


def test_default_options_follow_settings(tmp_path: Path) -> None:
    settings = settings_from(
        tidal={"quality": "HIGH"},
        downloads={
            "folder": tmp_path,
            "max_concurrent": 3,
            "disc_subdirectories": False,
            "verify_existing": False,
        },
        naming={"album_folder": "{album}", "ascii_only": True, "max_name_bytes": 100},
        playlists={"layout": "library", "album_as_playlist": False, "renumber": False},
        artist={"main_artist_only": True},
        artwork={"embed_px": 640, "file_name": "front.jpg"},
        metadata={"credits": False, "exclude_tags": ["isrc"]},
    )

    options = default_options(settings)

    assert options.quality is Quality.HIGH
    assert options.output_dir == tmp_path
    assert options.max_concurrent == 3
    assert options.verify_existing is False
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


def test_resolve_without_overrides_returns_defaults() -> None:
    settings = Settings()

    assert resolve_options(settings) == default_options(settings)
    assert resolve_options(settings, OptionOverrides()) == default_options(settings)


def test_resolve_applies_direct_overrides(tmp_path: Path) -> None:
    overrides = OptionOverrides(
        quality=Quality.LOW,
        output_dir=tmp_path,
        force=True,
        playlist_layout=PlaylistLayout.LIBRARY,
        album_as_playlist=False,
        renumber=False,
        dry_run=True,
    )

    options = resolve_options(Settings(), overrides)

    assert options.quality is Quality.LOW
    assert options.strict_quality
    assert options.output_dir == tmp_path
    assert options.force is True
    assert options.playlist_layout is PlaylistLayout.LIBRARY
    assert (options.album_as_playlist, options.renumber) == (False, False)
    assert options.dry_run is True


def test_resolve_keeps_explicit_false_over_default() -> None:
    settings = settings_from(playlists={"renumber": True})

    assert resolve_options(settings, OptionOverrides(renumber=False)).renumber is False


@pytest.mark.parametrize(
    ("spec", "flac", "mode", "cbr", "vbr_quality"),
    [
        ("c:192", False, ConversionMode.REPLACE, True, None),
        ("v:2", True, ConversionMode.COPY, False, 2),
    ],
)
def test_mp3_conversion(
    spec: str, flac: bool, mode: ConversionMode, cbr: bool, vbr_quality: int | None
) -> None:
    options = resolve_options(Settings(), OptionOverrides(mp3=spec, flac=flac))
    assert options.conversion is not None
    assert options.conversion.codec is Codec.MP3
    assert options.conversion.mode is mode
    assert options.conversion.mp3_cbr is cbr
    assert options.conversion.mp3_vbr_quality == vbr_quality
    assert options.require_flac is flac


@pytest.mark.parametrize("spec", ["MP3:192", "c:", "v:fast", "c:0", "v:10"])
def test_invalid_mp3_encoding(spec: str) -> None:
    with pytest.raises(InvalidInputError):
        resolve_options(Settings(), OptionOverrides(mp3=spec))


def test_layout_rules_override_legacy_naming() -> None:
    settings = settings_from(
        naming={"album_folder": "{album}"},
        layout={
            "rules": [{"when": {"codec": "FLAC"}, "track": "Lossless/{title}"}],
            "singles_numbering": "chronological",
        },
    )

    options = default_options(settings)

    assert options.layout.enabled
    assert options.layout.singles_numbering is SinglesNumbering.CHRONOLOGICAL
    assert options.layout.rules[0].track == "Lossless/{title}"


def test_match_by_title_follows_settings_and_override() -> None:
    enabled = settings_from(spotify={"match_by_title": True})

    assert default_options(settings_from()).match_by_title is False
    assert resolve_options(enabled).match_by_title is True
    assert resolve_options(enabled, OptionOverrides(match_by_title=False)).match_by_title is False
