from collections.abc import Callable, Mapping
from typing import Any

import httpx
import pytest

from uyerip.adapters.tidal.catalog import TidalCatalog
from uyerip.adapters.tidal.http import TidalApi
from uyerip.services.errors import InvalidInputError, NotFoundError, TidalApiError
from uyerip.services.models import Album, FavoritesKind, ItemKind, Playlist, Track

type Load = Callable[[str], dict[str, Any]]
type Handler = Callable[[httpx.Request], httpx.Response]
type MakeApi = Callable[[Handler], TidalApi]
type Route = dict[str, Any] | httpx.Response | Callable[[httpx.Request], httpx.Response]


def router(routes: Mapping[str, Route], seen: list[httpx.Request] | None = None) -> Handler:
    def handler(request: httpx.Request) -> httpx.Response:
        if seen is not None:
            seen.append(request)
        route = routes.get(request.url.path.removeprefix("/v1/"))
        if route is None:
            return httpx.Response(404, json={"status": 404, "subStatus": 2001})
        if isinstance(route, httpx.Response):
            return route
        if callable(route):
            return route(request)
        return httpx.Response(200, json=route)

    return handler


def paged(items: list[dict[str, Any]]) -> Callable[[httpx.Request], httpx.Response]:
    def respond(request: httpx.Request) -> httpx.Response:
        offset = int(request.url.params["offset"])
        limit = int(request.url.params["limit"])
        body = {
            "limit": limit,
            "offset": offset,
            "totalNumberOfItems": len(items),
            "items": items[offset : offset + limit],
        }
        return httpx.Response(200, json=body)

    return respond


def track_items(load: Load, count: int) -> list[dict[str, Any]]:
    base = load("track")
    return [
        {"type": "track", "item": base | {"id": index, "trackNumber": index}}
        for index in range(1, count + 1)
    ]


async def test_get_track_and_album(make_api: MakeApi, load_fixture: Load) -> None:
    catalog = TidalCatalog(
        make_api(
            router(
                {
                    "tracks/90000001": load_fixture("track"),
                    "albums/80000002": load_fixture("album_nulls"),
                }
            )
        )
    )

    track = await catalog.get_track("90000001")
    album = await catalog.get_album("80000002")

    assert track.title == "Example Song (Remastered 2019)"
    assert album.copyright is None
    assert album.cover_id is None


async def test_album_tracks_paginate_beyond_100(make_api: MakeApi, load_fixture: Load) -> None:
    items = track_items(load_fixture, 250)
    items.insert(5, {"type": "video", "item": {"id": 1, "title": "clip"}})
    seen: list[httpx.Request] = []
    catalog = TidalCatalog(
        make_api(router({"albums/1/items": paged(items)}, seen)), page_concurrency=2
    )

    tracks = await catalog.get_album_tracks("1")

    assert [track.tracknumber for track in tracks] == list(range(1, 251))
    assert sorted(int(request.url.params["offset"]) for request in seen) == [0, 100, 200]


async def test_page_failure_is_raised_plainly(make_api: MakeApi, load_fixture: Load) -> None:
    items = track_items(load_fixture, 150)

    def respond(request: httpx.Request) -> httpx.Response:
        if request.url.params["offset"] == "100":
            return httpx.Response(400, json={"userMessage": "bad offset"})
        return paged(items)(request)

    catalog = TidalCatalog(make_api(router({"playlists/abc/items": respond})))

    with pytest.raises(TidalApiError, match="bad offset"):
        await catalog.get_playlist_tracks("abc")


async def test_unexpected_shape_is_api_error(make_api: MakeApi) -> None:
    catalog = TidalCatalog(make_api(router({"tracks/1": {"id": "x"}})))

    with pytest.raises(TidalApiError, match="Unexpected Tidal response for track 1"):
        await catalog.get_track("1")


async def test_playlist_and_tracks(make_api: MakeApi, load_fixture: Load) -> None:
    uuid = "0f1e2d3c-4b5a-6978-8796-a5b4c3d2e1f0"
    routes: dict[str, Route] = {
        f"playlists/{uuid}": load_fixture("playlist"),
        f"playlists/{uuid}/items": paged(track_items(load_fixture, 3)),
    }
    catalog = TidalCatalog(make_api(router(routes)))

    playlist = await catalog.get_playlist(uuid)
    tracks = await catalog.get_playlist_tracks(uuid)

    assert playlist.title == "Example Playlist"
    assert len(tracks) == 3


async def test_mix(make_api: MakeApi, load_fixture: Load) -> None:
    catalog = TidalCatalog(
        make_api(router({"mixes/00ab/items": paged(track_items(load_fixture, 2))}))
    )

    mix = await catalog.get_mix("00ab")
    tracks = await catalog.get_mix_tracks("00ab")

    assert mix.title == "Mix 00ab"
    assert [track.id for track in tracks] == ["1", "2"]
    with pytest.raises(NotFoundError):
        await catalog.get_mix("missing")


