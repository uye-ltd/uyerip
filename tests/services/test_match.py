from dataclasses import replace

import pytest

from tests.services.fakes import ARTIST, GUEST, FakeCatalog, FakeSpotify, spotify_id
from uyerip.services.errors import NotFoundError
from uyerip.services.match import (
    Match,
    Matcher,
    isrc_key,
    rank_albums,
    rank_tracks,
    strip_featured,
    upc_key,
)
from uyerip.services.models import (
    AlbumCandidate,
    SpotifyAlbum,
    SpotifyArtist,
    SpotifyTrack,
    TrackCandidate,
)

ISRC = "USABC2000001"
UPC = "012345678905"
TRACK = SpotifyTrack(
    id=spotify_id(1),
    title="Song (feat. Guest)",
    artists=("Artist", "Guest"),
    isrc=ISRC,
    duration=180.4,
    explicit=True,
    album_title="Album",
    album_tracktotal=2,
)
CANDIDATE = TrackCandidate(
    id="1",
    title="Song",
    artists=(ARTIST,),
    album_id="10",
    album_title="Album",
    album_tracktotal=2,
    duration=180,
    explicit=True,
)
ALBUM = SpotifyAlbum(spotify_id(10), "Album", ("Artist",), upc=UPC, tracktotal=2)
ALBUM_CANDIDATE = AlbumCandidate("10", "Album", (ARTIST,), tracktotal=2, upc=UPC)


@pytest.fixture
def catalog() -> FakeCatalog:
    return FakeCatalog()


@pytest.fixture
def spotify() -> FakeSpotify:
    return FakeSpotify()


def matcher(catalog: FakeCatalog, spotify: FakeSpotify, *, by_title: bool = False) -> Matcher:
    return Matcher(catalog, spotify, by_title=by_title)


def test_tracks_rank_by_each_criterion_in_order() -> None:
    ordered = [
        CANDIDATE,
        replace(CANDIDATE, id="2"),
        replace(CANDIDATE, id="10"),
        replace(CANDIDATE, id="3", duration=170),
        replace(CANDIDATE, id="4", explicit=False),
        replace(CANDIDATE, id="5", album_tracktotal=20),
        replace(CANDIDATE, id="6", album_title="Greatest Hits"),
        replace(CANDIDATE, id="7", streamable=False),
    ]

    assert rank_tracks(TRACK, reversed(ordered)) == ordered


def test_albums_rank_by_each_criterion_in_order() -> None:
    ordered = [
        ALBUM_CANDIDATE,
        replace(ALBUM_CANDIDATE, id="11"),
        replace(ALBUM_CANDIDATE, id="3", tracktotal=3),
        replace(ALBUM_CANDIDATE, id="4", title="Album (Deluxe)"),
        replace(ALBUM_CANDIDATE, id="5", streamable=False),
    ]

    assert rank_albums(ALBUM, reversed(ordered)) == ordered


@pytest.mark.parametrize(
    ("title", "expected"),
    [
        ("Song (feat. A & B)", "Song"),
        ("Song [ft. A] - Remix", "Song - Remix"),
        ("Song feat. A - Live", "Song - Live"),
        ("Song ft A (Live)", "Song (Live)"),
        ("Song Featuring A", "Song"),
        ("Feather Left", "Feather Left"),
        ("Aircraft (Live)", "Aircraft (Live)"),
    ],
)
def test_strip_featured(title: str, expected: str) -> None:
    assert strip_featured(title) == expected


@pytest.mark.parametrize(
    ("isrc", "expected"),
    [("us-abc-20-00001", ISRC), (ISRC, ISRC), (None, None), ("", None), ("USABC", None)],
)
def test_isrc_key(isrc: str | None, expected: str | None) -> None:
    assert isrc_key(isrc) == expected


@pytest.mark.parametrize(
    ("upc", "expected"),
    [
        (UPC, UPC),
        ("12345678905", UPC),
        ("00012345678905", UPC),
        ("5012345678900", "5012345678900"),
        (None, None),
        ("abc", None),
        ("123", None),
    ],
)
def test_upc_key(upc: str | None, expected: str | None) -> None:
    assert upc_key(upc) == expected


