import json
import re
from typing import Final

import httpx

from uyerip.adapters.spotify.http import SpotifyHttp
from uyerip.adapters.spotify.schemas import (
    EmbedDocument,
    EmbedEntity,
    EmbedTrack,
    parse_model,
)
from uyerip.services.errors import SPOTIFY_LOGIN_HINT, NotFoundError, SpotifyApiError
from uyerip.services.models import SPOTIFY_URL, SpotifyEntry, SpotifyPlaylist
from uyerip.utils.log import get_logger

# The embed page lists at most this many entries and does not say that there are more.
EMBED_LIMIT: Final = 100

_NEXT_DATA: Final = re.compile(
    r"""<script\b[^>]*\bid=["']__NEXT_DATA__["'][^>]*>(.*?)</script>""", re.DOTALL
)
_META: Final = re.compile(r"<meta\b[^>]*>")
_COUNT: Final = re.compile(r"""\bcontent=["'](\d+)["']""")
_TRACK_URI: Final = re.compile(r"spotify:track:([0-9A-Za-z]{22})")

log = get_logger()


class SpotifyEmbed:
    """Read public playlists from Spotify's undocumented embed page, without credentials."""

    def __init__(self, http: SpotifyHttp) -> None:
        self._http = http

    async def get_playlist(self, playlist_id: str) -> SpotifyPlaylist:
        """Fetch the title and the first entries of a playlist; the entries have no ISRCs."""
        response = await self._http.request("GET", f"{SPOTIFY_URL}/embed/playlist/{playlist_id}")
        entity = _parse_page(response, playlist_id)
        rows = entity.track_list
        entries = tuple(
            _entry(row, position)
            for position, row in enumerate(rows, start=1)
            if not row.uri.startswith("spotify:episode:")
        )

        total: int | None = len(rows)
        if len(rows) >= EMBED_LIMIT:
            total = await self._song_count(playlist_id)
        return SpotifyPlaylist(
            id=playlist_id,
            title=entity.name,
            owner=entity.subtitle or None,
            entries=entries,
            total=max(total, len(rows)) if total is not None else 0,
            # The count may leave out episodes, so it is compared with the tracks only.
            truncated=len(rows) >= EMBED_LIMIT and (total is None or total > len(entries)),
        )

    async def _song_count(self, playlist_id: str) -> int | None:
        """Read the full length from the normal playlist page; None when it is unavailable."""
        try:
            response = await self._http.request("GET", f"{SPOTIFY_URL}/playlist/{playlist_id}")
        except SpotifyApiError as error:
            log.warning("spotify playlist length unavailable", error=str(error))
            return None
        if response.is_success:
            for tag in _META.findall(response.text):
                if "music:song_count" in tag and (count := _COUNT.search(tag)):
                    return int(count[1])
        log.warning("spotify playlist length unavailable", status=response.status_code)
        return None


def _parse_page(response: httpx.Response, playlist_id: str) -> EmbedEntity:
    missing = NotFoundError(
        f"Spotify playlist {playlist_id} is private or does not exist; "
        f"to read your own playlists, {SPOTIFY_LOGIN_HINT}"
    )
    if response.status_code == httpx.codes.NOT_FOUND:
        raise missing
    if not response.is_success:
        raise SpotifyApiError(f"Spotify embed page returned HTTP {response.status_code}")

    changed = "The Spotify embed page has changed, so its playlists cannot be read"
    data = _NEXT_DATA.search(response.text)
    if data is None:
        raise SpotifyApiError(changed)
    try:
        document = parse_model(EmbedDocument, json.loads(data[1]), "the embed page")
    except (ValueError, SpotifyApiError) as error:
        raise SpotifyApiError(changed) from error

    # An error page is HTTP 200 with the actual status in its data.
    page = document.props.page_props
    if page.status == httpx.codes.NOT_FOUND:
        raise missing
    if page.status is not None and page.status >= httpx.codes.BAD_REQUEST:
        raise SpotifyApiError(f"Spotify embed page reports HTTP {page.status}")
    if page.state is None:
        raise SpotifyApiError(changed)
    return page.state.data.entity


def _entry(row: EmbedTrack, position: int) -> SpotifyEntry:
    uri = _TRACK_URI.fullmatch(row.uri)

    # Artists are separated by a comma and a no-break space; a comma in a name has a normal space.
    artists = tuple(name for name in row.subtitle.split(",\N{NO-BREAK SPACE}") if name)
    return SpotifyEntry(position, row.title, artists, uri[1] if uri else None)
