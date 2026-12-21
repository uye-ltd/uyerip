import json
from typing import Any

import httpx
import pytest

from tests.adapters.spotify.conftest import LoadFixture, MakeHttp, spotify_id
from uyerip.adapters.spotify.catalog import SpotifyWebCatalog
from uyerip.adapters.spotify.embed import SpotifyEmbed
from uyerip.adapters.spotify.http import SpotifyApi
from uyerip.services.errors import NotFoundError, SpotifyApiError, SpotifyAuthRequiredError
from uyerip.services.models import SpotifyAlbum, SpotifyEntry, SpotifyPlaylist, SpotifyTrack

TRACK = SpotifyTrack(
    id=spotify_id("T", 1),
    title="Fake Song",
    artists=("First Artist", "Second Artist"),
    isrc="XXFAK2000001",
    duration=247.632,
    explicit=True,
    album_title="Fake Album",
    album_tracktotal=12,
)
PLAYLIST = spotify_id("P", 1)
PLAYLIST_PATH = f"/v1/playlists/{PLAYLIST}"
EMBED_PATH = f"/embed/playlist/{PLAYLIST}"


class Tokens:
    hint = "log in"

    def __init__(self, token: str | None) -> None:
        self.token = token

    async def current(self) -> str:
        if self.token is None:
            raise SpotifyAuthRequiredError("no valid login")
        return self.token

    async def refresh(self, rejected: str) -> str:
        raise SpotifyAuthRequiredError("refused")


class Server:
    """Answers `<token> <path>?<query>` or `<path>` from `routes`; anything else is 404."""

    def __init__(self) -> None:
        self.routes: dict[str, object] = {}
        self.requests: list[httpx.Request] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        token = request.headers.get("Authorization", "").removeprefix("Bearer ")
        path = request.url.path
        for key in (f"{token} {path}", f"{path}?{request.url.query.decode()}", path):
            if key in self.routes:
                body = self.routes[key]
                if isinstance(body, httpx.Response):
                    return body
                if isinstance(body, str):
                    return httpx.Response(200, text=body)
                return httpx.Response(200, json=body)
        return httpx.Response(404)

    @property
    def calls(self) -> list[tuple[str, str]]:
        """Token and path of each request."""
        return [
            (request.headers.get("Authorization", "").removeprefix("Bearer "), request.url.path)
            for request in self.requests
        ]


@pytest.fixture
def server() -> Server:
    return Server()


def make_catalog(
    make_http: MakeHttp, server: Server, *, user: str | None = "user", app: str | None = "app"
) -> SpotifyWebCatalog:
    http = make_http(server)
    return SpotifyWebCatalog(
        SpotifyApi(http, Tokens(user)),
        SpotifyApi(http, Tokens(app)) if app else None,
        SpotifyEmbed(http),
    )


def embed_page(data: object) -> str:
    text = json.dumps(data)
    script = f'<script id="__NEXT_DATA__" type="application/json">{text}</script>'
    return f"<html><script>var a</script>{script}</html>"


def long_embed_page(
    load_fixture: LoadFixture, count: int, extra: list[dict[str, Any]] | None = None
) -> str:
    data = load_fixture("embed_playlist")
    rows = [
        {"uri": f"spotify:track:{spotify_id('T', number)}", "title": f"Song {number}"}
        for number in range(count)
    ]
    data["props"]["pageProps"]["state"]["data"]["entity"]["trackList"] = rows + (extra or [])
    return embed_page(data)


async def test_get_track_prefers_the_app_token(
    make_http: MakeHttp, server: Server, load_fixture: LoadFixture
) -> None:
    server.routes[f"/v1/tracks/{TRACK.id}"] = load_fixture("track")

    assert await make_catalog(make_http, server).get_track(TRACK.id) == TRACK
    assert await make_catalog(make_http, server, app=None).get_track(TRACK.id) == TRACK
    assert [token for token, _ in server.calls] == ["app", "user"]


