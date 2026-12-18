import pytest

from uyerip.services.errors import InvalidInputError
from uyerip.services.models import ItemKind, ItemRef
from uyerip.services.refs import parse_ref, parse_refs

PLAYLIST_ID = "36ea71a8-445e-41a4-82ab-6628c581535d"


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("https://tidal.com/browse/track/303212", ItemRef(ItemKind.TRACK, "303212")),
        ("https://tidal.com/browse/track/303212/u", ItemRef(ItemKind.TRACK, "303212")),
        ("https://tidal.com/browse/album/42/", ItemRef(ItemKind.ALBUM, "42")),
        ("https://tidal.com/album/42/u/", ItemRef(ItemKind.ALBUM, "42")),
        ("http://www.tidal.com/track/7?play=true", ItemRef(ItemKind.TRACK, "7")),
        ("https://listen.tidal.com/album/1/track/2", ItemRef(ItemKind.TRACK, "2")),
        ("https://listen.tidal.com/artist/3555", ItemRef(ItemKind.ARTIST, "3555")),
        ("tidal.com/browse/album/9", ItemRef(ItemKind.ALBUM, "9")),
        ("https://tidal.com/album/1/track", ItemRef(ItemKind.ALBUM, "1")),
        (
            f"https://tidal.com/browse/playlist/{PLAYLIST_ID.upper()}",
            ItemRef(ItemKind.PLAYLIST, PLAYLIST_ID),
        ),
        (
            "https://tidal.com/browse/mix/0123abcdef4567890abcdef12345a",
            ItemRef(ItemKind.MIX, "0123abcdef4567890abcdef12345a"),
        ),
        ("album:123", ItemRef(ItemKind.ALBUM, "123")),
        (" Track : 5 ", ItemRef(ItemKind.TRACK, "5")),
        (f"playlist:{PLAYLIST_ID}", ItemRef(ItemKind.PLAYLIST, PLAYLIST_ID)),
        ("favorites:tracks", ItemRef(ItemKind.FAVORITES, "tracks")),
        ("favorites:ALBUMS", ItemRef(ItemKind.FAVORITES, "albums")),
        (PLAYLIST_ID, ItemRef(ItemKind.PLAYLIST, PLAYLIST_ID)),
    ],
)
def test_parse_ref(text: str, expected: ItemRef) -> None:
    assert parse_ref(text) == expected


def test_bare_id_uses_default_kind() -> None:
    assert parse_ref("123", ItemKind.ALBUM) == ItemRef(ItemKind.ALBUM, "123")


@pytest.mark.parametrize(
    ("text", "message"),
    [
        ("", "Empty reference"),
        ("123", "needs a kind"),
        ("hello world", "Not a Tidal URL or reference"),
        ("https://example.com/track/1", "Not a Tidal URL"),
        ("ftp://tidal.com/track/1", "Not a Tidal URL"),
        ("https://[::1/track/1", "Malformed URL"),
        ("https://tidal.com/browse/video/1", "Unsupported Tidal URL"),
        ("https://tidal.com/browse/track", "Unsupported Tidal URL"),
        ("https://tidal.com/browse/track/u", "Unsupported Tidal URL"),
        ("https://tidal.com/browse/track/abc", "Invalid track ID"),
        ("https://tidal.com/browse/playlist/123", "Invalid playlist ID"),
        ("video:1", "Unknown item kind"),
        ("favorites:artists", "Invalid favorites ID"),
        ("mix:not-a-mix", "Invalid mix ID"),
    ],
)
def test_parse_ref_rejects(text: str, message: str) -> None:
    with pytest.raises(InvalidInputError, match=message):
        parse_ref(text)


def test_parse_refs_skips_blank_lines_and_comments() -> None:
    lines = ["# my list", "", "  album:1  ", "   # indented comment", "2"]

    assert parse_refs(lines, ItemKind.TRACK) == [
        ItemRef(ItemKind.ALBUM, "1"),
        ItemRef(ItemKind.TRACK, "2"),
    ]
