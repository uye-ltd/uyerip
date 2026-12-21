from typing import Final

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from uyerip.services.errors import SpotifyApiError
from uyerip.services.models import SpotifyAlbum, SpotifyEntry, SpotifyTrack

UNAVAILABLE_TITLE: Final = "Unavailable track"


class SpotifyModel(BaseModel):
    """Base of Spotify response models: unknown fields are ignored."""

    # Responses can hold tokens, so validation errors must not quote them.
    model_config = ConfigDict(extra="ignore", frozen=True, hide_input_in_errors=True)


def parse_model[M: SpotifyModel](model: type[M], data: object, what: str) -> M:
    """Validate decoded JSON; raises `SpotifyApiError` when it has another structure."""
    try:
        return model.model_validate(data)
    except ValidationError as error:
        raise SpotifyApiError(f"Unexpected Spotify response for {what}") from error


class ErrorDetail(SpotifyModel):
    """Error object of the Web API."""

    message: str | None = None


class ApiError(SpotifyModel):
    """Error body of the Web API."""

    error: ErrorDetail = ErrorDetail()


class TokenError(SpotifyModel):
    """Error body of the accounts service."""

    error: str = ""


class TokenResponse(SpotifyModel):
    """Token from the accounts service; an app token has no refresh token."""

    access_token: str = Field(min_length=1, repr=False)
    refresh_token: str | None = Field(default=None, repr=False)
    expires_in: int


class ArtistModel(SpotifyModel):
    """Artist object."""

    name: str | None = None


class ExternalIds(SpotifyModel):
    """Identifiers of a track or album."""

    isrc: str | None = None
    upc: str | None = None


class AlbumRefModel(SpotifyModel):
    """Album object embedded in a track or listed for an artist."""

    id: str | None = None
    name: str | None = None
    total_tracks: int | None = None


class TrackModel(SpotifyModel):
    """Track object; a local file has no ID, and `episode` marks an episode shown as a track."""

    id: str | None = None
    name: str | None = None
    type: str = "track"
    artists: list[ArtistModel] = Field(default_factory=list[ArtistModel])
    duration_ms: int = 0
    explicit: bool | None = None
    external_ids: ExternalIds | None = None
    album: AlbumRefModel | None = None
    is_local: bool = False
    episode: bool = False

    def to_track(self, track_id: str) -> SpotifyTrack:
        """Map to the domain model."""
        return SpotifyTrack(
            id=track_id,
            title=self.name or "",
            artists=_names(self.artists),
            isrc=self.external_ids.isrc if self.external_ids else None,
            duration=self.duration_ms / 1000,
            explicit=bool(self.explicit),
            album_title=(self.album.name if self.album else None) or "",
            album_tracktotal=(self.album.total_tracks if self.album else None) or 0,
        )


class AlbumTracks(SpotifyModel):
    """First page of an album's tracks."""

    items: list[TrackModel]


class AlbumModel(SpotifyModel):
    """Full album object."""

    id: str
    name: str
    artists: list[ArtistModel]
    total_tracks: int
    external_ids: ExternalIds | None = None
    tracks: AlbumTracks

    def to_album(self) -> SpotifyAlbum:
        """Map to the domain model."""
        return SpotifyAlbum(
            id=self.id,
            title=self.name,
            artists=_names(self.artists),
            upc=self.external_ids.upc if self.external_ids else None,
            tracktotal=self.total_tracks,
            track_ids=tuple(track.id for track in self.tracks.items if track.id),
        )


class ArtistAlbums(SpotifyModel):
    """Page of an artist's releases."""

    items: list[AlbumRefModel]
    next: str | None = None


class PlaylistItemModel(SpotifyModel):
    """Playlist entry; the content is in `item`, or in `track` in older responses."""

    is_local: bool = False
    item: TrackModel | None = None
    track: TrackModel | None = None

    def to_entry(self, position: int) -> SpotifyEntry | None:
        """Map to the domain model, or None for an episode."""
        content = self.item or self.track
        if content is None:
            return SpotifyEntry(position, UNAVAILABLE_TITLE)
        if content.type == "episode" or content.episode:
            return None

        local = self.is_local or content.is_local
        track = content.to_track(content.id) if content.id and not local else None
        return SpotifyEntry(
            position,
            content.name or UNAVAILABLE_TITLE,
            _names(content.artists),
            track.id if track else None,
            track,
        )


class PlaylistPage(SpotifyModel):
    """Page of playlist entries; `items` is None when Spotify withholds them."""

    items: list[PlaylistItemModel | None] | None = None
    next: str | None = None
    offset: int = 0
    total: int = 0


class OwnerModel(SpotifyModel):
    """Owner of a playlist."""

    id: str | None = None
    display_name: str | None = None


class PlaylistModel(SpotifyModel):
    """Playlist object; the contents are in `items`, or in `tracks` in older responses."""

    id: str
    name: str
    owner: OwnerModel | None = None
    items: PlaylistPage | None = None
    tracks: PlaylistPage | None = None

    @property
    def owner_name(self) -> str | None:
        """Display name of the owner, or the ID without one."""
        return (self.owner.display_name or self.owner.id) if self.owner else None


class EmbedTrack(SpotifyModel):
    """Track row of the embed page; `subtitle` joins the artists."""

    uri: str
    title: str
    subtitle: str = ""


class EmbedEntity(SpotifyModel):
    """Playlist on the embed page; `subtitle` is the owner."""

    name: str
    subtitle: str | None = None
    track_list: list[EmbedTrack] = Field(alias="trackList")


class EmbedData(SpotifyModel):
    """Container of the embedded entity."""

    entity: EmbedEntity


class EmbedState(SpotifyModel):
    """State of the embed page."""

    data: EmbedData


class EmbedPageProps(SpotifyModel):
    """Page properties; an error page has a `status` and no `state`."""

    status: int | None = None
    state: EmbedState | None = None


class EmbedProps(SpotifyModel):
    """Container of the page properties."""

    page_props: EmbedPageProps = Field(alias="pageProps")


class EmbedDocument(SpotifyModel):
    """Root of `__NEXT_DATA__`."""

    props: EmbedProps


def _names(artists: list[ArtistModel]) -> tuple[str, ...]:
    return tuple(artist.name for artist in artists if artist.name)
