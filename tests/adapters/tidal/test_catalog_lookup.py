from collections.abc import Callable
from typing import Any

import httpx
import pytest

from tests.adapters.tidal.conftest import StaticCredentials
from uyerip.adapters.tidal.catalog import MAX_LOOKUP_PAGES, TidalCatalog
from uyerip.adapters.tidal.http import OPEN_API_URL, TidalApi, TidalHttp
from uyerip.services.errors import TidalApiError
from uyerip.services.models import Artist

type Load = Callable[[str], dict[str, Any]]
type Handler = Callable[[httpx.Request], httpx.Response]
type MakeHttp = Callable[[Handler], TidalHttp]
type MakeCatalog = Callable[[Handler], TidalCatalog]


@pytest.fixture
def make_catalog(make_http: MakeHttp) -> MakeCatalog:
    def make(handler: Handler) -> TidalCatalog:
        http = make_http(handler)
        credentials = StaticCredentials()
        open_api = TidalApi(http, credentials, base_url=OPEN_API_URL)
        return TidalCatalog(TidalApi(http, credentials), open_api)

    return make


def recording(
    respond: Callable[[httpx.Request], dict[str, Any]],
) -> tuple[Handler, list[httpx.Request]]:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json=respond(request))

    return handler, seen


async def test_find_tracks(make_catalog: MakeCatalog, load_fixture: Load) -> None:
    handler, seen = recording(lambda _: load_fixture("openapi_tracks"))

    found = await make_catalog(handler).find_tracks("XXAAA0000001")

    assert [(item.id, item.album_id) for item in found] == [
        ("90000001", "80000001"),
        ("90000002", "80000002"),
    ]
    first, second = found
    assert first.title == "Example Song (Remastered)"
    assert first.album_title == "Example Album (Deluxe)"
    assert (first.album_tracktotal, first.duration) == (12, 264.0)
    assert (first.explicit, first.streamable) == (True, True)
    assert (second.duration, second.streamable) == (3723.5, False)
    assert seen[0].url.host == "openapi.tidal.com"
    assert seen[0].url.path == "/v2/tracks"
    assert seen[0].url.params["filter[isrc]"] == "XXAAA0000001"
    assert seen[0].url.params["include"] == "albums"
    assert seen[0].url.params["countryCode"] == "US"


async def test_find_albums_batches_codes(make_catalog: MakeCatalog, load_fixture: Load) -> None:
    handler, seen = recording(lambda _: load_fixture("openapi_albums"))
    codes = [f"{index:012}" for index in range(1, 22)]

    found = await make_catalog(handler).find_albums(codes)

    [album] = found
    assert (album.id, album.upc, album.tracktotal) == ("80000001", "000000000001", 12)
    assert album.artists == (Artist("7000001", "Example Artist"),)
    assert album.streamable
    assert [len(request.url.params["filter[barcodeId]"].split(",")) for request in seen] == [20, 1]
    assert seen[0].url.params["include"] == "artists"


async def test_lookup_follows_next_pages(make_catalog: MakeCatalog, load_fixture: Load) -> None:
    def respond(request: httpx.Request) -> dict[str, Any]:
        body = load_fixture("openapi_albums")
        if "page[cursor]" not in request.url.params:
            body["links"]["next"] = "/albums?page%5Bcursor%5D=abc"
        else:
            body["data"][0]["id"] = "80000003"
        return body

    handler, seen = recording(respond)

    found = await make_catalog(handler).find_albums(["000000000001"])

    assert [item.id for item in found] == ["80000001", "80000003"]
    assert seen[1].url.params["page[cursor]"] == "abc"
    assert seen[1].url.params["filter[barcodeId]"] == "000000000001"


async def test_lookup_stops_at_the_page_limit(make_catalog: MakeCatalog) -> None:
    handler, seen = recording(lambda _: {"data": [], "links": {"next": "/x?page%5Bcursor%5D=a"}})

    assert await make_catalog(handler).find_tracks("XXAAA0000001") == []
    assert len(seen) == MAX_LOOKUP_PAGES


@pytest.mark.parametrize(
    "body",
    [
        {"data": [], "links": {"next": "/tracks?page=2"}},
        {"data": [{"id": "1", "type": "tracks", "attributes": {}}]},
    ],
)
async def test_lookup_rejects_unexpected_responses(
    make_catalog: MakeCatalog, body: dict[str, Any]
) -> None:
    handler, _ = recording(lambda _: body)

    with pytest.raises(TidalApiError, match="Unexpected Tidal response"):
        await make_catalog(handler).find_tracks("XXAAA0000001")


async def test_lookup_error_shows_detail(make_catalog: MakeCatalog) -> None:
    body = {"errors": [{"status": "400", "detail": "Must be a valid barcode"}]}
    catalog = make_catalog(lambda _: httpx.Response(400, json=body))

    with pytest.raises(TidalApiError, match="HTTP 400 for albums: Must be a valid barcode"):
        await catalog.find_albums(["000000000001"])


@pytest.mark.parametrize(("path", "fixture"), [("tracks", "track"), ("albums", "album")])
async def test_search_candidates(
    make_catalog: MakeCatalog, load_fixture: Load, path: str, fixture: str
) -> None:
    handler, seen = recording(lambda _: {"items": [load_fixture(fixture)] * 3})
    catalog = make_catalog(handler)

    if path == "tracks":
        tracks = await catalog.search_tracks("example", 2)
        assert [(item.album_tracktotal, item.streamable) for item in tracks] == [(0, True)] * 2
        assert tracks[0].artists
    else:
        albums = await catalog.search_albums("example", 2)
        assert [(item.streamable, item.upc is not None) for item in albums] == [(True, True)] * 2
        assert albums[0].tracktotal > 0

    assert seen[0].url.path == f"/v1/search/{path}"
    assert seen[0].url.params["limit"] == "2"
