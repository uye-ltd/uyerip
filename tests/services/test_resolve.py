import asyncio
from dataclasses import replace
from datetime import date
from pathlib import Path

import pytest

from tests.services.fakes import GUEST, PLAYLIST_ID, FakeCatalog, make_album, make_track
from uyerip.services.errors import AuthRequiredError, NotFoundError, TidalApiError
from uyerip.services.jobs import (
    ArtistOptions,
    Codec,
    ConversionOptions,
    DownloadOptions,
    MetadataOptions,
)
from uyerip.services.match import title_key
from uyerip.services.models import (
    Album,
    AlbumType,
    Credits,
    FavoritesKind,
    ItemKind,
    ItemRef,
    Mix,
    OutcomeStatus,
    Playlist,
    PlaylistLayout,
    Quality,
)
from uyerip.services.naming import LayoutOptions, LayoutRule, NamingOptions
from uyerip.services.resolve import ResolvedItem, Resolver, dedupe_albums

ROOT = Path("/music")
ALBUM_DIR = ROOT / "Artist - 2020 - Album"
COMPOSER = DownloadOptions(output_dir=ROOT, naming=NamingOptions(track_file="{composer} {title}"))


@pytest.fixture
def catalog() -> FakeCatalog:
    catalog = FakeCatalog()
    album = make_album()
    catalog.add_album(album, [make_track("1", album, 1), make_track("2", album, 2)])
    return catalog


async def resolve(
    catalog: FakeCatalog, *refs: ItemRef, options: DownloadOptions | None = None
) -> list[ResolvedItem]:
    resolver = Resolver(catalog, options or DownloadOptions(output_dir=ROOT))
    try:
        return [item async for item in resolver.resolve_all(refs)]
    finally:
        resolver.close()


def paths(items: list[ResolvedItem]) -> list[Path]:
    return [job.directory / job.stem for item in items for job in item.jobs]


async def test_album_jobs_with_credits(catalog: FakeCatalog) -> None:
    catalog.credits["10"] = {"1": Credits(composers=("Bach", "Anon"))}

    resolver = Resolver(catalog, DownloadOptions(output_dir=ROOT))

    [item] = [item async for item in resolver.resolve(ItemRef(ItemKind.ALBUM, "10"))]
    assert "get_album_credits:10" not in catalog.calls
    found = [await resolver.track_credits(job) for job in item.jobs]
    resolver.close()

    assert found == [(Credits(composers=("Bach", "Anon")), None), (None, None)]
    assert catalog.calls["get_album_credits:10"] == 1
    assert (item.ref, item.title, item.failed) == (
        ItemRef(ItemKind.ALBUM, "10"),
        "Artist - Album",
        (),
    )
    assert paths([item]) == [ALBUM_DIR / "01. Artist - Song 1", ALBUM_DIR / "02. Artist - Song 2"]
    first = item.jobs[0]
    assert (first.credits, first.cover_id, first.source) == (
        None,
        "cover-10",
        ItemRef(ItemKind.ALBUM, "10"),
    )


async def test_track_goes_to_album_folder_and_singles_to_root(catalog: FakeCatalog) -> None:
    single = replace(make_album("20", "Single"), type=AlbumType.SINGLE, cover_id=None)
    catalog.add_album(single, [make_track("21", make_album("20", "Single"))])
    options = DownloadOptions(output_dir=ROOT, naming=NamingOptions(track_file="{title} {quality}"))

    items = await resolve(
        catalog,
        ItemRef(ItemKind.TRACK, "1"),
        ItemRef(ItemKind.TRACK, "21"),
        options=options,
    )

    assert [item.title for item in items] == ["Song 1", "Song 21"]
    assert paths(items) == [ALBUM_DIR / "Song 1 LOSSLESS", ROOT / "Song 21 LOSSLESS"]
    assert items[1].jobs[0].cover_id == "cover-20"


async def test_planned_quality_is_capped_by_the_album(catalog: FakeCatalog) -> None:
    catalog.albums["10"] = replace(catalog.albums["10"], quality=Quality.HIGH)
    options = DownloadOptions(output_dir=ROOT, naming=NamingOptions(track_file="{quality}"))

    [item] = await resolve(catalog, ItemRef(ItemKind.ALBUM, "10"), options=options)

    assert item.jobs[0].stem == "HIGH"
    assert item.jobs[0].quality is Quality.LOSSLESS
    assert item.jobs[1].stem == "HIGH (2)"


