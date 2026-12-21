import re
from collections.abc import Sequence
from datetime import date, timedelta
from typing import Final

from pydantic import BaseModel, ConfigDict, Field

from uyerip.services.models import (
    Album,
    AlbumCandidate,
    AlbumRef,
    AlbumType,
    Artist,
    Credits,
    ItemKind,
    ItemRef,
    Lyrics,
    Playlist,
    Quality,
    SearchHit,
    Track,
    TrackCandidate,
    full_title,
    join_artists,
)

BTS_MIME_TYPE: Final = "application/vnd.tidal.bts"

_QUALITIES: Final = {
    "LOW": Quality.LOW,
    "HIGH": Quality.HIGH,
    "LOSSLESS": Quality.LOSSLESS,
    # Hi-Res is not downloaded; a Hi-Res item is at least lossless.
    "HI_RES": Quality.LOSSLESS,
    "HI_RES_LOSSLESS": Quality.LOSSLESS,
}
_WORD: Final = re.compile(r"[A-Z][a-z]+")


class TidalModel(BaseModel):
    """Base of Tidal response models: unknown fields are ignored."""

    model_config = ConfigDict(extra="ignore", frozen=True)


class ApiErrorEntry(TidalModel):
    """Entry of a JSON:API `errors` list."""

    detail: str | None = None


class ApiError(TidalModel):
    """Error body of the Tidal API: flat in v1, an `errors` list in v2."""

    status: int | None = None
    sub_status: int | None = Field(default=None, alias="subStatus")
    user_message: str | None = Field(default=None, alias="userMessage")
    errors: list[ApiErrorEntry] = Field(default_factory=list[ApiErrorEntry])

    @property
    def error_details(self) -> str:
        """Details of the v2 errors, joined; empty when there are none."""
        return "; ".join(entry.detail for entry in self.errors if entry.detail)


class ArtistModel(TidalModel):
    """Artist object."""

    id: int
    name: str


class AlbumRefModel(TidalModel):
    """Album object embedded in a track."""

    id: int
    title: str
    cover: str | None = None


class TrackModel(TidalModel):
    """Track object."""

    id: int
    title: str
    version: str | None = None
    duration: int = 0
    track_number: int = Field(default=1, alias="trackNumber")
    volume_number: int = Field(default=1, alias="volumeNumber")
    isrc: str | None = None
    explicit: bool = False
    audio_quality: str | None = Field(default=None, alias="audioQuality")
    artists: list[ArtistModel] = Field(default_factory=list[ArtistModel])
    artist: ArtistModel | None = None
    album: AlbumRefModel
    allow_streaming: bool = Field(default=True, alias="allowStreaming")
    stream_ready: bool | None = Field(default=None, alias="streamReady")


class AlbumModel(TidalModel):
    """Album object."""

    id: int
    title: str
    version: str | None = None
    artists: list[ArtistModel] = Field(default_factory=list[ArtistModel])
    artist: ArtistModel | None = None
    release_date: date | None = Field(default=None, alias="releaseDate")
    number_of_tracks: int = Field(default=1, alias="numberOfTracks")
    number_of_volumes: int = Field(default=1, alias="numberOfVolumes")
    copyright: str | None = None
    upc: str | None = None
    cover: str | None = None
    explicit: bool = False
    audio_quality: str | None = Field(default=None, alias="audioQuality")
    type: str | None = None
    allow_streaming: bool = Field(default=True, alias="allowStreaming")
    stream_ready: bool | None = Field(default=None, alias="streamReady")


class CreatorModel(TidalModel):
    """Playlist creator; Tidal-made playlists have no name."""

    id: int | None = None
    name: str | None = None


class PlaylistModel(TidalModel):
    """Playlist object."""

    uuid: str
    title: str
    description: str | None = None
    number_of_tracks: int = Field(default=0, alias="numberOfTracks")
    creator: CreatorModel | None = None
    square_image: str | None = Field(default=None, alias="squareImage")
    image: str | None = None


class Page(TidalModel):
    """One page of a paginated list; items are validated by the caller."""

    limit: int = 0
    offset: int = 0
    total: int = Field(default=0, alias="totalNumberOfItems")
    items: list[object] = Field(default_factory=list[object])


class ItemEntry(TidalModel):
    """Entry of `/items`, favorites, and credits lists: a typed wrapper around one item."""

    type: str | None = None
    item: object = None


class ContributorModel(TidalModel):
    """Credited person."""

    name: str


class CreditModel(TidalModel):
    """Contributors of one role."""

    type: str
    contributors: list[ContributorModel] = Field(default_factory=list[ContributorModel])


class CreditsEntry(TidalModel):
    """Entry of `albums/{id}/items/credits`."""

    type: str | None = None
    item: object = None
    credits: list[CreditModel] = Field(default_factory=list[CreditModel])


