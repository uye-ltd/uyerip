import json
from pathlib import Path
from typing import Any

import mutagen
import pytest
from typer.testing import CliRunner

from tests.integration.conftest import LiveEnv
from uyerip.adapters.tidal.catalog import TidalCatalog
from uyerip.cli.app import app
from uyerip.services.errors import NotFoundError, TidalApiError
from uyerip.services.models import (
    Album,
    Credits,
    FavoritesKind,
    ItemKind,
    Playlist,
    Track,
)

pytestmark = [pytest.mark.enable_socket, pytest.mark.timeout(180)]

runner = CliRunner()


def run_json(args: list[str]) -> Any:  # noqa: ANN401 - the JSON shape differs per command
    result = runner.invoke(app, ["-f", "json", *args])
    assert result.exit_code == 0, result.output
    return json.loads(result.stdout)


def test_auth_status_is_logged_in(live_env: LiveEnv) -> None:
    data = run_json(["auth", "status"])

    assert data["logged_in"] is True
    assert data["user_id"]


def test_dry_run_plans_an_album(live_env: LiveEnv) -> None:
    album_id = live_env.require_id("ALBUM_ID", "a Tidal album ID")

    report = run_json(["download", f"album:{album_id}", "--dry-run"])

    assert report["outcomes"]
    assert {outcome["status"] for outcome in report["outcomes"]} == {"planned"}
    assert not live_env.downloads.exists()


def test_download_one_track_then_skip_it(live_env: LiveEnv) -> None:
    track_id = live_env.require_id("TRACK_ID", "a streamable Tidal track ID")

    first = run_json(["download", f"track:{track_id}", "-q", "LOW"])
    second = run_json(["download", f"track:{track_id}", "-q", "LOW"])

    assert [outcome["status"] for outcome in first["outcomes"]] == ["downloaded"]
    path = Path(first["outcomes"][0]["path"])
    assert path.is_file()
    assert path.is_relative_to(live_env.downloads)
    tags = mutagen.File(path, easy=True)
    assert tags is not None
    assert tags["title"]
    assert tags["artist"]
    assert [outcome["status"] for outcome in second["outcomes"]] == ["skipped"]


def plan_spotify(live_env: LiveEnv, kind: str) -> list[dict[str, Any]]:
    """Dry-run the Spotify item from `UYERIP_LIVE_SPOTIFY_<kind>_ID` and return its outcomes."""
    item_id = live_env.require_id(f"SPOTIFY_{kind.upper()}_ID", f"a Spotify {kind} ID")
    credentials = live_env.settings.spotify
    if credentials.client_id is None or credentials.client_secret is None:
        pytest.skip("set UYERIP_SPOTIFY__CLIENT_ID and UYERIP_SPOTIFY__CLIENT_SECRET")

    ref = f"spotify:{kind}:{item_id}"
    result = runner.invoke(app, ["-f", "json", "download", ref, "--dry-run"])

    # 3 reports unmatched items, which a playlist or discography can have.
    assert result.exit_code in {0, 3}, result.output
    assert not live_env.downloads.exists()
    outcomes: list[dict[str, Any]] = json.loads(result.stdout)["outcomes"]
    assert {outcome["source"] for outcome in outcomes} == {ref}
    return outcomes


@pytest.mark.parametrize("kind", ["track", "album"])
def test_dry_run_matches_a_spotify_item(live_env: LiveEnv, kind: str) -> None:
    outcomes = plan_spotify(live_env, kind)

    assert outcomes
    assert {outcome["status"] for outcome in outcomes} == {"planned"}


@pytest.mark.timeout(600)
@pytest.mark.parametrize("kind", ["artist", "playlist"])
def test_dry_run_plans_a_spotify_collection(live_env: LiveEnv, kind: str) -> None:
    outcomes = plan_spotify(live_env, kind)

    assert "planned" in {outcome["status"] for outcome in outcomes}


def test_search_returns_hits(live_env: LiveEnv) -> None:
    hits = run_json(["search", "album", "dark side of the moon", "--limit", "5"])

    assert hits


async def test_probe_mix_items(catalog: TidalCatalog, live_env: LiveEnv) -> None:
    mix_id = live_env.require_id("MIX_ID", "a Tidal mix ID (for example from a track's radio)")

    try:
        mix = await catalog.get_mix(mix_id)
        tracks = await catalog.get_mix_tracks(mix_id)
    except (NotFoundError, TidalApiError) as error:
        pytest.skip(f"mixes/{{id}}/items is unavailable for this account or region: {error}")

    assert mix.id == mix_id
    assert tracks
    assert all(isinstance(track, Track) and track.id for track in tracks)


@pytest.mark.parametrize(
    ("kind", "expected"),
    [
        (FavoritesKind.TRACKS, Track),
        (FavoritesKind.ALBUMS, Album),
        (FavoritesKind.PLAYLISTS, Playlist),
    ],
)
async def test_probe_favorites(catalog: TidalCatalog, kind: FavoritesKind, expected: type) -> None:
    try:
        items = await catalog.get_favorites(kind)
    except (NotFoundError, TidalApiError) as error:
        pytest.skip(f"favorites/{kind} is unavailable for this account or region: {error}")

    if not items:
        pytest.skip(f"the account has no favorite {kind}; the response shape was not checked")
    assert all(isinstance(item, expected) for item in items)


async def test_probe_album_credits(catalog: TidalCatalog, live_env: LiveEnv) -> None:
    album_id = live_env.require_id("ALBUM_ID", "a Tidal album ID")

    try:
        album_credits = await catalog.get_album_credits(album_id)
    except (NotFoundError, TidalApiError) as error:
        pytest.skip(f"albums/{{id}}/items/credits is unavailable: {error}")

    if not album_credits:
        pytest.skip("the album returned no credits; the response shape was not checked")
    assert all(
        isinstance(key, str) and isinstance(value, Credits) for key, value in album_credits.items()
    )


async def test_probe_lyrics(catalog: TidalCatalog, live_env: LiveEnv) -> None:
    track_id = live_env.require_id("TRACK_ID", "a streamable Tidal track ID")

    lyrics = await catalog.get_lyrics(track_id)

    if lyrics is None:
        pytest.skip("the track has no lyrics, or the lyrics endpoint refuses this account")
    assert lyrics.plain or lyrics.synced


async def test_probe_search_kinds(catalog: TidalCatalog) -> None:
    hits = await catalog.search(ItemKind.TRACK, "money", 3)

    assert hits
