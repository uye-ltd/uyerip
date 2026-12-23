from dataclasses import replace
from datetime import date
from pathlib import Path

import pytest

from uyerip.config import settings as config
from uyerip.services import naming
from uyerip.services.errors import InvalidInputError
from uyerip.services.models import (
    Album,
    AlbumRef,
    AlbumType,
    Artist,
    ItemKind,
    ItemRef,
    Playlist,
    PlaylistContext,
    PlaylistLayout,
    Quality,
    Track,
)
from uyerip.services.naming import (
    NamingOptions,
    TrackPlacement,
    album_fields,
    render,
    resolve_collision,
    sanitize_component,
    track_location,
    truncate_bytes,
    uses_field,
)

ROOT = Path("/music")
ALBUM = Album(
    id="10",
    title="Abbey Road",
    artists=(Artist("1", "The Beatles"),),
    albumartist="The Beatles",
    release_date=date(1969, 9, 26),
    tracktotal=17,
    disctotal=2,
    quality=Quality.LOSSLESS,
    explicit=True,
    version="Remastered",
)
TRACK = Track(
    id="20",
    title="Come Together",
    artists=(Artist("1", "The Beatles"),),
    artist="The Beatles",
    album=AlbumRef("10", "Abbey Road"),
    tracknumber=1,
    discnumber=2,
)
PLAYLIST = Playlist(
    id="36ea71a8-445e-41a4-82ab-6628c581535d",
    title="Road: Trip",
    owner="me",
    tracks_count=30,
)
PLAYLIST_REF = ItemRef(ItemKind.PLAYLIST, PLAYLIST.id)


def test_field_sets_match_config() -> None:
    assert naming.ALBUM_FIELDS == config.ALBUM_FIELDS
    assert naming.TRACK_FIELDS == config.TRACK_FIELDS
    assert naming.PLAYLIST_FIELDS == config.PLAYLIST_FIELDS
    assert naming.LAYOUT_FIELDS == config.LAYOUT_FIELDS
    assert naming.LAYOUT_CONDITIONS == config.LAYOUT_CONDITIONS


def test_options_defaults_match_config() -> None:
    naming_settings = config.NamingSettings()
    download_settings = config.DownloadSettings()
    options = NamingOptions()

    assert options.album_folder == naming_settings.album_folder
    assert options.track_file == naming_settings.track_file
    assert options.playlist_folder == naming_settings.playlist_folder
    assert options.ascii_only == naming_settings.ascii_only
    assert options.max_name_bytes == naming_settings.max_name_bytes
    assert options.disc_subdirectories == download_settings.disc_subdirectories
    assert options.singles_in_album_folder == download_settings.singles_in_album_folder


@pytest.mark.parametrize(
    ("change", "message"),
    [
        ({"album_folder": "{title}"}, "Unknown field 'title'"),
        ({"track_file": "{"}, "Malformed name template"),
        ({"playlist_folder": "{}"}, "Unknown field ''"),
        ({"max_name_bytes": 10}, "between 32 and 255"),
    ],
)
def test_options_reject_bad_values(change: dict[str, str | int], message: str) -> None:
    with pytest.raises(InvalidInputError, match=message):
        NamingOptions(**change)  # type: ignore[arg-type]  # Mixed value types per key.


def test_fields_cover_the_declared_sets() -> None:
    placement = TrackPlacement(TRACK, ALBUM)

    assert set(album_fields(ALBUM)) == naming.ALBUM_FIELDS
    assert set(naming.track_fields(placement)) == naming.TRACK_FIELDS
    assert set(naming.playlist_fields(PLAYLIST)) == naming.PLAYLIST_FIELDS


def test_album_fields_values() -> None:
    fields = album_fields(ALBUM)

    assert fields["album"] == "Abbey Road (Remastered)"
    assert (fields["year"], fields["date"]) == ("1969", "1969-09-26")
    assert (fields["quality"], fields["bit_depth"], fields["sample_rate"]) == (
        "LOSSLESS",
        16,
        44100,
    )
    assert fields["explicit"] == "E"


def test_album_fields_with_unknown_values() -> None:
    album = Album(id="1", title="T", artists=(), albumartist="")
    fields = album_fields(album, Quality.HIGH)

    assert (fields["year"], fields["date"], fields["explicit"]) == ("", "", "")
    assert (fields["quality"], fields["bit_depth"], fields["sample_rate"]) == ("HIGH", "", "")
    assert album_fields(album)["quality"] == ""


