import pytest

from uyerip.services.errors import InvalidInputError
from uyerip.services.models import ItemKind, ItemRef, Service
from uyerip.services.refs import parse_ref, parse_refs

PLAYLIST_ID = "36ea71a8-445e-41a4-82ab-6628c581535d"
SPOTIFY_ID = "4uLU6hMCjMI75M1A2tKUQC"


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


@pytest.mark.parametrize(
    ("text", "kind"),
    [
        (f"https://open.spotify.com/track/{SPOTIFY_ID}", ItemKind.TRACK),
        (f"open.spotify.com/album/{SPOTIFY_ID}/", ItemKind.ALBUM),
        (f"https://open.spotify.com/intl-pt-BR/artist/{SPOTIFY_ID}", ItemKind.ARTIST),
        (f"https://open.spotify.com/embed/playlist/{SPOTIFY_ID}?si=x&nd=1", ItemKind.PLAYLIST),
        (f"https://open.spotify.com/user/me/playlist/{SPOTIFY_ID}", ItemKind.PLAYLIST),
        (f"https://open.spotify.com/album/{SPOTIFY_ID}?highlight=spotify:track:1", ItemKind.ALBUM),
        (f"spotify:track:{SPOTIFY_ID}", ItemKind.TRACK),
        (f" Spotify:Playlist:{SPOTIFY_ID} ", ItemKind.PLAYLIST),
        (f"spotify:user:me:playlist:{SPOTIFY_ID}", ItemKind.PLAYLIST),
    ],
)
def test_parse_spotify_ref(text: str, kind: ItemKind) -> None:
    assert parse_ref(text) == ItemRef(kind, SPOTIFY_ID, Service.SPOTIFY)


def test_bare_id_uses_default_kind() -> None:
    assert parse_ref("123", ItemKind.ALBUM) == ItemRef(ItemKind.ALBUM, "123")


@pytest.mark.parametrize(
    ("text", "message"),
    [
        ("", "Empty reference"),
        ("123", "needs a kind"),
        ("hello world", "Not a Tidal or Spotify URL or reference"),
        ("https://example.com/track/1", "Not a Tidal or Spotify URL"),
        ("ftp://tidal.com/track/1", "Not a Tidal or Spotify URL"),
        ("https://[::1/track/1", "Malformed URL"),
        ("https://tidal.com/browse/video/1", "Unsupported Tidal URL"),
        ("https://tidal.com/browse/track", "Unsupported Tidal URL"),
        ("https://tidal.com/browse/track/u", "Unsupported Tidal URL"),
        ("https://tidal.com/browse/track/abc", "Invalid track ID"),
        ("https://tidal.com/browse/playlist/123", "Invalid playlist ID"),
        ("video:1", "Unknown item kind"),
        ("favorites:artists", "Invalid favorites ID"),
        ("mix:not-a-mix", "Invalid mix ID"),
        ("https://spotify.link/abc", "short links are not supported"),
        (f"https://open.spotify.com/episode/{SPOTIFY_ID}", "Unsupported Spotify link"),
        (f"spotify:show:{SPOTIFY_ID}", "Unsupported Spotify link"),
        ("https://open.spotify.com/", "Unsupported Spotify link"),
        ("https://open.spotify.com/track", "Unsupported Spotify link"),
        ("https://open.spotify.com/track/303212", "Invalid Spotify track ID"),
        (f"spotify:mix:{SPOTIFY_ID}", "Unsupported Spotify link"),
        (f"track:{SPOTIFY_ID}", "Invalid track ID"),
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
