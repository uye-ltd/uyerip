import asyncio
from collections.abc import Callable, Mapping, Sequence
from typing import Final

from pydantic import BaseModel, ValidationError

from uyerip.adapters.tidal.http import Params, TidalApi
from uyerip.adapters.tidal.schemas import (
    AlbumModel,
    ArtistModel,
    CreditsEntry,
    ItemEntry,
    LyricsModel,
    Page,
    PlaylistModel,
    TrackModel,
    album_hit,
    artist_hit,
    playlist_hit,
    to_album,
    to_credits,
    to_lyrics,
    to_playlist,
    to_track,
    track_hit,
)
from uyerip.services.concurrency import gather_all
from uyerip.services.errors import InvalidInputError, NotFoundError, TidalApiError
from uyerip.services.models import (
    Album,
    AlbumCandidate,
    Credits,
    FavoritesKind,
    ItemKind,
    Lyrics,
    Mix,
    Playlist,
    SearchHit,
    Track,
    TrackCandidate,
)
from uyerip.utils.log import get_logger

PAGE_SIZE: Final = 100

_SEARCH: Final[Mapping[ItemKind, Callable[[object], SearchHit]]] = {
    ItemKind.TRACK: lambda item: track_hit(TrackModel.model_validate(item)),
    ItemKind.ALBUM: lambda item: album_hit(AlbumModel.model_validate(item)),
    ItemKind.ARTIST: lambda item: artist_hit(ArtistModel.model_validate(item)),
    ItemKind.PLAYLIST: lambda item: playlist_hit(PlaylistModel.model_validate(item)),
}

log = get_logger()


def _validate[M: BaseModel](model: type[M], data: object, what: str) -> M:
    try:
        return model.model_validate(data)
    except ValidationError as error:
        raise TidalApiError(f"Unexpected Tidal response for {what}: {error}") from error


