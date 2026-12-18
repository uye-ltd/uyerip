from collections.abc import Callable
from datetime import date
from typing import Any

import pytest

from uyerip.adapters.tidal.schemas import (
    AlbumModel,
    ArtistModel,
    LyricsModel,
    PlaylistModel,
    TrackModel,
    album_hit,
    artist_hit,
    playlist_hit,
    restriction_reason,
    to_album,
    to_lyrics,
    to_playlist,
    to_quality,
    to_track,
    track_hit,
)
from uyerip.services.models import AlbumType, ItemKind, Quality

type Load = Callable[[str], dict[str, Any]]


def test_track_mapping(load_fixture: Load) -> None:
    track = to_track(TrackModel.model_validate(load_fixture("track")))

    assert track.id == "90000001"
    assert track.title == "Example Song (Remastered 2019)"
    assert track.artist == "Example Artist, Guest Singer"
    assert track.album.cover_id == "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee"
    assert (track.tracknumber, track.discnumber, track.duration) == (3, 1, 245)
    assert track.isrc == "XX0000000001"
    assert track.explicit
    assert track.quality is Quality.LOSSLESS
    assert track.streamable


def test_track_falls_back_to_single_artist(load_fixture: Load) -> None:
    data: dict[str, Any] = load_fixture("track") | {
        "artists": [],
        "streamReady": False,
        "isrc": None,
    }

    track = to_track(TrackModel.model_validate(data))

    assert track.artist == "Example Artist"
    assert not track.streamable
    assert track.isrc is None


def test_album_mapping(load_fixture: Load) -> None:
    album = to_album(AlbumModel.model_validate(load_fixture("album")))

    assert album.release_date == date(2019, 5, 10)
    assert album.year == 2019
    assert (album.tracktotal, album.disctotal) == (12, 2)
    assert album.copyright == "(P) 2019 Example Records"
    assert album.quality is Quality.LOSSLESS
    assert album.type is AlbumType.ALBUM


def test_album_with_nulls(load_fixture: Load) -> None:
    album = to_album(AlbumModel.model_validate(load_fixture("album_nulls")))

    assert album.copyright is None
    assert album.cover_id is None
    assert album.release_date is None
    assert album.upc is None
    assert album.quality is None
    assert album.title == "Sparse Single (Live)"
    assert album.albumartist == "Solo Act"
    assert album.type is AlbumType.SINGLE


def test_unknown_album_type_is_album(load_fixture: Load) -> None:
    data: dict[str, Any] = load_fixture("album") | {"type": "BOXSET", "artists": [], "artist": None}

    album = to_album(AlbumModel.model_validate(data))

    assert album.type is AlbumType.ALBUM
    assert album.artists == ()


def test_playlist_mapping(load_fixture: Load) -> None:
    playlist = to_playlist(PlaylistModel.model_validate(load_fixture("playlist")))

    assert playlist.id == "0f1e2d3c-4b5a-6978-8796-a5b4c3d2e1f0"
    assert playlist.owner == "listener"
    assert playlist.tracks_count == 150
    assert playlist.cover_id == "66666666-7777-8888-9999-000000000000"


def test_playlist_without_creator_name(load_fixture: Load) -> None:
    data = load_fixture("playlist") | {"creator": {"id": 0}, "squareImage": None}

    playlist = to_playlist(PlaylistModel.model_validate(data))

    assert playlist.owner is None
    assert playlist.cover_id == "11111111-2222-3333-4444-555555555555"


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("LOW", Quality.LOW),
        ("HIGH", Quality.HIGH),
        ("HI_RES", Quality.LOSSLESS),
        (None, None),
        ("DOLBY_ATMOS", None),
    ],
)
def test_quality(value: str | None, expected: Quality | None) -> None:
    assert to_quality(value) is expected


def test_lyrics(load_fixture: Load) -> None:
    lyrics = to_lyrics(LyricsModel.model_validate(load_fixture("lyrics")))

    assert lyrics is not None
    assert lyrics.plain == "First line\nSecond line"
    assert lyrics.synced is not None
    assert lyrics.synced.startswith("[00:01.00]")
    assert to_lyrics(LyricsModel(lyrics=" ", subtitles=None)) is None


@pytest.mark.parametrize(
    ("code", "reason"),
    [
        ("UserNotAllowedInCountry", "User not allowed in country"),
        ("NotStreamable", "Not streamable"),
        ("x", "x"),
    ],
)
def test_restriction_reason(code: str, reason: str) -> None:
    assert restriction_reason(code) == reason


def test_search_hits(load_fixture: Load) -> None:
    track = track_hit(TrackModel.model_validate(load_fixture("track")))
    album = album_hit(AlbumModel.model_validate(load_fixture("album")))
    artist = artist_hit(ArtistModel.model_validate(load_fixture("artist")))
    playlist = playlist_hit(PlaylistModel.model_validate(load_fixture("playlist")))

    assert str(track.ref) == "track:90000001"
    assert track.subtitle == "Example Artist, Guest Singer — Example Album"
    assert (album.ref.kind, album.year, album.subtitle) == (ItemKind.ALBUM, 2019, "Example Artist")
    assert (str(artist.ref), artist.title) == ("artist:7000001", "Example Artist")
    assert playlist.ref.id == "0f1e2d3c-4b5a-6978-8796-a5b4c3d2e1f0"
    assert playlist.subtitle == "listener"