async def test_missing_track(make_http: MakeHttp, server: Server) -> None:
    with pytest.raises(NotFoundError):
        await make_catalog(make_http, server).get_track(TRACK.id)


async def test_get_album(make_http: MakeHttp, server: Server, load_fixture: LoadFixture) -> None:
    album_id = spotify_id("B", 1)
    server.routes[f"/v1/albums/{album_id}"] = load_fixture("album")

    assert await make_catalog(make_http, server).get_album(album_id) == SpotifyAlbum(
        id=album_id,
        title="Fake Album",
        artists=("First Artist",),
        upc="000000000017",
        tracktotal=12,
        track_ids=(spotify_id("T", 1), spotify_id("T", 2)),
    )


async def test_get_artist_releases(
    make_http: MakeHttp, server: Server, load_fixture: LoadFixture
) -> None:
    artist = f"/v1/artists/{spotify_id('A', 1)}"
    third = {"items": [{"id": spotify_id("B", 3)}], "next": None}
    server.routes |= {
        artist: {"name": "First Artist"},
        f"{artist}/albums": load_fixture("artist_albums"),
        f"{artist}/albums?offset=2&limit=2&include_groups=album,single": third,
        f"/v1/albums/{spotify_id('B', 1)}": load_fixture("album"),
        f"/v1/albums/{spotify_id('B', 3)}": load_fixture("album") | {"id": spotify_id("B", 3)},
    }

    found = await make_catalog(make_http, server).get_artist_releases(spotify_id("A", 1), 30)

    assert found.name == "First Artist"
    assert [release.id for release in found.releases] == [spotify_id("B", 1), spotify_id("B", 3)]
    listing = next(r for r in server.requests if r.url.path.endswith("/albums"))
    assert dict(listing.url.params) == {"include_groups": "album,single", "limit": "10"}


async def test_artist_release_limit(
    make_http: MakeHttp, server: Server, load_fixture: LoadFixture
) -> None:
    artist = f"/v1/artists/{spotify_id('A', 1)}"
    server.routes |= {
        artist: {"name": "First Artist"},
        f"{artist}/albums": load_fixture("artist_albums"),
        f"/v1/albums/{spotify_id('B', 1)}": load_fixture("album"),
    }

    found = await make_catalog(make_http, server).get_artist_releases(spotify_id("A", 1), 1)

    assert len(found.releases) == 1
    assert len(server.requests) == 3


async def test_playlist_with_pages(
    make_http: MakeHttp, server: Server, load_fixture: LoadFixture
) -> None:
    server.routes[PLAYLIST_PATH] = load_fixture("playlist")
    server.routes[f"{PLAYLIST_PATH}/items"] = load_fixture("playlist_page2")

    playlist = await make_catalog(make_http, server).get_playlist(PLAYLIST)

    # Position 2 is an episode, and the first page is one entry short.
    assert [
        (entry.position, entry.title, entry.id, entry.track is not None)
        for entry in playlist.entries
    ] == [
        (1, "Fake Song", TRACK.id, True),
        (3, "Demo", None, False),
        (5, "Unavailable track", None, False),
        (6, "Other Song", spotify_id("T", 2), True),
    ]
    assert playlist.entries[0].track == TRACK
    assert playlist.entries[1].artists == ("Garage Band",)
    assert (playlist.title, playlist.owner) == ("Fake Playlist", "Fake User")
    assert (playlist.total, playlist.truncated) == (6, False)
    assert {token for token, _ in server.calls} == {"user"}
    assert server.requests[0].url.params["additional_types"] == "track,episode"