async def test_path_collisions_get_numbers_and_duplicates_are_dropped(
    catalog: FakeCatalog,
) -> None:
    catalog.album_tracks["10"][1] = replace(
        catalog.album_tracks["10"][1], title="Song 1", tracknumber=1
    )
    album = ItemRef(ItemKind.ALBUM, "10")

    first, again = await resolve(catalog, album, album)

    assert paths([first]) == [
        ALBUM_DIR / "01. Artist - Song 1",
        ALBUM_DIR / "01. Artist - Song 1 (2)",
    ]
    assert again.jobs == ()


async def test_item_errors_fail_their_ref_only(catalog: FakeCatalog) -> None:
    catalog.errors["get_track:1"] = NotFoundError("Track 1 not found")

    failed, ok = await resolve(catalog, ItemRef(ItemKind.TRACK, "1"), ItemRef(ItemKind.ALBUM, "10"))

    assert failed.jobs == ()
    [outcome] = failed.failed
    assert (outcome.ref, outcome.title, outcome.status, outcome.reason, outcome.source) == (
        ItemRef(ItemKind.TRACK, "1"),
        "track:1",
        OutcomeStatus.FAILED,
        "Track 1 not found",
        ItemRef(ItemKind.TRACK, "1"),
    )
    assert len(ok.jobs) == 2


async def test_errors_without_message_use_the_type(catalog: FakeCatalog) -> None:
    catalog.errors["get_album:10"] = TidalApiError()

    [item] = await resolve(catalog, ItemRef(ItemKind.ALBUM, "10"))

    assert item.failed[0].reason == "TidalApiError"


async def test_auth_errors_propagate(catalog: FakeCatalog) -> None:
    catalog.errors["get_album_tracks:10"] = AuthRequiredError("log in")

    with pytest.raises(AuthRequiredError):
        await resolve(catalog, ItemRef(ItemKind.ALBUM, "10"))


async def test_credits_off_or_failing(catalog: FakeCatalog) -> None:
    catalog.errors["get_album_credits:10"] = TidalApiError("no credits")
    off = replace(COMPOSER, metadata=MetadataOptions(credits=False))
    resolver = Resolver(catalog, COMPOSER)
    disabled = Resolver(catalog, off)
    ref = ItemRef(ItemKind.ALBUM, "10")

    [failing] = [item async for item in resolver.resolve(ref)]
    [silent] = [item async for item in disabled.resolve(ref)]

    assert failing.jobs[0].credits is None
    assert await resolver.track_credits(failing.jobs[0]) == (
        None,
        "Credits not embedded: no credits",
    )
    assert await disabled.track_credits(silent.jobs[0]) == (None, None)
    assert catalog.calls["get_album_credits:10"] == 1
    resolver.close()
    disabled.close()


async def test_missing_credits_give_no_warning(catalog: FakeCatalog) -> None:
    catalog.errors["get_album_credits:10"] = NotFoundError("no credits")
    resolver = Resolver(catalog, DownloadOptions(output_dir=ROOT))

    [item] = [item async for item in resolver.resolve(ItemRef(ItemKind.ALBUM, "10"))]

    assert await resolver.track_credits(item.jobs[0]) == (None, None)
    resolver.close()


@pytest.mark.parametrize(
    "error", [AuthRequiredError("log in"), KeyError("oops")], ids=["fatal", "unexpected"]
)
async def test_other_credits_errors_propagate(catalog: FakeCatalog, error: Exception) -> None:
    catalog.errors["get_album_credits:10"] = error
    resolver = Resolver(catalog, DownloadOptions(output_dir=ROOT))
    [item] = [item async for item in resolver.resolve(ItemRef(ItemKind.ALBUM, "10"))]

    with pytest.raises(type(error)):
        await resolver.track_credits(item.jobs[0])
    resolver.close()


@pytest.mark.parametrize(
    "options",
    [
        DownloadOptions(output_dir=ROOT),
        DownloadOptions(output_dir=ROOT, layout=LayoutOptions(enabled=True)),
        # The naming template does not apply when a layout places the files.
        replace(COMPOSER, layout=LayoutOptions(enabled=True)),
        DownloadOptions(output_dir=ROOT, layout=LayoutOptions(track="{composer}")),
    ],
    ids=["default", "layout", "unused-name", "unused-layout"],
)
async def test_credits_are_not_fetched_for_paths_without_composer(
    catalog: FakeCatalog, options: DownloadOptions
) -> None:
    _playlist(catalog)

    for ref in (
        ItemRef(ItemKind.TRACK, "1"),
        ItemRef(ItemKind.ALBUM, "10"),
        ItemRef(ItemKind.PLAYLIST, PLAYLIST_ID),
    ):
        await resolve(catalog, ref, options=options)

    assert not [key for key in catalog.calls if key.startswith("get_album_credits")]