async def test_track_by_isrc(catalog: FakeCatalog, spotify: FakeSpotify) -> None:
    catalog.by_isrc[ISRC] = [replace(CANDIDATE, id="9", album_title="Hits"), CANDIDATE]

    found = await matcher(catalog, spotify).track(replace(TRACK, isrc=ISRC.lower()))

    assert found == Match("1", "Song")


@pytest.mark.parametrize("isrc", [None, "USABC2000009"])
async def test_unmatched_track_names_the_song(
    catalog: FakeCatalog, spotify: FakeSpotify, isrc: str | None
) -> None:
    catalog.track_hits = [CANDIDATE]
    message = f'No Tidal match for "Song .*" by Artist, Guest .ISRC {isrc or "unknown"}'

    with pytest.raises(NotFoundError, match=message):
        await matcher(catalog, spotify).track(replace(TRACK, isrc=isrc))

    assert not any(key.startswith("search") for key in catalog.calls)


async def test_track_by_title_warns(catalog: FakeCatalog, spotify: FakeSpotify) -> None:
    catalog.track_hits = [
        replace(CANDIDATE, id="2", title="Song (Live)"),
        replace(CANDIDATE, id="3", artists=(GUEST, ARTIST), album_title="Hits"),
        CANDIDATE,
    ]

    found = await matcher(catalog, spotify, by_title=True).track(replace(TRACK, isrc=None))

    assert found.id == "1"
    assert found.warnings == ('Matched by title instead of ISRC: "Song" by Artist (Tidal ID 1)',)
    assert catalog.calls["search_tracks:Artist Song"] == 1


@pytest.mark.parametrize(
    "hit",
    [
        replace(CANDIDATE, title="Song (Live)"),
        replace(CANDIDATE, artists=(replace(ARTIST, name="Other"),)),
        replace(CANDIDATE, artists=()),
        replace(CANDIDATE, duration=183),
    ],
)
async def test_title_match_needs_every_criterion(
    catalog: FakeCatalog, spotify: FakeSpotify, hit: TrackCandidate
) -> None:
    catalog.track_hits = [hit]

    with pytest.raises(NotFoundError):
        await matcher(catalog, spotify, by_title=True).track(TRACK)


async def test_titles_without_letters_do_not_match(
    catalog: FakeCatalog, spotify: FakeSpotify
) -> None:
    catalog.track_hits = [replace(CANDIDATE, title="...")]

    with pytest.raises(NotFoundError):
        await matcher(catalog, spotify, by_title=True).track(replace(TRACK, title="???"))


async def test_album_by_upc(catalog: FakeCatalog, spotify: FakeSpotify) -> None:
    catalog.by_upc = [
        replace(ALBUM_CANDIDATE, id="1", upc="999999999999"),
        replace(ALBUM_CANDIDATE, id="20", tracktotal=9),
        replace(ALBUM_CANDIDATE, upc=UPC.lstrip("0")),
    ]

    found = await matcher(catalog, spotify).album(replace(ALBUM, upc=f"0{UPC}"))

    assert found == Match("10", "Album")
    assert catalog.calls[f"find_albums:{UPC}"] == 1


def _album_tracks(catalog: FakeCatalog, spotify: FakeSpotify) -> SpotifyAlbum:
    """Six tracks on album 10; the first one is also on compilation 20 and single 30."""
    for number in range(1, 7):
        isrc = f"USABC200000{number}"
        spotify.tracks[spotify_id(number)] = replace(TRACK, id=spotify_id(number), isrc=isrc)
        catalog.by_isrc[isrc] = [replace(CANDIDATE, id=str(number), album_tracktotal=6)]
    catalog.by_isrc[ISRC][:0] = [
        replace(CANDIDATE, id="21", album_id="20", album_tracktotal=6),
        replace(CANDIDATE, id="31", album_id="30", album_tracktotal=1),
    ]
    track_ids = tuple(spotify.tracks)
    return replace(ALBUM, upc=None, tracktotal=6, track_ids=track_ids)


async def test_album_by_the_isrcs_of_its_first_tracks(
    catalog: FakeCatalog, spotify: FakeSpotify
) -> None:
    album = _album_tracks(catalog, spotify)

    found = await matcher(catalog, spotify).album(album)

    assert found == Match("10", "Album")
    assert len(spotify.calls) == 5


