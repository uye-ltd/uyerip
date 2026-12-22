from dataclasses import replace
from pathlib import Path

import pytest

from tests.services.fakes import (
    ARTIST,
    GUEST,
    FakeCatalog,
    FakeSpotify,
    Harness,
    make_album,
    make_track,
    spotify_id,
)
from uyerip.services.download import download
from uyerip.services.errors import (
    AuthRequiredError,
    NotFoundError,
    SpotifyApiError,
    SpotifyAuthRequiredError,
)
from uyerip.services.jobs import ArtistOptions, DownloadOptions, DownloadRequest
from uyerip.services.models import (
    AlbumCandidate,
    ItemKind,
    ItemRef,
    OutcomeStatus,
    RunReport,
    Service,
    SpotifyAlbum,
    SpotifyArtist,
    SpotifyEntry,
    SpotifyPlaylist,
    SpotifyTrack,
    TrackCandidate,
)
from uyerip.services.naming import LayoutOptions
from uyerip.services.resolve import MATCH_CONCURRENCY, PLAYLIST_CHUNK, ResolvedItem, Resolver

ROOT = Path("/music")
UPC = "012345678905"
TRACK_REF = ItemRef(ItemKind.TRACK, spotify_id(1), Service.SPOTIFY)
ALBUM_REF = ItemRef(ItemKind.ALBUM, spotify_id(10), Service.SPOTIFY)
ARTIST_REF = ItemRef(ItemKind.ARTIST, spotify_id(7), Service.SPOTIFY)
PLAYLIST_REF = ItemRef(ItemKind.PLAYLIST, spotify_id(99), Service.SPOTIFY)
WARNING = 'Matched by title instead of ISRC: "Song 1" by Artist (Tidal ID 1)'


def isrc(number: int) -> str:
    return f"USABC20{number:05d}"


@pytest.fixture
def catalog() -> FakeCatalog:
    return FakeCatalog()


@pytest.fixture
def spotify(catalog: FakeCatalog) -> FakeSpotify:
    """Spotify and Tidal hold the same album of two tracks."""
    spotify = FakeSpotify()
    album = make_album()
    catalog.add_album(album, [make_track("1", album, 1), make_track("2", album, 2)])
    add_tracks(catalog, spotify, 2)
    spotify.albums[ALBUM_REF.id] = SpotifyAlbum(
        ALBUM_REF.id, "Album", ("Artist",), upc=UPC, tracktotal=2
    )
    catalog.by_upc = [AlbumCandidate("10", "Album", (ARTIST,), tracktotal=2, upc=UPC)]
    return spotify


def add_tracks(catalog: FakeCatalog, spotify: FakeSpotify, count: int) -> None:
    for number in range(1, count + 1):
        title = f"Song {number}"
        spotify.tracks[spotify_id(number)] = SpotifyTrack(
            spotify_id(number), title, ("Artist",), isrc=isrc(number), duration=180
        )
        catalog.by_isrc[isrc(number)] = [
            TrackCandidate(str(number), title, (ARTIST,), "10", "Album", 2, duration=180)
        ]
        catalog.tracks[str(number)] = make_track(str(number), make_album(), number)


async def resolve(
    catalog: FakeCatalog,
    spotify: FakeSpotify | None,
    *refs: ItemRef,
    options: DownloadOptions | None = None,
) -> list[ResolvedItem]:
    resolver = Resolver(catalog, options or DownloadOptions(output_dir=ROOT), spotify)
    try:
        return [item async for item in resolver.resolve_all(refs)]
    finally:
        resolver.close()


async def test_track_resolves_like_the_tidal_track(
    catalog: FakeCatalog, spotify: FakeSpotify
) -> None:
    [tidal] = await resolve(catalog, None, ItemRef(ItemKind.TRACK, "1"))
    [item] = await resolve(catalog, spotify, TRACK_REF)

    assert item.ref == tidal.ref
    assert item.jobs == (replace(tidal.jobs[0], source=TRACK_REF),)


async def test_album_resolves_like_the_tidal_album(
    catalog: FakeCatalog, spotify: FakeSpotify
) -> None:
    [tidal] = await resolve(catalog, None, ItemRef(ItemKind.ALBUM, "10"))
    [item] = await resolve(catalog, spotify, ALBUM_REF)

    assert item == replace(tidal, jobs=tuple(replace(job, source=ALBUM_REF) for job in tidal.jobs))


async def test_spotify_refs_fail_without_a_port(catalog: FakeCatalog, spotify: FakeSpotify) -> None:
    failed, ok = await resolve(catalog, None, PLAYLIST_REF, ItemRef(ItemKind.TRACK, "1"))

    [outcome] = failed.failed
    assert (outcome.ref, outcome.source) == (PLAYLIST_REF, PLAYLIST_REF)
    assert outcome.error_kind == "SpotifyAuthRequiredError"
    assert "UYERIP_SPOTIFY__CLIENT_ID" in (outcome.reason or "")
    assert len(ok.jobs) == 1


