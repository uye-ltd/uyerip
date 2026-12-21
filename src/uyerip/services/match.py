import re
import unicodedata
from collections import Counter
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from typing import Final

from uyerip.services.concurrency import gather_all
from uyerip.services.errors import NotFoundError
from uyerip.services.models import (
    AlbumCandidate,
    Artist,
    SpotifyAlbum,
    SpotifyArtist,
    SpotifyTrack,
    TrackCandidate,
    join_artists,
)
from uyerip.services.ports import Catalog, SpotifyCatalog

# Releases of an artist compared by UPC to find the Tidal artist.
ARTIST_RELEASES: Final = 10

# Tracks of an album compared by ISRC when its UPC is not on Tidal.
ALBUM_SAMPLE: Final = 5

TITLE_SEARCH_LIMIT: Final = 20
MAX_DURATION_DIFFERENCE: Final = 2.0

# Enough releases to accept an artist whose name differs.
_SURE_RELEASES: Final = 2

_UPC_DIGITS: Final = 12
_ISRC: Final = re.compile(r"[A-Z]{2}[A-Z0-9]{3}[0-9]{7}")
_UPC: Final = re.compile(r"[0-9]{8,14}")
_NON_WORD: Final = re.compile(r"[\W_]+")

# `(feat. X)` in brackets, or `feat. X` up to the next bracket, ` - `, or the end.
_FEATURED: Final = re.compile(
    r"\s*[(\[]\s*(?:feat|ft|featuring)\b[^)\]]*[)\]]"
    r"|\s+(?:feat\.?|ft\.?|featuring)\s.*?(?=\s+-\s|\s*[(\[]|$)",
    re.IGNORECASE,
)


@dataclass(frozen=True, slots=True)
class Match:
    """Tidal item found for a Spotify item; a match by title has a warning."""

    id: str
    title: str
    warnings: tuple[str, ...] = ()


def title_key(title: str) -> str:
    """Normalize a title for comparison: case, punctuation, and spaces are ignored."""
    text = unicodedata.normalize("NFKC", title).casefold()
    return " ".join(_NON_WORD.sub(" ", text).split())


def strip_featured(title: str) -> str:
    """Remove featured artists from a title."""
    return _FEATURED.sub("", title).strip()


def isrc_key(isrc: str | None) -> str | None:
    """Return an ISRC in uppercase without separators, or None when it is missing or malformed."""
    text = (isrc or "").replace("-", "").strip().upper()
    return text if _ISRC.fullmatch(text) else None


def upc_key(upc: str | None) -> str | None:
    """Return a UPC with uniform zero padding, or None when it is missing or malformed."""
    text = (upc or "").strip()
    return text.lstrip("0").zfill(_UPC_DIGITS) if _UPC.fullmatch(text) else None


def describe(title: str, artists: Sequence[str]) -> str:
    """Name an item for messages, such as `"Song" by A, B`."""
    return f'"{title}" by {", ".join(artists)}' if artists else f'"{title}"'


def rank_tracks(track: SpotifyTrack, candidates: Iterable[TrackCandidate]) -> list[TrackCandidate]:
    """Order candidates from best to worst.

    Streamable tracks come first, then those with the same album title, album length, and explicit
    flag, then the closest duration. IDs make the order independent of the response order.
    """
    album = title_key(track.album_title)
    return sorted(
        candidates,
        key=lambda item: (
            not item.streamable,
            title_key(item.album_title) != album,
            item.album_tracktotal != track.album_tracktotal,
            item.explicit != track.explicit,
            abs(item.duration - track.duration),
            _id_key(item.id),
        ),
    )


def rank_albums(album: SpotifyAlbum, candidates: Iterable[AlbumCandidate]) -> list[AlbumCandidate]:
    """Order candidates: streamable, then the same title, then the same number of tracks."""
    title = title_key(album.title)
    return sorted(
        candidates,
        key=lambda item: (
            not item.streamable,
            title_key(item.title) != title,
            item.tracktotal != album.tracktotal,
            _id_key(item.id),
        ),
    )


def _id_key(item_id: str) -> tuple[int, str]:
    return len(item_id), item_id


def _same_title(first: str, second: str) -> bool:
    key = title_key(strip_featured(first))
    return bool(key) and key == title_key(strip_featured(second))


def _shares_artist(names: Iterable[str], artists: Iterable[Artist]) -> bool:
    keys = {key for name in names if (key := title_key(name))}
    return not keys.isdisjoint(title_key(artist.name) for artist in artists)


def _title_query(title: str, artists: Sequence[str]) -> str:
    return " ".join((*artists[:1], strip_featured(title)))


def _title_match(candidate: TrackCandidate | AlbumCandidate, identifier: str) -> Match:
    name = describe(candidate.title, (join_artists(candidate.artists),))
    return Match(
        candidate.id,
        candidate.title,
        (f"Matched by title instead of {identifier}: {name} (Tidal ID {candidate.id})",),
    )


