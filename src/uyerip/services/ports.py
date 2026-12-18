from collections.abc import AsyncIterator, Awaitable, Callable, Collection, Mapping, Sequence
from datetime import datetime
from pathlib import Path
from typing import Protocol

from uyerip.services.jobs import ConversionOptions, DownloadRequest, ProgressEvent
from uyerip.services.models import (
    Album,
    Artist,
    Credits,
    DeviceLogin,
    DownloadRecord,
    FailureRecord,
    FavoritesKind,
    ItemKind,
    ItemRef,
    Lyrics,
    Mix,
    Playlist,
    Quality,
    RunReport,
    SearchHit,
    StreamInfo,
    TidalSession,
    Track,
    TrackTags,
)

type ByteProgress = Callable[[int, int | None], None]


class BlockingRunner(Protocol):
    """Run a blocking call off the event loop, such as `asyncio.to_thread`."""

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

    async def get_artist(self, artist_id: str) -> Artist:
        """Fetch one artist."""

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


class Ledger(Protocol):
    """Download history and failures; blocking, so callers run it in a thread."""

    def is_downloaded(self, track_id: str) -> tuple[Path, ...] | None:
        """Return the recorded paths when the track was downloaded and its file still exists."""

    def record_download(self, record: DownloadRecord) -> None:
        """Store a download and clear failures of the same track reference."""

    def record_failure(self, ref: ItemRef, reason: str, at: datetime) -> None:
        """Store a failure, counting attempts per reference."""

    def list_history(self, limit: int | None = None) -> Sequence[DownloadRecord]:
        """Return downloads, newest first."""

    def forget(self, track_ids: Collection[str]) -> int:
        """Remove downloads from the history and return how many were removed."""

    def list_failures(self) -> Sequence[FailureRecord]:
        """Return failures, newest first."""

    def clear_failures(self, refs: Collection[ItemRef] | None = None) -> int:
        """Remove the given failures, or all when `refs` is None, and return the count."""


class Transcoder(Protocol):
    """Convert audio files."""

    def available(self) -> bool:
        """Whether the converter program can run."""

    async def convert(self, src: Path, dest_part: Path, options: ConversionOptions) -> None:
        """Write a verified conversion of `src` to `dest_part` without touching `src`.

        Raises `ServiceError` when the program fails or the output is empty or unreadable.
        """


class SessionStore(Protocol):
    """Persist the Tidal session; blocking."""

    def load(self) -> TidalSession | None:
        """Return the stored session, or None."""

    def save(self, session: TidalSession) -> None:
        """Store the session atomically."""

    def clear(self) -> None:
        """Remove the stored session."""


class AuthGateway(Protocol):
    """Tidal OAuth device flow and token refresh."""

    async def start_device_login(self) -> DeviceLogin:
        """Start a device-code login."""

    async def poll_device_login(self, login: DeviceLogin) -> TidalSession | None:
        """Return the session once the user approved, or None while pending."""

    async def refresh(self, session: TidalSession) -> TidalSession:
        """Return a session with a new access token; raises `AuthRequiredError` when refused."""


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