async def test_artist_filters_use_the_tidal_id(catalog: FakeCatalog, spotify: FakeSpotify) -> None:
    guested = replace(make_album("20", "Guested"), artists=(GUEST,))
    catalog.artist_albums["7"] = [catalog.albums["10"], guested]
    spotify.artists[ARTIST_REF.id] = SpotifyArtist(
        ARTIST_REF.id, "Artist", (spotify.albums[ALBUM_REF.id],)
    )
    options = DownloadOptions(output_dir=ROOT, artist=ArtistOptions(main_artist_only=True))

    [item] = await resolve(catalog, spotify, ARTIST_REF, options=options)

    assert item.ref == ItemRef(ItemKind.ALBUM, "10")
    assert {job.source for job in item.jobs} == {ARTIST_REF}


def entry(spotify: FakeSpotify, position: int, number: int, *, loaded: bool = True) -> SpotifyEntry:
    track = spotify.tracks[spotify_id(number)]
    return SpotifyEntry(position, track.title, track.artists, track.id, track if loaded else None)


def add_playlist(spotify: FakeSpotify, *entries: SpotifyEntry, truncated: bool = False) -> None:
    spotify.playlists[PLAYLIST_REF.id] = SpotifyPlaylist(
        PLAYLIST_REF.id, "Road", "Me", entries, total=8, truncated=truncated
    )


async def test_playlist_keeps_positions_around_failures(
    catalog: FakeCatalog, spotify: FakeSpotify
) -> None:
    add_tracks(catalog, spotify, 5)
    del catalog.by_isrc[isrc(3)]
    del catalog.by_isrc[isrc(4)]
    catalog.errors["get_track:5"] = NotFoundError("gone")
    add_playlist(
        spotify,
        entry(spotify, 1, 3),
        entry(spotify, 2, 2),
        SpotifyEntry(3, "Demo", ("Me",)),
        entry(spotify, 5, 4),
        entry(spotify, 6, 5),
        entry(spotify, 7, 1, loaded=False),
    )

    [item] = await resolve(catalog, spotify, PLAYLIST_REF)

    assert (item.ref, item.title) == (PLAYLIST_REF, "Road")
    assert [job.path("flac") for job in item.jobs] == [
        ROOT / "Road" / "02. Artist - Song 2.flac",
        ROOT / "Road" / "07. Artist - Song 1.flac",
    ]
    assert {(job.source, job.tag_tracktotal) for job in item.jobs} == {(PLAYLIST_REF, 8)}
    assert [(str(outcome.ref), outcome.reason) for outcome in item.failed] == [
        (
            f"spotify:track:{spotify_id(3)}",
            f'No Tidal match for "Song 3" by Artist (ISRC {isrc(3)})',
        ),
        (str(PLAYLIST_REF), '"Demo" by Me is a local file or no longer on Spotify'),
        (
            f"spotify:track:{spotify_id(4)}",
            f'No Tidal match for "Song 4" by Artist (ISRC {isrc(4)})',
        ),
        ("track:5", "gone"),
    ]
    assert list(spotify.calls) == [
        f"get_playlist:{PLAYLIST_REF.id}",
        f"get_track:{spotify_id(1)}",
    ]


async def test_playlist_is_matched_in_chunks_with_bounded_concurrency(
    catalog: FakeCatalog, spotify: FakeSpotify
) -> None:
    count = PLAYLIST_CHUNK + 5
    add_tracks(catalog, spotify, count)
    numbers = range(1, count + 1)
    add_playlist(spotify, *(entry(spotify, number, number, loaded=False) for number in numbers))
    resolver = Resolver(catalog, DownloadOptions(output_dir=ROOT), spotify)
    items = resolver.resolve(PLAYLIST_REF)

    first = await anext(items)
    matched = len(spotify.calls) - 1
    rest = [item async for item in items]
    resolver.close()

    assert (len(first.jobs), matched) == (PLAYLIST_CHUNK, PLAYLIST_CHUNK)
    assert [len(item.jobs) for item in rest] == [5]
    assert spotify.max_in_flight == MATCH_CONCURRENCY


@pytest.mark.parametrize("total", [0, 250])
async def test_truncated_playlist_adds_a_failure(
    catalog: FakeCatalog, spotify: FakeSpotify, total: int
) -> None:
    add_playlist(spotify, entry(spotify, 1, 1), truncated=True)
    playlist = spotify.playlists[PLAYLIST_REF.id]
    spotify.playlists[PLAYLIST_REF.id] = replace(playlist, total=total)

    tracks, notice = await resolve(catalog, spotify, PLAYLIST_REF)

    assert len(tracks.jobs) == 1
    [outcome] = notice.failed
    size = "first 1 of 250 entries" if total else "first 1 entries"
    assert size in (outcome.reason or "")
    assert "copy it into your own account and download the copy" in (outcome.reason or "")