@pytest.mark.parametrize(
    "layout",
    [
        LayoutOptions(enabled=True, track="{composer}/{title}"),
        LayoutOptions(enabled=True, rules=(LayoutRule("{composer}/{title}"),)),
    ],
    ids=["template", "rule"],
)
async def test_layout_with_composer_fetches_credits(
    catalog: FakeCatalog, layout: LayoutOptions
) -> None:
    catalog.credits["10"] = {"1": Credits(composers=("Bach",))}
    options = DownloadOptions(output_dir=ROOT, layout=layout)

    [item] = await resolve(catalog, ItemRef(ItemKind.ALBUM, "10"), options=options)

    assert paths([item])[0] == ROOT / "Bach" / "Song 1"
    assert catalog.calls["get_album_credits:10"] == 1


def _playlist(catalog: FakeCatalog) -> None:
    other = make_album("60", "Other")
    catalog.add_album(other, [make_track("61", other)])
    lost = make_album("70", "Lost")
    tracks = [
        catalog.tracks["2"],
        make_track("71", lost),
        catalog.tracks["61"],
        catalog.tracks["1"],
    ]
    catalog.playlists[PLAYLIST_ID] = (Playlist(PLAYLIST_ID, "Road", tracks_count=10), tracks)


async def test_playlist_folder_layout(catalog: FakeCatalog) -> None:
    _playlist(catalog)

    [item] = await resolve(catalog, ItemRef(ItemKind.PLAYLIST, PLAYLIST_ID))

    folder = ROOT / "Road"
    assert (item.ref, item.title) == (ItemRef(ItemKind.PLAYLIST, PLAYLIST_ID), "Road")
    assert paths([item]) == [
        folder / "01. Artist - Song 2",
        folder / "03. Artist - Song 61",
        folder / "04. Artist - Song 1",
    ]
    assert [(o.ref.id, o.reason) for o in item.failed] == [("71", "Album 70 not found")]
    assert item.jobs[0].playlist is not None
    assert item.jobs[0].playlist.playlist.tracks_count == 4
    assert catalog.calls["get_album:10"] == 1


async def test_playlist_library_layout_reuses_album_jobs(catalog: FakeCatalog) -> None:
    _playlist(catalog)
    options = DownloadOptions(
        output_dir=ROOT,
        playlist_layout=PlaylistLayout.LIBRARY,
    )

    album, playlist = await resolve(
        catalog,
        ItemRef(ItemKind.ALBUM, "10"),
        ItemRef(ItemKind.PLAYLIST, PLAYLIST_ID),
        options=options,
    )

    assert [job.track.id for job in playlist.jobs] == ["61"]
    assert len(album.jobs) == 2


async def test_mix_places_tracks_in_folder(catalog: FakeCatalog) -> None:
    catalog.mixes["abc"] = (Mix("abc", "Daily"), [catalog.tracks["1"]])

    [item] = await resolve(
        catalog,
        ItemRef(ItemKind.MIX, "abc"),
    )

    assert item.ref == ItemRef(ItemKind.MIX, "abc")
    assert paths([item]) == [ROOT / "Daily" / "01. Artist - Song 1"]


async def test_shared_album_cache_under_concurrency(catalog: FakeCatalog) -> None:
    resolver = Resolver(catalog, COMPOSER)

    async def collect(ref: ItemRef) -> list[ResolvedItem]:
        return [item async for item in resolver.resolve(ref)]

    [first, *_] = await asyncio.gather(
        collect(ItemRef(ItemKind.TRACK, "1")),
        collect(ItemRef(ItemKind.TRACK, "2")),
        collect(ItemRef(ItemKind.ALBUM, "10")),
    )
    await resolver.track_credits(first[0].jobs[0])
    resolver.close()

    assert catalog.calls["get_album:10"] == 1
    assert catalog.calls["get_album_credits:10"] == 1


