from typing import Final

import httpx

from uyerip.adapters.http import Params
from uyerip.adapters.spotify.embed import SpotifyEmbed
from uyerip.adapters.spotify.http import SpotifyApi
from uyerip.adapters.spotify.schemas import (
    UNAVAILABLE_TITLE,
    AlbumModel,
    ArtistAlbums,
    ArtistModel,
    PlaylistModel,
    PlaylistPage,
    TrackModel,
    parse_model,
)
from uyerip.services.concurrency import gather_all
from uyerip.services.errors import NotFoundError, SpotifyApiError, SpotifyAuthRequiredError
from uyerip.services.models import (
    SpotifyAlbum,
    SpotifyArtist,
    SpotifyEntry,
    SpotifyPlaylist,
    SpotifyTrack,
)
from uyerip.utils.log import get_logger

# Largest page of artist releases that Spotify accepts from every app.
RELEASES_PAGE: Final = 10

# Statuses of a playlist that these credentials cannot read but another source may.
_UNREADABLE: Final = frozenset(
    {httpx.codes.UNAUTHORIZED, httpx.codes.FORBIDDEN, httpx.codes.NOT_FOUND}
)

log = get_logger()


class SpotifyWebCatalog:
    """`SpotifyCatalog` over the Web API, with the embed page for playlists the API withholds.

    `user` reads with the user's login and `app` with the app token; without a client secret `app`
    is None and everything is read with the login.
    """

    def __init__(self, user: SpotifyApi, app: SpotifyApi | None, embed: SpotifyEmbed) -> None:
        self._api = app or user
        self._playlist_apis = (user, app) if app else (user,)
        self._embed = embed

    async def get_track(self, track_id: str) -> SpotifyTrack:
        """Fetch one track with its ISRC."""
        path = f"tracks/{track_id}"
        return parse_model(TrackModel, await self._api.get(path), path).to_track(track_id)

    async def get_album(self, album_id: str) -> SpotifyAlbum:
        """Fetch one album with its UPC and up to 50 of its first track IDs."""
        path = f"albums/{album_id}"
        return parse_model(AlbumModel, await self._api.get(path), path).to_album()

    async def get_artist_releases(self, artist_id: str, limit: int) -> SpotifyArtist:
        """Fetch an artist and up to `limit` albums and singles, each loaded for its UPC."""
        path = f"artists/{artist_id}"
        artist = parse_model(ArtistModel, await self._api.get(path), path)
        album_ids = await self._release_ids(f"{path}/albums", limit)
        releases = await gather_all(self._release(album_id) for album_id in album_ids)
        found = tuple(release for release in releases if release is not None)
        return SpotifyArtist(artist_id, artist.name or "", found)

    async def get_playlist(self, playlist_id: str) -> SpotifyPlaylist:
        """Fetch a playlist with the login, the app token, or the embed page, in this order."""
        for api in self._playlist_apis:
            try:
                playlist = await _read_playlist(api, playlist_id)
            except SpotifyAuthRequiredError as error:
                log.info("spotify credentials not usable for a playlist", reason=str(error))
                continue
            if playlist is not None:
                return playlist
        return await self._embed.get_playlist(playlist_id)

    async def _release(self, album_id: str) -> SpotifyAlbum | None:
        try:
            return await self.get_album(album_id)
        except NotFoundError:
            return None

    async def _release_ids(self, path: str, limit: int) -> list[str]:
        params: Params = {"include_groups": "album,single", "limit": min(limit, RELEASES_PAGE)}
        page = parse_model(ArtistAlbums, await self._api.get(path, params), path)
        found = [album.id for album in page.items if album.id]
        seen: set[str] = set()
        while page.next and len(found) < limit:
            _check_new(page.next, seen)
            page = parse_model(ArtistAlbums, await self._api.get(page.next), path)
            found += [album.id for album in page.items if album.id]
        return list(dict.fromkeys(found))[:limit]


async def _read_playlist(api: SpotifyApi, playlist_id: str) -> SpotifyPlaylist | None:
    """Read a playlist with all its pages; None when these credentials do not give its contents."""
    path = f"playlists/{playlist_id}"
    # Without the parameter Spotify shows episodes as if they were tracks.
    response = await api.request(path, {"additional_types": "track,episode"})
    if response.status_code in _UNREADABLE:
        return None
    playlist = parse_model(PlaylistModel, api.read(response, path), path)
    page = playlist.items or playlist.tracks
    total = page.total if page else 0

    entries: list[SpotifyEntry] = []
    last = 0
    seen: set[str] = set()
    while True:
        if page is None or page.items is None:
            return None
        last = _add_entries(entries, page, last)
        if not page.next:
            break
        _check_new(page.next, seen)
        response = await api.request(page.next)
        if response.status_code in _UNREADABLE:
            return None
        page = parse_model(PlaylistPage, api.read(response, path), path)

    if total and not last:
        return None
    return SpotifyPlaylist(
        id=playlist_id,
        title=playlist.name,
        owner=playlist.owner_name,
        entries=tuple(entries),
        total=max(total, last),
        truncated=total > last,
    )


def _add_entries(entries: list[SpotifyEntry], page: PlaylistPage, last: int) -> int:
    """Append the entries of a page and return the position of the last one.

    A page can be shorter than requested, so positions follow its offset.
    """
    start = max(page.offset, last) + 1
    items = page.items or []
    for position, item in enumerate(items, start=start):
        entry = item.to_entry(position) if item else SpotifyEntry(position, UNAVAILABLE_TITLE)
        if entry is not None:
            entries.append(entry)
    return start + len(items) - 1 if items else last


def _check_new(url: str, seen: set[str]) -> None:
    if url in seen:
        raise SpotifyApiError("Spotify returned the same page twice")
    seen.add(url)