class LyricsModel(TidalModel):
    """Response of `tracks/{id}/lyrics`; `subtitles` holds LRC text."""

    lyrics: str | None = None
    subtitles: str | None = None


class PlaybackInfo(TidalModel):
    """Response of `tracks/{id}/playbackinfopostpaywall`."""

    track_id: int | None = Field(default=None, alias="trackId")
    audio_quality: str | None = Field(default=None, alias="audioQuality")
    manifest_mime_type: str = Field(alias="manifestMimeType")
    manifest: str
    bit_depth: int | None = Field(default=None, alias="bitDepth")
    sample_rate: int | None = Field(default=None, alias="sampleRate")
    track_replay_gain: float | None = Field(default=None, alias="trackReplayGain")
    track_peak_amplitude: float | None = Field(default=None, alias="trackPeakAmplitude")
    album_replay_gain: float | None = Field(default=None, alias="albumReplayGain")
    album_peak_amplitude: float | None = Field(default=None, alias="albumPeakAmplitude")


class Restriction(TidalModel):
    """Reason a stream is withheld."""

    code: str


class BtsManifest(TidalModel):
    """Decoded `application/vnd.tidal.bts` manifest."""

    mime_type: str | None = Field(default=None, alias="mimeType")
    codecs: str = ""
    encryption_type: str | None = Field(default=None, alias="encryptionType")
    key_id: str | None = Field(default=None, alias="keyId")
    urls: list[str] = Field(default_factory=list[str])
    restrictions: list[Restriction] = Field(default_factory=list[Restriction])


class SessionModel(TidalModel):
    """Response of `sessions`."""

    user_id: int = Field(alias="userId")
    country_code: str = Field(alias="countryCode")


class DeviceAuthorization(TidalModel):
    """Response of `device_authorization`."""

    device_code: str = Field(alias="deviceCode")
    user_code: str = Field(alias="userCode")
    verification_uri: str = Field(alias="verificationUri")
    verification_uri_complete: str | None = Field(default=None, alias="verificationUriComplete")
    expires_in: int = Field(alias="expiresIn")
    interval: float = 2.0


class TokenUser(TidalModel):
    """User embedded in a token response."""

    user_id: int = Field(alias="userId")
    country_code: str = Field(alias="countryCode")


class TokenResponse(TidalModel):
    """Successful response of `token`."""

    access_token: str
    refresh_token: str | None = None
    expires_in: int
    user: TokenUser | None = None


class TokenError(TidalModel):
    """Error response of `token`."""

    status: int | None = None
    error: str | None = None
    sub_status: int | None = None
    error_description: str | None = None


class ResourceId(TidalModel):
    """JSON:API resource identifier of API v2."""

    type: str
    id: str


class Relationship(TidalModel):
    """JSON:API relationship."""

    data: list[ResourceId] = Field(default_factory=list[ResourceId])


class Resource(ResourceId):
    """JSON:API resource; attributes are validated by type."""

    attributes: dict[str, object] = Field(default_factory=dict[str, object])
    relationships: dict[str, Relationship] = Field(default_factory=dict[str, Relationship])

    def related(self, name: str) -> list[ResourceId]:
        """Identifiers of one relationship; empty when it is absent."""
        relationship = self.relationships.get(name)
        return [] if relationship is None else relationship.data


class Links(TidalModel):
    """JSON:API pagination links."""

    next: str | None = None


class Document(TidalModel):
    """JSON:API response of API v2."""

    data: list[Resource] = Field(default_factory=list[Resource])
    included: list[Resource] = Field(default_factory=list[Resource])
    links: Links = Field(default_factory=Links)


class TrackAttributes(TidalModel):
    """Attributes of a v2 track."""

    title: str
    version: str | None = None
    duration: timedelta = timedelta()
    explicit: bool = False
    availability: list[str] = Field(default_factory=list[str])


class AlbumAttributes(TidalModel):
    """Attributes of a v2 album."""

    title: str
    version: str | None = None
    barcode_id: str | None = Field(default=None, alias="barcodeId")
    number_of_track_items: int = Field(default=0, alias="numberOfTrackItems")
    availability: list[str] = Field(default_factory=list[str])


class ArtistAttributes(TidalModel):
    """Attributes of a v2 artist."""

    name: str


def to_quality(value: str | None) -> Quality | None:
    """Map Tidal's `audioQuality`; Hi-Res maps to LOSSLESS and unknown values to None."""
    return None if value is None else _QUALITIES.get(value)


def to_album_type(value: str | None) -> AlbumType:
    """Map Tidal's album `type`; unknown values are albums."""
    try:
        return AlbumType(value or AlbumType.ALBUM)
    except ValueError:
        return AlbumType.ALBUM


def _artists(artists: Sequence[ArtistModel], fallback: ArtistModel | None) -> tuple[Artist, ...]:
    chosen = list(artists) or ([fallback] if fallback is not None else [])
    return tuple(Artist(str(artist.id), artist.name) for artist in chosen)


