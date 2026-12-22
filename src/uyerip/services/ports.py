from collections.abc import AsyncIterator, Awaitable, Callable, Mapping, Sequence
from contextlib import AbstractAsyncContextManager
from datetime import datetime
from pathlib import Path
from typing import Protocol

from uyerip.services.jobs import ConversionOptions, DownloadRequest, ProgressEvent
from uyerip.services.models import (
    Album,
    AlbumCandidate,
    Credits,
    DeviceLogin,
    FavoritesKind,
    ItemKind,
    Lyrics,
    MediaIdentity,
    Mix,
    Playlist,
    Quality,
    RunReport,
    SearchHit,
    SpotifyAlbum,
    SpotifyArtist,
    SpotifyLogin,
    SpotifyPlaylist,
    SpotifySession,
    SpotifyTrack,
    StreamInfo,
    TidalSession,
    Track,
    TrackCandidate,
    TrackTags,
)
from uyerip.services.numbering import FileIdentity

type ByteProgress = Callable[[int, int | None], None]


class BlockingRunner(Protocol):
    """Run a blocking call off the event loop.

    A cancelled caller must wait for the call to end, so that it can remove files the call writes.
    """

    def __call__[**P, R](
        self, func: Callable[P, R], /, *args: P.args, **kwargs: P.kwargs
    ) -> Awaitable[R]:
        """Call `func` and return its result."""


class Catalog(Protocol):
    """Read Tidal metadata; raises `NotFoundError` for missing items and `TidalApiError`."""

    async def get_track(self, track_id: str) -> Track:
        """Fetch one track."""

    async def get_album(self, album_id: str) -> Album:
        """Fetch one album."""

    async def get_album_tracks(self, album_id: str) -> Sequence[Track]:
        """Fetch all tracks of an album in order."""

    async def get_album_credits(self, album_id: str) -> Mapping[str, Credits]:
        """Fetch credits of an album's tracks, keyed by track ID."""

    async def get_playlist(self, playlist_id: str) -> Playlist:
        """Fetch one playlist."""

    async def get_playlist_tracks(self, playlist_id: str) -> Sequence[Track]:
        """Fetch all tracks of a playlist in order; non-track items are dropped."""

    async def get_mix(self, mix_id: str) -> Mix:
        """Fetch one mix."""

    async def get_mix_tracks(self, mix_id: str) -> Sequence[Track]:
        """Fetch all tracks of a mix in order."""

    async def get_artist_albums(
        self,
        artist_id: str,
        *,
        include_eps_singles: bool,
    ) -> Sequence[Album]:
        """Fetch an artist's albums, with EPs and singles when requested."""

    async def get_favorites(self, kind: FavoritesKind) -> Sequence[Track | Album | Playlist]:
        """Fetch the user's favorites; items are of the type that `kind` names."""

    async def get_lyrics(self, track_id: str) -> Lyrics | None:
        """Fetch lyrics, or None when the track has none."""

    async def search(self, kind: ItemKind, query: str, limit: int) -> Sequence[SearchHit]:
        """Search for tracks, albums, artists, or playlists."""

    async def find_tracks(self, isrc: str) -> Sequence[TrackCandidate]:
        """Find every track with an ISRC (12 uppercase characters); empty when there is none."""

    async def find_albums(self, upcs: Sequence[str]) -> Sequence[AlbumCandidate]:
        """Find every album with one of the UPCs, in any order; `upc` is set on the results."""

    async def search_tracks(self, query: str, limit: int) -> Sequence[TrackCandidate]:
        """Search for tracks with the fields used for matching by title."""

    async def search_albums(self, query: str, limit: int) -> Sequence[AlbumCandidate]:
        """Search for albums with the fields used for matching by title."""


class SpotifyCatalog(Protocol):
    """Read Spotify metadata; raises `NotFoundError` for missing items and `SpotifyApiError`."""

    async def get_track(self, track_id: str) -> SpotifyTrack:
        """Fetch one track with its ISRC."""

    async def get_album(self, album_id: str) -> SpotifyAlbum:
        """Fetch one album with its UPC and at least its first track IDs."""

    async def get_artist_releases(self, artist_id: str, limit: int) -> SpotifyArtist:
        """Fetch an artist and up to `limit` of the artist's own releases with their UPCs."""

    async def get_playlist(self, playlist_id: str) -> SpotifyPlaylist:
        """Fetch a playlist and its entries without loading each track."""


class StreamProvider(Protocol):
    """Resolve playable streams."""

    async def get_stream(self, track_id: str, quality: Quality) -> StreamInfo:
        """Return the stream at `quality` or raise `NotStreamableError` when it is unavailable."""


class AudioFetcher(Protocol):
    """Download stream bytes to a file."""

    async def fetch(self, stream: StreamInfo, dest_part: Path, on_bytes: ByteProgress) -> None:
        """Write the decrypted stream to `dest_part`, reporting received and total bytes.

        Removes `dest_part` on error or cancellation.
        """


class ArtworkSource(Protocol):
    """Fetch cover art."""

    async def get_cover(self, cover_id: str, size_px: int) -> bytes:
        """Return JPEG bytes of a square cover with the given edge length."""


class Tagger(Protocol):
    """Write tags into audio files; blocking, so callers run it in a thread."""

    def write(self, path: Path, tags: TrackTags) -> None:
        """Replace the file's tags, skipping names in `tags.exclude_tags`."""


class Transcoder(Protocol):
    """Convert audio files."""

    def available(self) -> bool:
        """Whether the converter program can run."""

    async def verify(self, path: Path, expected_duration: float | None = None) -> None:
        """Decode an audio file completely and check its expected duration."""

    async def convert(self, src: Path, dest_part: Path, options: ConversionOptions) -> None:
        """Write a verified conversion of `src` to `dest_part` without touching `src`.

        Raises `ServiceError` when the program fails or the output is empty or unreadable.
        """