class Matcher:
    """Find the Tidal counterparts of Spotify items by ISRC and UPC.

    With `by_title`, tracks and albums without a match by identifier are searched by title. Raises
    `NotFoundError` when nothing matches.
    """

    def __init__(self, catalog: Catalog, spotify: SpotifyCatalog, *, by_title: bool) -> None:
        self._catalog = catalog
        self._spotify = spotify
        self._by_title = by_title

    async def track(self, track: SpotifyTrack) -> Match:
        """Find a track by ISRC."""
        if ranked := rank_tracks(track, await self._tracks_with(track.isrc)):
            return Match(ranked[0].id, ranked[0].title)

        if self._by_title:
            query = _title_query(track.title, track.artists)
            hits = await self._catalog.search_tracks(query, TITLE_SEARCH_LIMIT)
            same = [
                hit
                for hit in hits
                if _same_title(hit.title, track.title)
                and _shares_artist(track.artists, hit.artists)
                and abs(hit.duration - track.duration) <= MAX_DURATION_DIFFERENCE
            ]
            if ranked := rank_tracks(track, same):
                return _title_match(ranked[0], "ISRC")

        name = describe(track.title, track.artists)
        raise NotFoundError(f"No Tidal match for {name} (ISRC {track.isrc or 'unknown'})")

    async def album(self, album: SpotifyAlbum) -> Match:
        """Find an album by UPC, or by the ISRCs of its first tracks."""
        found = await self._albums_with([album.upc]) or await self._albums_by_tracks(album)
        if ranked := rank_albums(album, found):
            return Match(ranked[0].id, ranked[0].title)

        if self._by_title:
            query = _title_query(album.title, album.artists)
            hits = await self._catalog.search_albums(query, TITLE_SEARCH_LIMIT)
            same = [
                hit
                for hit in hits
                if _same_title(hit.title, album.title)
                and _shares_artist(album.artists, hit.artists)
                and hit.tracktotal == album.tracktotal
            ]
            if ranked := rank_albums(album, same):
                return _title_match(ranked[0], "UPC")

        name = describe(album.title, album.artists)
        raise NotFoundError(f"No Tidal match for album {name} (UPC {album.upc or 'unknown'})")

    async def artist(self, artist: SpotifyArtist) -> str:
        """Return the ID of the Tidal artist credited on most of the artist's releases.

        Two releases are enough; one is enough when the names are equal. A tie is resolved by the
        only tied artist with an equal name, and is an error without one.
        """
        albums = await self._albums_with([release.upc for release in artist.releases])
        credited = {
            (upc_key(album.upc), credit.id): credit for album in albums for credit in album.artists
        }
        counts = Counter(artist_id for _, artist_id in credited)
        names = {credit.id: credit.name for credit in credited.values()}

        failure = f"No Tidal match for artist {artist.name!r}"
        if not counts:
            raise NotFoundError(f"{failure}: none of the checked releases is on Tidal")
        top = max(counts.values())
        leaders = [artist_id for artist_id, count in counts.items() if count == top]
        wanted = title_key(artist.name)
        namesakes = [artist_id for artist_id in leaders if title_key(names[artist_id]) == wanted]
        if len(namesakes) == 1:
            leaders = namesakes
        if len(leaders) > 1:
            tied = ", ".join(sorted(f"{names[item]} ({item})" for item in leaders))
            raise NotFoundError(f"{failure}: the same releases credit several artists: {tied}")
        [leader] = leaders
        if top < _SURE_RELEASES and title_key(names[leader]) != wanted:
            raise NotFoundError(f"{failure}: only one release matched, by {names[leader]!r}")
        return leader

    async def _tracks_with(self, isrc: str | None) -> Sequence[TrackCandidate]:
        key = isrc_key(isrc)
        return () if key is None else await self._catalog.find_tracks(key)

    async def _albums_with(self, upcs: Iterable[str | None]) -> list[AlbumCandidate]:
        keys = list(dict.fromkeys(key for upc in upcs if (key := upc_key(upc)) is not None))
        if not keys:
            return []
        found = await self._catalog.find_albums(keys)
        return [album for album in found if upc_key(album.upc) in keys]

    async def _albums_by_tracks(self, album: SpotifyAlbum) -> list[AlbumCandidate]:
        """Albums of the same length that contain every sampled track."""
        sample = await gather_all(map(self._spotify.get_track, album.track_ids[:ALBUM_SAMPLE]))
        found = await gather_all(self._tracks_with(track.isrc) for track in sample)
        if not found:
            return []
        common = set.intersection(*({track.album_id for track in tracks} for tracks in found))
        return [
            AlbumCandidate(
                track.album_id,
                track.album_title,
                track.artists,
                track.album_tracktotal,
                streamable=track.streamable,
            )
            for track in found[0]
            if track.album_id in common and track.album_tracktotal == album.tracktotal
        ]
