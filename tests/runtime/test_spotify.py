import json
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs

import httpx
import pytest

from tests.adapters.spotify.conftest import spotify_id
from tests.runtime.test_runtime import (
    SESSION,
    Events,
    fixture,
    refuse,
    runtime_with,
    settings_in,
)
from uyerip.config import Settings
from uyerip.runtime import EventCancelToken, OptionOverrides, Runtime
from uyerip.services.errors import SpotifyAuthRequiredError
from uyerip.services.models import (
    ItemKind,
    ItemRef,
    OutcomeStatus,
    RunReport,
    Service,
    SpotifySession,
)
from uyerip.services.ports import CancelToken

ISRC = "XXFAK2000001"
UPC = "000000000001"
TRACK = ItemRef(ItemKind.TRACK, spotify_id("T", 1), Service.SPOTIFY)
ALBUM = ItemRef(ItemKind.ALBUM, spotify_id("B", 1), Service.SPOTIFY)
ARTIST = ItemRef(ItemKind.ARTIST, spotify_id("A", 1), Service.SPOTIFY)
PLAYLIST = ItemRef(ItemKind.PLAYLIST, spotify_id("P", 1), Service.SPOTIFY)

SPOTIFY_SESSION = SpotifySession(
    access_token="user-access",
    refresh_token="user-refresh",
    expires_at=datetime(2030, 1, 1, tzinfo=UTC),
    authorized_at=datetime(2026, 12, 1, tzinfo=UTC),
    client_id="fake-client",
)