async def test_playlist_older_field_names_and_missing_last_page(
    make_http: MakeHttp, server: Server, load_fixture: LoadFixture
) -> None:
    data = load_fixture("playlist")
    del data["items"]
    data["owner"] = None
    data["tracks"] |= {"next": None, "items": [None, *data["tracks"]["items"]]}
    for item in data["tracks"]["items"][1:]:
        del item["item"]
    server.routes[PLAYLIST_PATH] = data

    playlist = await make_catalog(make_http, server).get_playlist(PLAYLIST)

    assert [entry.position for entry in playlist.entries] == [1, 2, 4]
    assert playlist.owner is None
    assert (playlist.total, playlist.truncated) == (6, True)


async def test_empty_playlist(
    make_http: MakeHttp, server: Server, load_fixture: LoadFixture
) -> None:
    server.routes[PLAYLIST_PATH] = load_fixture("playlist") | {"items": {"items": [], "total": 0}}

    playlist = await make_catalog(make_http, server).get_playlist(PLAYLIST)

    assert (playlist.entries, playlist.total, playlist.truncated) == ((), 0, False)


@pytest.mark.parametrize("next_url", ["https://example.test/v1/x", "same"])
async def test_playlist_paging_url_is_checked(
    make_http: MakeHttp, server: Server, load_fixture: LoadFixture, next_url: str
) -> None:
    data = load_fixture("playlist")
    server.routes[f"{PLAYLIST_PATH}/items"] = load_fixture("playlist_page2") | {
        "next": data["items"]["next"]
    }
    if next_url != "same":
        data["items"]["next"] = next_url
    server.routes[PLAYLIST_PATH] = data

    with pytest.raises(SpotifyApiError, match=r"paging URL outside|same page twice"):
        await make_catalog(make_http, server).get_playlist(PLAYLIST)
    assert all(request.url.host == "api.spotify.com" for request in server.requests)


@pytest.mark.parametrize("login", [None, "user"])
async def test_unusable_login_falls_back_to_the_app_token(
    make_http: MakeHttp, server: Server, load_fixture: LoadFixture, login: str | None
) -> None:
    server.routes[f"user {PLAYLIST_PATH}"] = httpx.Response(401)
    server.routes[f"app {PLAYLIST_PATH}"] = load_fixture("playlist")
    server.routes[f"{PLAYLIST_PATH}/items"] = load_fixture("playlist_page2")

    playlist = await make_catalog(make_http, server, user=login).get_playlist(PLAYLIST)

    assert playlist.total == 6
    assert server.calls[-1][0] == "app"


@pytest.mark.parametrize(
    "answer",
    [
        httpx.Response(401),
        httpx.Response(403),
        httpx.Response(404),
        {"id": PLAYLIST, "name": "Fake Playlist"},
        {"id": PLAYLIST, "name": "Fake Playlist", "tracks": {"href": "x", "total": 5}},
        {"id": PLAYLIST, "name": "Fake Playlist", "items": {"items": [], "total": 5}},
    ],
)
async def test_embed_fallback(
    make_http: MakeHttp, server: Server, load_fixture: LoadFixture, answer: object
) -> None:
    server.routes[PLAYLIST_PATH] = answer
    server.routes[EMBED_PATH] = embed_page(load_fixture("embed_playlist"))

    playlist = await make_catalog(make_http, server).get_playlist(PLAYLIST)

    assert playlist == SpotifyPlaylist(
        id=PLAYLIST,
        title="Fake Playlist",
        owner="Fake User",
        entries=(
            SpotifyEntry(1, "Fake Song", ("Comma, The Artist", "Second Artist"), TRACK.id),
            SpotifyEntry(3, "Demo", ("Garage Band",)),
        ),
        total=3,
    )
    assert server.calls == [("user", PLAYLIST_PATH), ("app", PLAYLIST_PATH), ("", EMBED_PATH)]


async def test_embed_fallback_when_a_later_page_is_withheld(
    make_http: MakeHttp, server: Server, load_fixture: LoadFixture
) -> None:
    server.routes[PLAYLIST_PATH] = load_fixture("playlist")
    server.routes[f"{PLAYLIST_PATH}/items"] = httpx.Response(403)
    server.routes[EMBED_PATH] = embed_page(load_fixture("embed_playlist"))

    playlist = await make_catalog(make_http, server, app=None).get_playlist(PLAYLIST)

    assert playlist.total == 3