async def test_artist_and_albums(make_api: MakeApi, load_fixture: Load) -> None:
    album = load_fixture("album")
    single = load_fixture("album_nulls")

    def albums(request: httpx.Request) -> httpx.Response:
        items = [single, album] if request.url.params.get("filter") == "EPSANDSINGLES" else [album]
        return paged(items)(request)

    catalog = TidalCatalog(
        make_api(
            router({"artists/7000001": load_fixture("artist"), "artists/7000001/albums": albums})
        )
    )

    artist = await catalog.get_artist("7000001")
    full = await catalog.get_artist_albums("7000001", include_eps_singles=True)
    main = await catalog.get_artist_albums("7000001", include_eps_singles=False)

    assert artist.name == "Example Artist"
    assert [item.id for item in full] == ["80000001", "80000002"]
    assert [item.id for item in main] == ["80000001"]


@pytest.mark.parametrize(
    ("kind", "fixture", "expected"),
    [
        (FavoritesKind.TRACKS, "track", Track),
        (FavoritesKind.ALBUMS, "album", Album),
        (FavoritesKind.PLAYLISTS, "playlist", Playlist),
    ],
)
async def test_favorites(
    make_api: MakeApi,
    load_fixture: Load,
    kind: FavoritesKind,
    fixture: str,
    expected: type,
) -> None:
    items = [{"created": "2026-01-01T00:00:00.000+0000", "item": load_fixture(fixture)}]
    seen: list[httpx.Request] = []
    catalog = TidalCatalog(make_api(router({f"users/1001/favorites/{kind}": paged(items)}, seen)))

    favorites = await catalog.get_favorites(kind)

    assert len(favorites) == 1
    assert isinstance(favorites[0], expected)
    assert seen[0].url.params["order"] == "DATE"


async def test_lyrics(make_api: MakeApi, load_fixture: Load) -> None:
    routes: dict[str, Route] = {
        "tracks/1/lyrics": load_fixture("lyrics"),
        "tracks/2/lyrics": {"trackId": 2, "lyrics": "", "subtitles": None},
        "tracks/3/lyrics": httpx.Response(403, json={"userMessage": "nope"}),
    }
    catalog = TidalCatalog(make_api(router(routes)))

    lyrics = await catalog.get_lyrics("1")

    assert lyrics is not None
    assert lyrics.plain == "First line\nSecond line"
    assert await catalog.get_lyrics("2") is None
    assert await catalog.get_lyrics("3") is None
    assert await catalog.get_lyrics("404") is None


async def test_album_credits(make_api: MakeApi, load_fixture: Load) -> None:
    seen: list[httpx.Request] = []
    catalog = TidalCatalog(
        make_api(router({"albums/80000001/items/credits": load_fixture("credits")}, seen))
    )

    credits_by_track = await catalog.get_album_credits("80000001")

    assert list(credits_by_track) == ["90000001"]
    track_credits = credits_by_track["90000001"]
    assert track_credits.composers == ("Jane Writer", "John Writer")
    assert track_credits.lyricists == ("Jane Writer",)
    assert track_credits.producers == ("Pat Producer",)
    assert track_credits.other == {"Mixing Engineer": ("Max Mixer",)}
    assert seen[0].url.params["includeContributors"] == "true"


@pytest.mark.parametrize(
    ("kind", "fixture", "ref"),
    [
        (ItemKind.TRACK, "track", "track:90000001"),
        (ItemKind.ALBUM, "album", "album:80000001"),
        (ItemKind.ARTIST, "artist", "artist:7000001"),
        (ItemKind.PLAYLIST, "playlist", "playlist:0f1e2d3c-4b5a-6978-8796-a5b4c3d2e1f0"),
    ],
)
async def test_search(
    make_api: MakeApi, load_fixture: Load, kind: ItemKind, fixture: str, ref: str
) -> None:
    body = {"limit": 2, "offset": 0, "totalNumberOfItems": 9, "items": [load_fixture(fixture)] * 3}
    seen: list[httpx.Request] = []
    catalog = TidalCatalog(make_api(router({f"search/{kind}s": body}, seen)))

    hits = await catalog.search(kind, "example", 2)

    assert [str(hit.ref) for hit in hits] == [ref, ref]
    assert seen[0].url.params["query"] == "example"
    assert seen[0].url.params["limit"] == "2"


async def test_search_rejects_other_kinds_and_bad_items(make_api: MakeApi) -> None:
    body = {"limit": 1, "offset": 0, "totalNumberOfItems": 1, "items": [{"id": 1}]}
    catalog = TidalCatalog(make_api(router({"search/tracks": body})))

    with pytest.raises(InvalidInputError, match="Cannot search for mix"):
        await catalog.search(ItemKind.MIX, "x", 5)
    with pytest.raises(TidalApiError, match="search/tracks"):
        await catalog.search(ItemKind.TRACK, "x", 5)