@pytest.fixture(autouse=True)
def require_no_ffmpeg_binary(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("uyerip.runtime.runtime.FfmpegTranscoder.available", lambda self: True)


def settings_with_spotify(tmp_path: Path, **spotify: object) -> Settings:
    section = {
        "client_id": "fake-client",
        "client_secret": "fake-secret",
        "session_file": tmp_path / "spotify.json",
    }
    return settings_in(tmp_path, spotify=section | spotify)


def spotify_track() -> dict[str, Any]:
    return {
        "id": TRACK.id,
        "name": "Example Song",
        "artists": [{"name": "Example Artist"}],
        "duration_ms": 245000,
        "explicit": True,
        "external_ids": {"isrc": ISRC},
        "album": {"name": "Example Album", "total_tracks": 1},
    }


def spotify_response(path: str) -> dict[str, Any]:
    album = {
        "id": ALBUM.id,
        "name": "Example Album",
        "artists": [{"name": "Example Artist"}],
        "total_tracks": 12,
        "external_ids": {"upc": UPC},
        "tracks": {"items": [{"id": TRACK.id}]},
    }
    playlist = {
        "id": PLAYLIST.id,
        "name": "Fake Playlist",
        "owner": {"display_name": "Fake User"},
        "items": {"items": [{"item": spotify_track()}], "total": 1},
    }
    responses: dict[str, dict[str, Any]] = {
        f"/v1/tracks/{TRACK.id}": spotify_track(),
        f"/v1/albums/{ALBUM.id}": album,
        f"/v1/artists/{ARTIST.id}": {"name": "Example Artist"},
        f"/v1/artists/{ARTIST.id}/albums": {"items": [{"id": ALBUM.id}], "next": None},
        f"/v1/playlists/{PLAYLIST.id}": playlist,
    }
    return responses[path]


def tidal_response(request: httpx.Request) -> dict[str, Any]:  # noqa: PLR0911 - one per route
    path = request.url.path
    if path == "/v2/tracks":
        assert request.url.params["filter[isrc]"] == ISRC
        return fixture("openapi_tracks")
    if path == "/v2/albums":
        return fixture("openapi_albums")

    track = fixture("track") | {"isrc": ISRC}
    if path.endswith("/items/credits"):
        return {"limit": 100, "offset": 0, "totalNumberOfItems": 0, "items": []}
    if path.endswith("/items"):
        items = [{"type": "track", "item": track}]
        return {"limit": 100, "offset": 0, "totalNumberOfItems": 1, "items": items}
    if path.startswith("/v1/artists/"):
        items = [] if "filter" in request.url.params else [fixture("album")]
        return {"limit": 100, "offset": 0, "totalNumberOfItems": len(items), "items": items}
    if path.startswith("/v1/tracks/"):
        return track
    assert path.startswith("/v1/albums/"), path
    return fixture("album")


class Services:
    """Fake Spotify and Tidal; records the requests."""

    def __init__(self) -> None:
        self.requests: list[httpx.Request] = []
        self.spotify_down = False

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        match request.url.host:
            case "accounts.spotify.com":
                form = parse_qs(request.content.decode())
                if self.spotify_down:
                    return httpx.Response(503)
                token = {"access_token": "app-access", "expires_in": 3600}
                if form["grant_type"] == ["authorization_code"]:
                    token["refresh_token"] = "user-refresh"
                return httpx.Response(200, json=token)
            case "api.spotify.com":
                return httpx.Response(200, json=spotify_response(request.url.path))
            case _:
                return httpx.Response(200, json=tidal_response(request))


async def dry_run(
    runtime: Runtime, refs: list[ItemRef], overrides: OptionOverrides | None = None
) -> RunReport:
    options = runtime.options(overrides or OptionOverrides(dry_run=True))
    request = runtime.new_request(refs, options)
    return await runtime.execute(request, Events(), EventCancelToken())


@pytest.mark.parametrize("ref", [TRACK, ALBUM, ARTIST, PLAYLIST], ids=lambda ref: ref.kind.value)
async def test_dry_run_of_a_spotify_reference(tmp_path: Path, ref: ItemRef) -> None:
    services = Services()
    async with runtime_with(settings_with_spotify(tmp_path), services) as runtime:
        runtime.store.save(SESSION)

        report = await dry_run(runtime, [ref])

    assert [outcome.status for outcome in report.outcomes] == [OutcomeStatus.PLANNED]
    [outcome] = report.to_dict()["outcomes"]
    assert outcome["source"] == str(ref)
    assert outcome["ref"] == "track:90000001"
    api = [item for item in services.requests if item.url.host == "api.spotify.com"]
    assert {item.headers["Authorization"] for item in api} == {"Bearer app-access"}


async def test_a_spotify_failure_leaves_tidal_references_running(tmp_path: Path) -> None:
    services = Services()
    services.spotify_down = True
    async with runtime_with(settings_with_spotify(tmp_path), services) as runtime:
        runtime.store.save(SESSION)

        report = await dry_run(runtime, [TRACK, ItemRef(ItemKind.TRACK, "90000001")])

    failed, planned = report.outcomes
    assert (failed.status, failed.ref, failed.error_kind) == (
        OutcomeStatus.FAILED,
        TRACK,
        "SpotifyApiError",
    )
    assert planned.status is OutcomeStatus.PLANNED


async def test_without_a_client_id_spotify_references_fail(tmp_path: Path) -> None:
    services = Services()
    settings = settings_with_spotify(tmp_path, client_id=None)
    async with runtime_with(settings, services) as runtime:
        runtime.store.save(SESSION)

        report = await dry_run(runtime, [TRACK])

        with pytest.raises(SpotifyAuthRequiredError, match="not configured"):
            await runtime.spotify_login(lambda url: None, EventCancelToken())

    assert report.outcomes[0].error_kind == "SpotifyAuthRequiredError"
    assert services.requests == []


async def test_a_tidal_run_does_not_touch_spotify(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    services = Services()

    def load() -> SpotifySession:
        raise AssertionError("the Spotify session was read")

    async with runtime_with(settings_with_spotify(tmp_path), services) as runtime:
        runtime.store.save(SESSION)
        monkeypatch.setattr(runtime.spotify_store, "load", load)

        report = await dry_run(runtime, [ItemRef(ItemKind.TRACK, "90000001")])

    assert report.planned == 1
    assert not any("spotify" in item.url.host for item in services.requests)


async def test_without_a_client_secret_the_login_reads_spotify(tmp_path: Path) -> None:
    services = Services()
    settings = settings_with_spotify(tmp_path, client_secret=None)
    async with runtime_with(settings, services) as runtime:
        runtime.store.save(SESSION)
        runtime.spotify_store.save(SPOTIFY_SESSION)

        report = await dry_run(runtime, [TRACK])

    assert report.planned == 1
    [api] = [item for item in services.requests if item.url.host == "api.spotify.com"]
    assert api.headers["Authorization"] == "Bearer user-access"


async def test_retry_keeps_match_by_title(tmp_path: Path) -> None:
    services = Services()
    async with runtime_with(settings_with_spotify(tmp_path), services) as runtime:
        runtime.store.save(SESSION)
        first = runtime.new_request([TRACK], runtime.options(OptionOverrides(match_by_title=True)))
        await runtime.execute(first, Events(), EventCancelToken())

        retry = await runtime.retry_request(first.request_id, dry_run=True)

    assert retry.refs == (TRACK,)
    assert retry.options.match_by_title is True


class FakeListener:
    """Listener that receives the code at once, without opening a port."""

    def __init__(self, port: int) -> None:
        self.redirect_uri = f"http://127.0.0.1:{port}/callback"

    def listen(self, state: str) -> FakeListener:
        return self

    async def __aenter__(self) -> Callable[[], Any]:
        async def wait() -> str:
            return "fake-code"

        return wait

    async def __aexit__(self, *exc_info: object) -> None:
        return None


async def test_login_status_and_logout(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("uyerip.runtime.runtime.LoopbackListener", FakeListener)
    urls: list[str] = []
    settings = settings_with_spotify(tmp_path, callback_port=9999)
    cancel: CancelToken = EventCancelToken()
    async with runtime_with(settings, Services()) as runtime:
        session = await runtime.spotify_login(urls.append, cancel)

        assert (await runtime.spotify_status()).logged_in is True
        assert session.refresh_token == "user-refresh"
        assert "127.0.0.1%3A9999" in urls[0]
        assert json.loads((tmp_path / "spotify.json").read_text())["client_id"] == "fake-client"

    async with runtime_with(settings_with_spotify(tmp_path, client_id=None), refuse) as runtime:
        assert await runtime.spotify_logout() is True
        assert (await runtime.spotify_status()).logged_in is False