def to_artist(model: ArtistModel) -> Artist:
    """Map an artist."""
    return Artist(str(model.id), model.name)


def to_track(model: TrackModel) -> Track:
    """Map a track."""
    artists = _artists(model.artists, model.artist)
    return Track(
        id=str(model.id),
        title=full_title(model.title, model.version),
        artists=artists,
        artist=join_artists(artists),
        album=AlbumRef(str(model.album.id), model.album.title, model.album.cover),
        tracknumber=model.track_number,
        discnumber=model.volume_number,
        version=model.version or None,
        isrc=model.isrc or None,
        explicit=model.explicit,
        duration=model.duration,
        quality=to_quality(model.audio_quality),
        streamable=model.allow_streaming and model.stream_ready is not False,
    )


def to_album(model: AlbumModel) -> Album:
    """Map an album; null copyright, cover, and release date stay None."""
    artists = _artists(model.artists, model.artist)
    return Album(
        id=str(model.id),
        title=full_title(model.title, model.version),
        artists=artists,
        albumartist=join_artists(artists),
        release_date=model.release_date,
        tracktotal=model.number_of_tracks,
        disctotal=model.number_of_volumes,
        copyright=model.copyright or None,
        upc=model.upc or None,
        cover_id=model.cover or None,
        explicit=model.explicit,
        quality=to_quality(model.audio_quality),
        type=to_album_type(model.type),
        version=model.version or None,
    )


def to_playlist(model: PlaylistModel) -> Playlist:
    """Map a playlist."""
    return Playlist(
        id=model.uuid.lower(),
        title=model.title,
        owner=None if model.creator is None else model.creator.name or None,
        tracks_count=model.number_of_tracks,
        description=model.description or None,
        cover_id=model.square_image or model.image or None,
    )


def to_lyrics(model: LyricsModel) -> Lyrics | None:
    """Map lyrics; None when both texts are empty."""
    plain = (model.lyrics or "").strip() or None
    synced = (model.subtitles or "").strip() or None
    if plain is None and synced is None:
        return None
    return Lyrics(plain=plain, synced=synced)


def to_credits(entries: Sequence[CreditModel]) -> Credits:
    """Group contributors by role: composers, lyricists, producers, and the rest by role."""
    roles: dict[str, list[str]] = {}
    for credit in entries:
        names = roles.setdefault(credit.type, [])
        names.extend(person.name for person in credit.contributors if person.name not in names)
    return Credits(
        composers=tuple(roles.pop("Composer", [])),
        lyricists=tuple(roles.pop("Lyricist", [])),
        producers=tuple(roles.pop("Producer", [])),
        other={role: tuple(names) for role, names in roles.items() if names},
    )


def track_candidate(model: TrackModel) -> TrackCandidate:
    """Map a v1 track; v1 does not give the album's track count, so it is 0."""
    track = to_track(model)
    return TrackCandidate(
        id=track.id,
        title=track.title,
        artists=track.artists,
        album_id=track.album.id,
        album_title=track.album.title,
        album_tracktotal=0,
        duration=track.duration,
        explicit=track.explicit,
        streamable=track.streamable,
    )


def album_candidate(model: AlbumModel) -> AlbumCandidate:
    """Map a v1 album."""
    album = to_album(model)
    return AlbumCandidate(
        id=album.id,
        title=album.title,
        artists=album.artists,
        tracktotal=album.tracktotal,
        upc=album.upc,
        streamable=model.allow_streaming and model.stream_ready is not False,
    )


def restriction_reason(code: str) -> str:
    """Turn a CamelCase restriction code into a sentence, such as `Not available`."""
    words = _WORD.findall(code)
    if not words:
        return code
    return " ".join([words[0], *(word.lower() for word in words[1:])])


def track_hit(model: TrackModel) -> SearchHit:
    """Map a track search result."""
    track = to_track(model)
    return SearchHit(
        ref=track.ref,
        title=track.title,
        subtitle=f"{track.artist} — {track.album.title}",
        quality=track.quality,
        explicit=track.explicit,
    )


def album_hit(model: AlbumModel) -> SearchHit:
    """Map an album search result."""
    album = to_album(model)
    return SearchHit(
        ref=album.ref,
        title=album.title,
        subtitle=album.albumartist,
        year=album.year,
        quality=album.quality,
        explicit=album.explicit,
    )


def artist_hit(model: ArtistModel) -> SearchHit:
    """Map an artist search result."""
    return SearchHit(ref=ItemRef(ItemKind.ARTIST, str(model.id)), title=model.name)


def playlist_hit(model: PlaylistModel) -> SearchHit:
    """Map a playlist search result."""
    playlist = to_playlist(model)
    return SearchHit(
        ref=ItemRef(ItemKind.PLAYLIST, playlist.id),
        title=playlist.title,
        subtitle=playlist.owner or "",
    )