@pytest.mark.parametrize("case", ["missing isrc", "unknown isrc", "other length", "no tracks"])
async def test_album_by_isrcs_needs_all_tracks_and_the_same_length(
    catalog: FakeCatalog, spotify: FakeSpotify, case: str
) -> None:
    album = _album_tracks(catalog, spotify)
    match case:
        case "missing isrc":
            spotify.tracks[spotify_id(2)] = replace(TRACK, isrc=None)
        case "unknown isrc":
            del catalog.by_isrc["USABC2000002"]
        case "other length":
            album = replace(album, tracktotal=7)
        case _:
            album = replace(album, track_ids=())

    with pytest.raises(NotFoundError, match=r'for album "Album" by Artist \(UPC unknown'):
        await matcher(catalog, spotify).album(album)


async def test_album_by_title(catalog: FakeCatalog, spotify: FakeSpotify) -> None:
    catalog.album_hits = [
        replace(ALBUM_CANDIDATE, id="1", tracktotal=3),
        replace(ALBUM_CANDIDATE, id="2", artists=(GUEST,)),
        replace(ALBUM_CANDIDATE, id="3", title="Album II"),
        ALBUM_CANDIDATE,
    ]

    found = await matcher(catalog, spotify, by_title=True).album(ALBUM)

    assert found.id == "10"
    assert "Matched by title instead of UPC" in found.warnings[0]

    catalog.album_hits.pop()
    with pytest.raises(NotFoundError):
        await matcher(catalog, spotify, by_title=True).album(ALBUM)


def _artist(name: str, *upcs: str | None) -> SpotifyArtist:
    releases = tuple(replace(ALBUM, upc=upc) for upc in upcs)
    return SpotifyArtist(spotify_id(7), name, releases)


async def test_artist_is_credited_on_most_releases(
    catalog: FakeCatalog, spotify: FakeSpotify
) -> None:
    other = "111111111117"
    catalog.by_upc = [
        ALBUM_CANDIDATE,
        replace(ALBUM_CANDIDATE, id="11", artists=(GUEST,)),
        replace(ALBUM_CANDIDATE, id="12", artists=(GUEST,)),
        replace(ALBUM_CANDIDATE, id="13", upc=other),
    ]

    found = await matcher(catalog, spotify).artist(_artist("Renamed", UPC, other, None))

    assert found == ARTIST.id
    assert catalog.calls[f"find_albums:{UPC},{other}"] == 1


async def test_one_release_needs_an_equal_name(catalog: FakeCatalog, spotify: FakeSpotify) -> None:
    catalog.by_upc = [ALBUM_CANDIDATE]
    matching = matcher(catalog, spotify)

    assert await matching.artist(_artist("ARTIST", UPC)) == ARTIST.id
    with pytest.raises(NotFoundError, match="only one release matched, by 'Artist'"):
        await matching.artist(_artist("Renamed", UPC))


async def test_artist_tie_and_missing_releases_fail(
    catalog: FakeCatalog, spotify: FakeSpotify
) -> None:
    matching = matcher(catalog, spotify)

    with pytest.raises(NotFoundError, match="none of the checked releases"):
        await matching.artist(_artist("Artist", None))
    catalog.by_upc = [replace(ALBUM_CANDIDATE, artists=(ARTIST, GUEST))]
    with pytest.raises(NotFoundError, match=r"several artists: Artist \(7\), Guest \(8\)"):
        await matching.artist(_artist("Renamed", UPC))


@pytest.mark.parametrize(("name", "expected"), [("ARTIST", ARTIST.id), ("Guest", GUEST.id)])
async def test_artist_tie_is_resolved_by_name(
    catalog: FakeCatalog, spotify: FakeSpotify, name: str, expected: str
) -> None:
    catalog.by_upc = [replace(ALBUM_CANDIDATE, artists=(ARTIST, GUEST))]

    assert await matcher(catalog, spotify).artist(_artist(name, UPC)) == expected


async def test_artist_tie_of_namesakes_fails(catalog: FakeCatalog, spotify: FakeSpotify) -> None:
    catalog.by_upc = [replace(ALBUM_CANDIDATE, artists=(ARTIST, replace(GUEST, name="artist")))]

    with pytest.raises(NotFoundError, match="several artists"):
        await matcher(catalog, spotify).artist(_artist("Artist", UPC))