async def test_api_failure_does_not_use_the_embed_page(make_http: MakeHttp, server: Server) -> None:
    server.routes[PLAYLIST_PATH] = httpx.Response(500)

    with pytest.raises(SpotifyApiError, match="HTTP 500"):
        await make_catalog(make_http, server).get_playlist(PLAYLIST)
    assert ("", EMBED_PATH) not in server.calls


@pytest.mark.parametrize(
    ("page", "expected"),
    [
        ('<meta name="music:song_count" content="250"/>', (250, True)),
        ('<meta content="100" property="music:song_count">', (100, False)),
        ('<meta name="music:song_count" content="many"/>', (0, True)),
        ("<html></html>", (0, True)),
        (httpx.Response(404), (0, True)),
        (httpx.Response(503), (0, True)),
    ],
)
async def test_full_embed_list(
    make_http: MakeHttp,
    server: Server,
    load_fixture: LoadFixture,
    page: object,
    expected: tuple[int, bool],
) -> None:
    server.routes[EMBED_PATH] = long_embed_page(load_fixture, 100)
    server.routes[f"/playlist/{PLAYLIST}"] = page

    playlist = await make_catalog(make_http, server).get_playlist(PLAYLIST)

    assert len(playlist.entries) == 100
    assert (playlist.total, playlist.truncated) == expected
    assert server.calls[-1] == ("", f"/playlist/{PLAYLIST}")


async def test_embed_list_below_the_limit_is_complete(
    make_http: MakeHttp, server: Server, load_fixture: LoadFixture
) -> None:
    server.routes[EMBED_PATH] = long_embed_page(load_fixture, 99)

    playlist = await make_catalog(make_http, server).get_playlist(PLAYLIST)

    assert (playlist.total, playlist.truncated) == (99, False)


async def test_full_embed_list_with_an_episode_counts_tracks(
    make_http: MakeHttp, server: Server, load_fixture: LoadFixture
) -> None:
    episode = {"uri": f"spotify:episode:{spotify_id('E', 1)}", "title": "Talk"}
    server.routes[EMBED_PATH] = long_embed_page(load_fixture, 99, [episode])
    server.routes[f"/playlist/{PLAYLIST}"] = '<meta name="music:song_count" content="100"/>'

    assert (await make_catalog(make_http, server).get_playlist(PLAYLIST)).truncated


@pytest.mark.parametrize("status", [200, 404])
async def test_missing_playlist(
    make_http: MakeHttp, server: Server, load_fixture: LoadFixture, status: int
) -> None:
    body = embed_page(load_fixture("embed_missing"))
    server.routes[EMBED_PATH] = httpx.Response(status, text=body)

    with pytest.raises(NotFoundError, match="private or does not exist"):
        await make_catalog(make_http, server).get_playlist(PLAYLIST)


@pytest.mark.parametrize(
    ("page", "message"),
    [
        ("<html></html>", "embed page has changed"),
        ('<script id="__NEXT_DATA__">{broken</script>', "embed page has changed"),
        (embed_page([]), "embed page has changed"),
        (embed_page({"props": {"pageProps": {}}}), "embed page has changed"),
        (embed_page({"props": {"pageProps": {"state": {"data": {}}}}}), "embed page has changed"),
        (embed_page({"props": {"pageProps": {"status": 500}}}), "reports HTTP 500"),
        (httpx.Response(403), "returned HTTP 403"),
    ],
)
async def test_unreadable_embed_page(
    make_http: MakeHttp, server: Server, page: object, message: str
) -> None:
    server.routes[EMBED_PATH] = page

    with pytest.raises(SpotifyApiError, match=message):
        await make_catalog(make_http, server).get_playlist(PLAYLIST)