def _discography(catalog: FakeCatalog) -> None:
    def album(album_id: str, title: str) -> Album:
        made = make_album(album_id, title)
        catalog.add_album(made, [make_track(f"{album_id}1", made)])
        return made

    base = album("100", "Hits")
    catalog.artist_albums["7"] = [
        replace(base, quality=Quality.HIGH),
        replace(album("101", "HITS!"), tracktotal=5),
        replace(album("102", "Guested"), artists=(GUEST,)),
        album("103", "Other"),
    ]


async def test_artist_filters_and_dedupe(catalog: FakeCatalog) -> None:
    _discography(catalog)
    catalog.errors["get_album:103"] = NotFoundError("gone")
    options = DownloadOptions(
        output_dir=ROOT,
        artist=ArtistOptions(include_eps_singles=False, main_artist_only=True),
    )

    items = await resolve(catalog, ItemRef(ItemKind.ARTIST, "7"), options=options)

    assert [item.ref.id for item in items] == ["101", "103"]
    assert items[0].jobs[0].source == ItemRef(ItemKind.ARTIST, "7")
    assert items[1].failed[0].source == ItemRef(ItemKind.ARTIST, "7")
    assert catalog.calls["get_artist_albums:7:False"] == 1


async def test_artist_without_filters(catalog: FakeCatalog) -> None:
    _discography(catalog)
    options = DownloadOptions(output_dir=ROOT, artist=ArtistOptions(dedupe_titles=False))

    items = await resolve(catalog, ItemRef(ItemKind.ARTIST, "7"), options=options)

    assert [item.ref.id for item in items] == ["100", "101", "102", "103"]


async def test_artist_error_fails_the_artist(catalog: FakeCatalog) -> None:
    catalog.errors["get_artist_albums:7:True"] = TidalApiError("down")

    [item] = await resolve(catalog, ItemRef(ItemKind.ARTIST, "7"))

    assert item.failed[0].ref == ItemRef(ItemKind.ARTIST, "7")


def test_title_key_and_dedupe() -> None:
    old = replace(make_album("1", "Best Of"), release_date=date(2001, 1, 1))
    new = replace(make_album("2", "best of!"), release_date=date(2011, 1, 1))
    unknown = replace(make_album("3", "BEST  OF"), quality=None, release_date=None, tracktotal=50)

    assert title_key(" Café_Del—Mar ") == "café del mar"
    assert dedupe_albums([old, new, unknown]) == [new]


async def test_favorites_expand(catalog: FakeCatalog) -> None:
    _playlist(catalog)
    playlist, _ = catalog.playlists[PLAYLIST_ID]
    catalog.favorites[FavoritesKind.TRACKS] = [
        catalog.tracks["1"],
        make_track("71", make_album("70")),
    ]
    catalog.favorites[FavoritesKind.ALBUMS] = [catalog.albums["60"]]
    catalog.favorites[FavoritesKind.PLAYLISTS] = [playlist]
    refs = [ItemRef(ItemKind.FAVORITES, kind) for kind in FavoritesKind]

    items = await resolve(catalog, *refs)

    assert [(str(item.ref), len(item.jobs), len(item.failed)) for item in items] == [
        ("track:1", 1, 0),
        ("track:71", 0, 1),
        ("album:60", 1, 0),
        (f"playlist:{PLAYLIST_ID}", 3, 1),
    ]
    assert items[0].jobs[0].source == refs[0]
    assert items[3].jobs[0].source == refs[2]


async def test_empty_playlist_resolves_to_an_item_without_jobs(catalog: FakeCatalog) -> None:
    catalog.playlists[PLAYLIST_ID] = (Playlist(PLAYLIST_ID, "Empty", tracks_count=0), [])
    ref = ItemRef(ItemKind.PLAYLIST, PLAYLIST_ID)

    [item] = await resolve(catalog, ref)

    assert (item.ref, item.title, item.jobs, item.failed) == (ref, "Empty", (), ())