async def test_empty_playlist(catalog: FakeCatalog, spotify: FakeSpotify) -> None:
    add_playlist(spotify)

    assert await resolve(catalog, spotify, PLAYLIST_REF) == [ResolvedItem(PLAYLIST_REF, "Road")]


async def test_entry_errors_do_not_stop_the_playlist(
    catalog: FakeCatalog, spotify: FakeSpotify
) -> None:
    add_playlist(
        spotify,
        entry(spotify, 1, 1, loaded=False),
        entry(spotify, 2, 2, loaded=False),
    )
    spotify.errors[f"get_track:{spotify_id(1)}"] = SpotifyAuthRequiredError("log in")

    [item] = await resolve(catalog, spotify, PLAYLIST_REF)

    assert [outcome.error_kind for outcome in item.failed] == ["SpotifyAuthRequiredError"]
    assert len(item.jobs) == 1


async def test_tidal_login_errors_abort(catalog: FakeCatalog, spotify: FakeSpotify) -> None:
    add_playlist(spotify, entry(spotify, 1, 1), entry(spotify, 2, 2))
    catalog.errors[f"find_tracks:{isrc(1)}"] = AuthRequiredError("log in")

    with pytest.raises(AuthRequiredError):
        await resolve(catalog, spotify, PLAYLIST_REF)


def only_by_title(catalog: FakeCatalog) -> None:
    catalog.track_hits = catalog.by_isrc.pop(isrc(1))


async def run(harness: Harness, options: DownloadOptions, *refs: ItemRef) -> RunReport:
    request = DownloadRequest("req-1", refs, options)
    return await download(request, harness.ports, harness.sink, harness.cancel)


async def test_title_warning_reaches_every_outcome(
    catalog: FakeCatalog, spotify: FakeSpotify, tmp_path: Path
) -> None:
    only_by_title(catalog)
    harness = Harness(catalog=catalog, spotify=spotify)
    options = DownloadOptions(
        output_dir=tmp_path, match_by_title=True, layout=LayoutOptions(enabled=True)
    )

    planned = await run(harness, replace(options, dry_run=True), TRACK_REF)
    harness.streams.errors["1"] = SpotifyApiError("stream failed")
    failed = await run(harness, options, TRACK_REF)
    harness.streams.errors.clear()
    downloaded = await run(harness, options, TRACK_REF)
    skipped = await run(harness, options, TRACK_REF)
    catalog.errors["get_track:1"] = NotFoundError("gone")
    offline = await run(harness, options, TRACK_REF)

    outcomes = [
        outcome
        for report in (planned, failed, downloaded, skipped, offline)
        for outcome in report.outcomes
    ]
    assert [outcome.status for outcome in outcomes] == [
        OutcomeStatus.PLANNED,
        OutcomeStatus.FAILED,
        OutcomeStatus.DOWNLOADED,
        OutcomeStatus.SKIPPED,
        OutcomeStatus.SKIPPED,
    ]
    assert {outcome.warnings for outcome in outcomes} == {(WARNING,)}
    assert {str(outcome.ref) for outcome in outcomes} == {"track:1"}


async def test_title_warning_in_playlist_failures(
    catalog: FakeCatalog, spotify: FakeSpotify
) -> None:
    only_by_title(catalog)
    add_playlist(spotify, entry(spotify, 1, 1), entry(spotify, 2, 2))
    options = DownloadOptions(output_dir=ROOT, match_by_title=True)

    [matched] = await resolve(catalog, spotify, PLAYLIST_REF, options=options)
    del catalog.albums["10"]
    [failed] = await resolve(catalog, spotify, PLAYLIST_REF, options=options)

    assert [job.warnings for job in matched.jobs] == [(WARNING,), ()]
    assert [outcome.warnings for outcome in failed.failed] == [(WARNING,), ()]


async def test_unmatched_track_is_not_looked_up_locally(
    catalog: FakeCatalog, spotify: FakeSpotify, tmp_path: Path
) -> None:
    del catalog.by_isrc[isrc(1)]
    harness = Harness(catalog=catalog, spotify=spotify)

    report = await run(harness, DownloadOptions(output_dir=tmp_path), TRACK_REF, ALBUM_REF)

    assert [outcome.status for outcome in report.outcomes] == [
        OutcomeStatus.FAILED,
        OutcomeStatus.DOWNLOADED,
        OutcomeStatus.DOWNLOADED,
    ]
    assert report.outcomes[0].ref == TRACK_REF
    assert RunReport.from_dict(report.to_dict()) == report