def test_render_reports_bad_templates() -> None:
    assert render("{tracknumber:02d}", {"tracknumber": 3}) == "03"
    with pytest.raises(InvalidInputError, match="Cannot render"):
        render("{title:02d}", {"title": "x"})
    with pytest.raises(InvalidInputError, match="Cannot render"):
        render("{missing}", {})


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        ("AC/DC: Live?", "AC_DC_ Live_"),
        ('a\\b*c"d<e>f|g', "a_b_c_d_e_f_g"),
        ("tab\there\x00", "tabhere"),
        ("  trailing dots... ", "trailing dots"),
        ("...", "_"),
        ("", "_"),
        ("..", "_"),
        ("con", "_con"),
        ("NUL.txt", "_NUL.txt"),
        ("COM1", "_COM1"),
        ("Console", "Console"),
        ("Cafe\u0301", "Caf\u00e9"),
    ],
)
def test_sanitize_component(name: str, expected: str) -> None:
    assert sanitize_component(name) == expected


def test_sanitize_component_ascii_only() -> None:
    assert sanitize_component("Café Motörhead", ascii_only=True) == "Cafe Motorhead"
    assert sanitize_component("Кино", ascii_only=True) == "_"


def test_truncate_bytes_keeps_suffix_and_whole_characters() -> None:
    assert truncate_bytes("short", 32, ".flac") == "short.flac"
    assert truncate_bytes("ééééé", 9, ".m3u8") == "éé.m3u8"
    assert truncate_bytes("日本語", 7) == "日本"
    assert truncate_bytes("ab. cd", 4) == "ab"
    assert truncate_bytes("日本", 2) == "_"


def test_truncate_bytes_rejects_suffix_longer_than_limit() -> None:
    with pytest.raises(InvalidInputError, match="does not fit"):
        truncate_bytes("a", 5, ".flac")


def test_resolve_collision() -> None:
    path = Path("/music/a.flac")

    assert resolve_collision(path, set()) == path
    assert resolve_collision(path, {"/music/a.flac"}) == Path("/music/a (2).flac")
    taken = {"/music/a.flac", "/music/a (2).flac"}
    assert resolve_collision(path, taken) == Path("/music/a (3).flac")


def test_album_track_location_with_disc_directory() -> None:
    directory, stem = track_location(ROOT, TrackPlacement(TRACK, ALBUM), NamingOptions())

    assert directory == ROOT / "The Beatles - 1969 - Abbey Road (Remastered)" / "Disc 2"
    assert stem == "01. The Beatles - Come Together"


def test_track_location_without_disc_directory() -> None:
    options = NamingOptions(disc_subdirectories=False)

    directory, _ = track_location(ROOT, TrackPlacement(TRACK, ALBUM), options)

    assert directory == ROOT / "The Beatles - 1969 - Abbey Road (Remastered)"


def test_single_track_location() -> None:
    single = Album(id="2", title="S", artists=(), albumartist="X", type=AlbumType.SINGLE)
    placement = TrackPlacement(TRACK, single)

    assert track_location(ROOT, placement, NamingOptions())[0] == ROOT
    in_folder = NamingOptions(singles_in_album_folder=True, album_folder="{album}")
    assert track_location(ROOT, placement, in_folder)[0] == ROOT / "S"


def test_playlist_folder_layout_renumbers() -> None:
    context = PlaylistContext(PLAYLIST, PLAYLIST_REF, position=12)

    directory, stem = track_location(
        ROOT, TrackPlacement(TRACK, ALBUM, playlist=context), NamingOptions()
    )

    assert directory == ROOT / "Road_ Trip"
    assert stem == "12. The Beatles - Come Together"


def test_playlist_folder_layout_keeps_numbers() -> None:
    context = PlaylistContext(PLAYLIST, PLAYLIST_REF, position=12, renumber=False)

    _, stem = track_location(ROOT, TrackPlacement(TRACK, ALBUM, playlist=context), NamingOptions())

    assert stem == "01. The Beatles - Come Together"


def test_playlist_library_layout_uses_album_folder() -> None:
    context = PlaylistContext(PLAYLIST, PLAYLIST_REF, position=12, layout=PlaylistLayout.LIBRARY)

    directory, stem = track_location(
        ROOT, TrackPlacement(TRACK, ALBUM, playlist=context), NamingOptions()
    )

    assert directory.parent == ROOT / "The Beatles - 1969 - Abbey Road (Remastered)"
    assert stem.startswith("01. ")