class TidalCatalog:
    """`Catalog` backed by Tidal API v1.

    Not yet verified against the live API: `mixes/{id}/items`, `users/{uid}/favorites/*`,
    `albums/{id}/items/credits`, and `tracks/{id}/lyrics`.
    """

    def __init__(self, api: TidalApi, *, page_concurrency: int = 4) -> None:
        self._api = api
        self._pages = asyncio.Semaphore(page_concurrency)

    async def get_track(self, track_id: str) -> Track:
        """Fetch one track."""
        data = await self._api.get(f"tracks/{track_id}")
        return to_track(_validate(TrackModel, data, f"track {track_id}"))

    async def get_album(self, album_id: str) -> Album:
        """Fetch one album."""
        data = await self._api.get(f"albums/{album_id}")
        return to_album(_validate(AlbumModel, data, f"album {album_id}"))

    async def get_album_tracks(self, album_id: str) -> Sequence[Track]:
        """Fetch all tracks of an album in order; videos are skipped."""
        return await self._item_tracks(f"albums/{album_id}/items")

    async def get_album_credits(self, album_id: str) -> Mapping[str, Credits]:
        """Fetch credits of an album's tracks, keyed by track ID."""
        path = f"albums/{album_id}/items/credits"
        items = await self._collect(path, {"replace": "true", "includeContributors": "true"})
        by_track: dict[str, Credits] = {}
        for raw in items:
            entry = _validate(CreditsEntry, raw, path)
            if entry.type != "track":
                continue
            track = _validate(TrackModel, entry.item, path)
            by_track[str(track.id)] = to_credits(entry.credits)
        return by_track

    async def get_playlist(self, playlist_id: str) -> Playlist:
        """Fetch one playlist."""
        data = await self._api.get(f"playlists/{playlist_id}")
        return to_playlist(_validate(PlaylistModel, data, f"playlist {playlist_id}"))

    async def get_playlist_tracks(self, playlist_id: str) -> Sequence[Track]:
        """Fetch all tracks of a playlist in order; videos are dropped."""
        return await self._item_tracks(f"playlists/{playlist_id}/items")

    async def get_mix(self, mix_id: str) -> Mix:
        """Check that a mix exists and return it with the title `Mix {id}`.

        API v1 has no mix metadata endpoint, so the title is a fallback.
        """
        await self._api.get(f"mixes/{mix_id}/items", {"limit": 1, "offset": 0})
        return Mix(mix_id, f"Mix {mix_id}")

    async def get_mix_tracks(self, mix_id: str) -> Sequence[Track]:
        """Fetch all tracks of a mix in order."""
        return await self._item_tracks(f"mixes/{mix_id}/items")

    async def get_artist_albums(
        self,
        artist_id: str,
        *,
        include_eps_singles: bool,
    ) -> Sequence[Album]:
        """Fetch an artist's albums, then EPs and singles when requested; duplicates dropped."""
        path = f"artists/{artist_id}/albums"
        items = list(await self._collect(path))
        if include_eps_singles:
            items.extend(await self._collect(path, {"filter": "EPSANDSINGLES"}))

        albums: dict[str, Album] = {}
        for raw in items:
            album = to_album(_validate(AlbumModel, raw, path))
            albums.setdefault(album.id, album)
        return list(albums.values())

    async def get_favorites(self, kind: FavoritesKind) -> Sequence[Track | Album | Playlist]:
        """Fetch the user's favorites, newest first."""
        session = await self._api.session()
        path = f"users/{session.user_id}/favorites/{kind}"
        items = await self._collect(path, {"order": "DATE", "orderDirection": "DESC"})
        result: list[Track | Album | Playlist] = []
        for raw in items:
            item = _validate(ItemEntry, raw, path).item
            match kind:
                case FavoritesKind.TRACKS:
                    result.append(to_track(_validate(TrackModel, item, path)))
                case FavoritesKind.ALBUMS:
                    result.append(to_album(_validate(AlbumModel, item, path)))
                case FavoritesKind.PLAYLISTS:
                    result.append(to_playlist(_validate(PlaylistModel, item, path)))
        return result

    async def get_lyrics(self, track_id: str) -> Lyrics | None:
        """Fetch lyrics; None when Tidal has none or the lyrics service refuses."""
        try:
            data = await self._api.get(f"tracks/{track_id}/lyrics")
        except (NotFoundError, TidalApiError) as error:
            log.debug("no lyrics", track_id=track_id, reason=str(error))
            return None
        lyrics = to_lyrics(_validate(LyricsModel, data, f"lyrics of track {track_id}"))
        if lyrics is None:
            log.debug("no lyrics", track_id=track_id, reason="empty")
        return lyrics

    async def search(self, kind: ItemKind, query: str, limit: int) -> Sequence[SearchHit]:
        """Search tracks, albums, artists, or playlists; at most 100 results."""
        mapper = _SEARCH.get(kind)
        if mapper is None:
            raise InvalidInputError(
                f"Cannot search for {kind}; expected one of track, album, artist, playlist"
            )

        path = f"search/{kind}s"
        data = await self._api.get(path, {"query": query, "limit": min(limit, PAGE_SIZE)})
        page = _validate(Page, data, path)
        try:
            return [mapper(item) for item in page.items[:limit]]
        except ValidationError as error:
            raise TidalApiError(f"Unexpected Tidal response for {path}: {error}") from error

    async def find_tracks(self, isrc: str) -> Sequence[TrackCandidate]:
        """Find every track with an ISRC; not implemented yet."""
        raise NotImplementedError

    async def find_albums(self, upcs: Sequence[str]) -> Sequence[AlbumCandidate]:
        """Find every album with one of the UPCs; not implemented yet."""
        raise NotImplementedError

    async def search_tracks(self, query: str, limit: int) -> Sequence[TrackCandidate]:
        """Search for track candidates; not implemented yet."""
        raise NotImplementedError

    async def search_albums(self, query: str, limit: int) -> Sequence[AlbumCandidate]:
        """Search for album candidates; not implemented yet."""
        raise NotImplementedError

    async def _item_tracks(self, path: str) -> list[Track]:
        tracks: list[Track] = []
        for raw in await self._collect(path):
            entry = _validate(ItemEntry, raw, path)
            if entry.type == "track":
                tracks.append(to_track(_validate(TrackModel, entry.item, path)))
        return tracks

    async def _collect(self, path: str, params: Params | None = None) -> list[object]:
        """Fetch every page: the first, then the rest concurrently, in order."""
        first = await self._page(path, params, 0)
        offsets = range(PAGE_SIZE, first.total, PAGE_SIZE)
        pages = await gather_all(self._page(path, params, offset) for offset in offsets)
        items = list(first.items)
        for page in pages:
            items.extend(page.items)
        return items

    async def _page(self, path: str, params: Params | None, offset: int) -> Page:
        query = {**(params or {}), "limit": PAGE_SIZE, "offset": offset}
        async with self._pages:
            data = await self._api.get(path, query)
        return _validate(Page, data, path)