class SessionStore[S](Protocol):
    """Persist the session of one service; blocking."""

    def load(self) -> S | None:
        """Return the stored session, or None."""

    def save(self, session: S) -> None:
        """Store the session atomically."""

    def clear(self) -> bool:
        """Remove the session file and return whether it existed."""


class AuthGateway(Protocol):
    """Tidal OAuth device flow and token refresh."""

    async def start_device_login(self) -> DeviceLogin:
        """Start a device-code login."""

    async def poll_device_login(self, login: DeviceLogin) -> TidalSession | None:
        """Return the session once the user approved, or None while pending."""

    async def refresh(self, session: TidalSession) -> TidalSession:
        """Return a session with a new access token; raises `AuthRequiredError` when refused."""


class SessionRenewal(Protocol):
    """Token refresh and identity lookup for a Tidal session obtained elsewhere."""

    async def refresh(self, session: TidalSession) -> TidalSession:
        """Return a session with a new access token; raises `AuthRequiredError` when refused."""

    async def complete_session(self, session: TidalSession) -> TidalSession:
        """Fill the user ID and country code, checking the access token."""


class SpotifyAuthGateway(Protocol):
    """Spotify authorization code flow with PKCE and token refresh."""

    def start_login(self, redirect_uri: str) -> SpotifyLogin:
        """Prepare a login that returns to `redirect_uri`."""

    async def finish_login(self, login: SpotifyLogin, code: str) -> SpotifySession:
        """Exchange the authorization code for a session."""

    async def refresh(self, session: SpotifySession) -> SpotifySession:
        """Return a session with a new access token.

        Raises `SpotifyAuthRequiredError` when the user must log in again.
        """


class LoginListener(Protocol):
    """Receive the redirect that ends a browser login."""

    @property
    def redirect_uri(self) -> str:
        """URI that the browser is sent back to."""

    def listen(self, state: str) -> AbstractAsyncContextManager[Callable[[], Awaitable[str]]]:
        """Listen until the context exits; the yielded function waits for the authorization code.

        Redirects without `state` are ignored. Raises `SpotifyAuthRequiredError` when the user
        declines or does not answer in time, and `ServiceError` when listening is not possible.
        """


class Clock(Protocol):
    """Source of the current time."""

    def now(self) -> datetime:
        """Return the current timezone-aware time."""


class ProgressSink(Protocol):
    """Receive progress events of a run; must not block."""

    def emit(self, event: ProgressEvent) -> None:
        """Handle one event."""


class CancelToken(Protocol):
    """Cooperative cancellation of a run."""

    def is_cancelled(self) -> bool:
        """Whether cancellation was requested."""

    async def wait(self) -> None:
        """Return once cancellation is requested."""


class JobHandle(Protocol):
    """One received download request and its acknowledgement."""

    @property
    def request(self) -> DownloadRequest:
        """The received request."""

    async def ack(self) -> None:
        """Confirm the request is done and must not be delivered again."""

    async def nack(self, *, requeue: bool) -> None:
        """Reject the request, returning it to the source when `requeue` is set."""


class JobSource(Protocol):
    """Stream of download requests, such as a message queue."""

    def __aiter__(self) -> AsyncIterator[JobHandle]:
        """Yield requests until the source closes."""


class ReportSink(Protocol):
    """Publish run reports, such as to a reply queue."""

    async def publish(self, report: RunReport) -> None:
        """Publish one report."""


class LibraryStore(Protocol):
    """Provide filesystem access and recoverable publication for use cases."""

    def lock_folder(self, directory: Path, root: Path) -> AbstractAsyncContextManager[None]:
        """Hold the exclusive output folder lock."""
        ...

    async def resolve_path(self, path: Path | None) -> Path:
        """Resolve a path or the working directory when no path is supplied."""
        ...

    async def absolute_path(self, path: Path) -> Path:
        """Make a path absolute while preserving symbolic links."""
        ...

    async def remove(self, path: Path) -> None:
        """Delete a staged file if it exists."""
        ...

    async def walk_files(self, root: Path) -> tuple[Path, ...]:
        """List visible regular files without following symbolic links."""
        ...

    async def read_identity(self, path: Path) -> MediaIdentity | None:
        """Read ownership metadata from a file."""
        ...

    async def read_identities(self, paths: Sequence[Path]) -> tuple[MediaIdentity | None, ...]:
        """Read ownership metadata in the same order as the supplied paths."""
        ...

    async def ensure_publish_supported(self, directory: Path, *, replacement: bool = False) -> None:
        """Check support for publishing to the locked directory."""
        ...

    async def entries(self, directory: Path) -> tuple[Path, ...]:
        """List visible directory entries."""
        ...

    async def file_identity(self, path: Path) -> FileIdentity | None:
        """Read a directory entry fingerprint."""
        ...

    async def recovery_pending(self, directory: Path) -> bool:
        """Check for interrupted work."""
        ...

    async def numbering_pending(self, directory: Path) -> bool:
        """Check for published files pending renumbering."""
        ...

    async def recover(self, directory: Path) -> None:
        """Recover interrupted work and remove abandoned temporary files."""
        ...

    async def clear_numbering(self, directory: Path) -> None:
        """Clear completed numbering records."""
        ...

    async def mark_numbering(self, path: Path, part: Path) -> None:
        """Record an impending numbered publication."""
        ...

    async def publish(self, part: Path, target: Path, expected: FileIdentity | None = None) -> None:
        """Publish a staged file under the folder lock."""
        ...

    async def apply_renames(self, directory: Path, moves: dict[Path, Path]) -> None:
        """Apply a recoverable rename transaction."""
        ...