def test_track_stem_leaves_room_for_extension() -> None:
    long_track = Track(
        id="1",
        title="ж" * 200,
        artists=(),
        artist="A",
        album=AlbumRef("10", "Abbey Road"),
    )
    options = NamingOptions(max_name_bytes=64)

    _, stem = track_location(ROOT, TrackPlacement(long_track, ALBUM), options)

    assert len(stem.encode()) <= 64 - naming.STEM_RESERVE_BYTES


def test_stem_reserve_covers_part_extension_and_collision() -> None:
    options = NamingOptions(track_file="{title}", max_name_bytes=255)
    long_track = replace(TRACK, title="x" * 400)

    _, stem = track_location(ROOT, TrackPlacement(long_track, ALBUM), options)

    longest = f"{stem} (99).part.flac"
    assert len(longest.encode()) <= 255


def test_extra_reserve_shortens_stem() -> None:
    options = NamingOptions(track_file="{title}", max_name_bytes=255)
    long_track = replace(TRACK, title="x" * 400)
    placement = TrackPlacement(long_track, ALBUM)

    _, plain = track_location(ROOT, placement, options)
    _, reserved = track_location(ROOT, placement, options, extra_reserve=9)

    assert len(plain.encode()) - len(reserved.encode()) == 9


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        ("album", "The Beatles/1969 - Abbey Road (Remastered)/Disc 2/01. Come Together"),
        ("track", "The Beatles - Come Together"),
        ("favorites:tracks", "The Beatles - Come Together"),
    ],
)
def test_builtin_layout(source: str, expected: str) -> None:
    path, numbered = naming.layout_path(
        ROOT,
        TrackPlacement(TRACK, ALBUM),
        NamingOptions(),
        naming.LayoutOptions(),
        source=source,
        extension="flac",
    )

    assert path == ROOT / expected
    assert not numbered


def test_layout_path_does_no_io(monkeypatch: pytest.MonkeyPatch) -> None:
    def fail(*args: object, **kwargs: object) -> None:
        raise AssertionError("layout_path touched the filesystem")

    with monkeypatch.context() as patch:
        for name in ("resolve", "stat", "lstat", "exists", "iterdir"):
            patch.setattr(Path, name, fail)
        path, _ = naming.layout_path(
            ROOT,
            TrackPlacement(TRACK, ALBUM),
            NamingOptions(),
            naming.LayoutOptions(),
            source="album",
            extension="flac",
        )

    assert path.is_relative_to(ROOT)


def test_codec_rule_precedes_extension_rule() -> None:
    layout = naming.LayoutOptions(
        track="Fallback/{title}",
        rules=(
            naming.LayoutRule("{codec}/{title}", (("codec", "ALAC"),)),
            naming.LayoutRule("M4A/{title}", (("ext", "m4a"),)),
        ),
    )
    path, numbered = naming.layout_path(
        ROOT,
        TrackPlacement(TRACK, ALBUM),
        NamingOptions(),
        layout,
        source="album",
        extension="m4a",
        codec="alac",
    )

    assert path == ROOT / "ALAC" / TRACK.title
    assert not numbered


def test_builtin_single_layout_is_numbered() -> None:
    placement = TrackPlacement(TRACK, replace(ALBUM, type=AlbumType.SINGLE))
    path, numbered = naming.layout_path(
        ROOT,
        placement,
        NamingOptions(),
        naming.LayoutOptions(),
        source="album",
        extension="flac",
        sequence=3,
    )

    assert path == ROOT / "The Beatles" / "Singles" / "03. Come Together"
    assert numbered


def test_select_template_declines_legacy_rules_requiring_disc_count() -> None:
    layout = naming.LayoutOptions(
        track="{title}",
        rules=(
            naming.LayoutRule("Disc {discnumber}/{title}", (("multi_disc", True),)),
            naming.LayoutRule("Tracks/{title}"),
        ),
    )

    assert naming.select_template(layout, {}) is None
    assert naming.select_template(layout, {"multi_disc": True}) == "Disc {discnumber}/{title}"
    assert naming.select_template(layout, {"multi_disc": False}) == "Tracks/{title}"


@pytest.mark.parametrize(
    ("template", "expected"),
    [
        ("{composer} - {title}", True),
        ("{composer!s:>8}", True),
        ("{title:{composer}}", True),
        ("composer - {title}", False),
        ("{{composer}} {title}", False),
        ("{composer_id}/{title}", False),
    ],
)
def test_uses_field(template: str, expected: bool) -> None:
    assert uses_field(template, "composer") is expected