async def test_failing_favorite_playlist_does_not_stop_the_others(catalog: FakeCatalog) -> None:
    broken = Playlist("00000000-0000-0000-0000-000000000001", "Broken", tracks_count=1)
    working = Playlist(PLAYLIST_ID, "Road", tracks_count=1)
    catalog.playlists[PLAYLIST_ID] = (working, [catalog.tracks["1"]])
    catalog.errors[f"get_playlist_tracks:{broken.id}"] = TidalApiError("down")
    catalog.favorites[FavoritesKind.PLAYLISTS] = [broken, working]
    source = ItemRef(ItemKind.FAVORITES, FavoritesKind.PLAYLISTS)

    failed, resolved = await resolve(catalog, source)

    assert failed.ref == ItemRef(ItemKind.PLAYLIST, broken.id)
    assert failed.jobs == ()
    [outcome] = failed.failed
    assert (outcome.ref, outcome.title, outcome.source) == (failed.ref, "Broken", source)
    assert resolved.ref == ItemRef(ItemKind.PLAYLIST, PLAYLIST_ID)
    assert [job.track.id for job in resolved.jobs] == ["1"]
    assert resolved.failed == ()


async def test_album_folder_quality_ignores_per_track_quality(catalog: FakeCatalog) -> None:
    catalog.tracks["1"] = replace(catalog.tracks["1"], quality=Quality.HIGH)
    catalog.album_tracks["10"][0] = catalog.tracks["1"]
    naming = NamingOptions(album_folder="{album} {quality}", track_file="{quality}")
    options = DownloadOptions(output_dir=ROOT, naming=naming)

    [item] = await resolve(catalog, ItemRef(ItemKind.ALBUM, "10"), options=options)

    assert {job.directory for job in item.jobs} == {ROOT / "Album LOSSLESS"}
    assert [job.stem for job in item.jobs] == ["HIGH", "LOSSLESS"]
    assert [job.planned_quality for job in item.jobs] == [Quality.HIGH, Quality.LOSSLESS]


async def test_playlist_context_carries_its_ref(catalog: FakeCatalog) -> None:
    _playlist(catalog)

    [item] = await resolve(catalog, ItemRef(ItemKind.PLAYLIST, PLAYLIST_ID))

    assert {job.playlist.ref for job in item.jobs if job.playlist} == {item.ref}


async def test_derived_names_fit_in_255_bytes(catalog: FakeCatalog) -> None:
    catalog.tracks["1"] = replace(catalog.tracks["1"], title="x" * 400)
    catalog.album_tracks["10"][0] = catalog.tracks["1"]
    conversion = ConversionOptions(codec=Codec.MP3, copy_suffix="y" * 32)
    naming = NamingOptions(track_file="{title}", max_name_bytes=255)
    options = DownloadOptions(output_dir=ROOT, naming=naming, conversion=conversion)

    [item] = await resolve(catalog, ItemRef(ItemKind.ALBUM, "10"), options=options)

    stem = item.jobs[0].stem
    assert len(f"{stem} (99){'y' * 32}.part.flac".encode()) <= 255


async def test_album_requests_start_together(catalog: FakeCatalog) -> None:
    catalog.gate = asyncio.Event()
    ref = ItemRef(ItemKind.ALBUM, "10")
    task = asyncio.create_task(resolve(catalog, ref, options=COMPOSER))

    for _ in range(5):
        await asyncio.sleep(0)

    assert set(catalog.calls) == {"get_album:10", "get_album_tracks:10", "get_album_credits:10"}
    catalog.gate.set()
    [item] = await task
    assert len(item.jobs) == 2


async def test_playlist_requests_start_together(catalog: FakeCatalog) -> None:
    _playlist(catalog)
    catalog.gate = asyncio.Event()
    ref = ItemRef(ItemKind.PLAYLIST, PLAYLIST_ID)
    task = asyncio.create_task(resolve(catalog, ref, options=COMPOSER))

    for _ in range(20):
        await asyncio.sleep(0)

    started = {key for key in catalog.calls if key.startswith("get_album")}
    assert {
        "get_album_credits:10",
        "get_album_credits:60",
        "get_album:10",
        "get_album:60",
    } <= started
    catalog.gate.set()
    [item] = await task
    assert len(item.jobs) == 3


@pytest.mark.parametrize("titles", [["+", "\u00d7", "\u00f7", "="], ["+", "-"]])
def test_dedupe_keeps_albums_titled_with_symbols_only(titles: list[str]) -> None:
    albums = [make_album(str(number), title) for number, title in enumerate(titles)]

    assert dedupe_albums(albums) == albums


def test_dedupe_merges_equal_symbol_titles() -> None:
    old = replace(make_album("1", "+"), release_date=date(2001, 1, 1))
    new = replace(make_album("2", " \uff0b "), release_date=date(2011, 1, 1))

    assert dedupe_albums([old, new]) == [new]
