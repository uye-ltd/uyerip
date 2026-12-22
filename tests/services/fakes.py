import asyncio
from collections import Counter
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import UTC, date, datetime
from pathlib import Path

from uyerip.adapters.files import run_file_mutation
from uyerip.adapters.library_store import FileLibraryStore
from uyerip.services.download import DownloadPorts
from uyerip.services.errors import (
    AssetNotReadyError,
    MediaError,
    NotFoundError,
    NotStreamableError,
)
from uyerip.services.jobs import ConversionOptions, ProgressEvent
from uyerip.services.models import (
    Album,
    AlbumCandidate,
    AlbumRef,
    Artist,
    Credits,
    FavoritesKind,
    ItemKind,
    Lyrics,
    MediaIdentity,
    Mix,
    Playlist,
    Quality,
    SearchHit,
    SpotifyAlbum,
    SpotifyArtist,
    SpotifyPlaylist,
    SpotifyTrack,
    StreamInfo,
    Track,
    TrackCandidate,
    TrackTags,
)
from uyerip.services.numbering import IdentityReader
from uyerip.services.ports import ByteProgress

NOW = datetime(2026, 12, 18, 12, 0, tzinfo=UTC)
ARTIST = Artist("7", "Artist")
GUEST = Artist("8", "Guest")
PLAYLIST_ID = "0b7c1c0e-5f7a-4b7e-9d4e-2a6f5b2c1d3e"


def make_album(album_id: str = "10", title: str = "Album") -> Album:
    return Album(
        id=album_id,
        title=title,
        artists=(ARTIST,),
        albumartist=ARTIST.name,
        release_date=date(2020, 1, 1),
        tracktotal=2,
        cover_id=f"cover-{album_id}",
        quality=Quality.LOSSLESS,
    )


def make_track(track_id: str, album: Album, number: int = 1) -> Track:
    return Track(
        id=track_id,
        title=f"Song {track_id}",
        artists=(ARTIST,),
        artist=ARTIST.name,
        album=AlbumRef(album.id, album.title, album.cover_id),
        tracknumber=number,
        isrc=f"ISRC{track_id}",
        duration=180,
    )


def write_file(path: Path, data: bytes) -> None:
    path.write_bytes(data)


class FakeCatalog:
    """In-memory catalog; `errors` maps call keys such as `get_album:10` to exceptions."""

    def __init__(self) -> None:
        self.albums: dict[str, Album] = {}
        self.album_tracks: dict[str, list[Track]] = {}
        self.tracks: dict[str, Track] = {}
        self.credits: dict[str, dict[str, Credits]] = {}
        self.playlists: dict[str, tuple[Playlist, list[Track]]] = {}
        self.mixes: dict[str, tuple[Mix, list[Track]]] = {}
        self.artist_albums: dict[str, list[Album]] = {}
        self.favorites: dict[FavoritesKind, list[Track | Album | Playlist]] = {}
        self.lyrics: dict[str, Lyrics] = {}
        self.hits: list[SearchHit] = []
        self.by_isrc: dict[str, list[TrackCandidate]] = {}
        self.by_upc: list[AlbumCandidate] = []
        self.track_hits: list[TrackCandidate] = []
        self.album_hits: list[AlbumCandidate] = []
        self.errors: dict[str, BaseException] = {}
        self.calls: Counter[str] = Counter()
        self.gate: asyncio.Event | None = None

    def add_album(self, album: Album, tracks: list[Track]) -> None:
        self.albums[album.id] = album
        self.album_tracks[album.id] = tracks
        for track in tracks:
            self.tracks[track.id] = track

    async def _call(self, key: str) -> None:
        self.calls[key] += 1
        await asyncio.sleep(0)
        if self.gate is not None and key.startswith("get_album"):
            await self.gate.wait()
        if key in self.errors:
            raise self.errors[key]

    async def get_track(self, track_id: str) -> Track:
        await self._call(f"get_track:{track_id}")
        return self.tracks[track_id]

    async def get_album(self, album_id: str) -> Album:
        await self._call(f"get_album:{album_id}")
        if album_id not in self.albums:
            raise NotFoundError(f"Album {album_id} not found")
        return self.albums[album_id]

    async def get_album_tracks(self, album_id: str) -> Sequence[Track]:
        await self._call(f"get_album_tracks:{album_id}")
        if album_id not in self.album_tracks:
            raise NotFoundError(f"Album {album_id} not found")
        return self.album_tracks[album_id]

    async def get_album_credits(self, album_id: str) -> Mapping[str, Credits]:
        await self._call(f"get_album_credits:{album_id}")
        return self.credits.get(album_id, {})

    async def get_playlist(self, playlist_id: str) -> Playlist:
        await self._call(f"get_playlist:{playlist_id}")
        return self.playlists[playlist_id][0]

    async def get_playlist_tracks(self, playlist_id: str) -> Sequence[Track]:
        await self._call(f"get_playlist_tracks:{playlist_id}")
        return self.playlists[playlist_id][1]

    async def get_mix(self, mix_id: str) -> Mix:
        await self._call(f"get_mix:{mix_id}")
        return self.mixes[mix_id][0]

    async def get_mix_tracks(self, mix_id: str) -> Sequence[Track]:
        await self._call(f"get_mix_tracks:{mix_id}")
        return self.mixes[mix_id][1]

    async def get_artist_albums(
        self,
        artist_id: str,
        *,
        include_eps_singles: bool,
    ) -> Sequence[Album]:
        await self._call(f"get_artist_albums:{artist_id}:{include_eps_singles}")
        return self.artist_albums[artist_id]

    async def get_favorites(self, kind: FavoritesKind) -> Sequence[Track | Album | Playlist]:
        await self._call(f"get_favorites:{kind}")
        return self.favorites.get(kind, [])

    async def get_lyrics(self, track_id: str) -> Lyrics | None:
        await self._call(f"get_lyrics:{track_id}")
        return self.lyrics.get(track_id)

    async def search(self, kind: ItemKind, query: str, limit: int) -> Sequence[SearchHit]:
        await self._call(f"search:{kind}:{query}:{limit}")
        return self.hits[:limit]

    async def find_tracks(self, isrc: str) -> Sequence[TrackCandidate]:
        await self._call(f"find_tracks:{isrc}")
        return self.by_isrc.get(isrc, [])

    async def find_albums(self, upcs: Sequence[str]) -> Sequence[AlbumCandidate]:
        await self._call(f"find_albums:{','.join(upcs)}")
        return self.by_upc

    async def search_tracks(self, query: str, limit: int) -> Sequence[TrackCandidate]:
        await self._call(f"search_tracks:{query}")
        return self.track_hits[:limit]

    async def search_albums(self, query: str, limit: int) -> Sequence[AlbumCandidate]:
        await self._call(f"search_albums:{query}")
        return self.album_hits[:limit]


def spotify_id(number: int) -> str:
    return f"{number:022d}"


class FakeSpotify:
    """In-memory Spotify catalog; `errors` maps call keys such as `get_track:<id>`."""

    def __init__(self) -> None:
        self.tracks: dict[str, SpotifyTrack] = {}
        self.albums: dict[str, SpotifyAlbum] = {}
        self.artists: dict[str, SpotifyArtist] = {}
        self.playlists: dict[str, SpotifyPlaylist] = {}
        self.errors: dict[str, BaseException] = {}
        self.calls: Counter[str] = Counter()
        self.in_flight = 0
        self.max_in_flight = 0

    async def _call[T](self, method: str, items: dict[str, T], item_id: str) -> T:
        key = f"{method}:{item_id}"
        self.calls[key] += 1
        self.in_flight += 1
        self.max_in_flight = max(self.max_in_flight, self.in_flight)
        await asyncio.sleep(0)
        self.in_flight -= 1
        if key in self.errors:
            raise self.errors[key]
        if item_id not in items:
            raise NotFoundError(f"Spotify item {item_id} not found")
        return items[item_id]

    async def get_track(self, track_id: str) -> SpotifyTrack:
        return await self._call("get_track", self.tracks, track_id)

    async def get_album(self, album_id: str) -> SpotifyAlbum:
        return await self._call("get_album", self.albums, album_id)

    async def get_artist_releases(self, artist_id: str, limit: int) -> SpotifyArtist:
        artist = await self._call("get_artist_releases", self.artists, artist_id)
        return replace(artist, releases=artist.releases[:limit])

    async def get_playlist(self, playlist_id: str) -> SpotifyPlaylist:
        return await self._call("get_playlist", self.playlists, playlist_id)


class FakeStreams:
    """Streams at every quality unless `allowed` restricts a track."""

    def __init__(self) -> None:
        self.allowed: dict[str, set[Quality]] = {}
        self.errors: dict[str, BaseException] = {}
        self.not_ready: set[Quality] = set()
        self.hold: asyncio.Event | None = None
        self.calls: list[tuple[str, Quality]] = []

    async def get_stream(self, track_id: str, quality: Quality) -> StreamInfo:
        self.calls.append((track_id, quality))
        await asyncio.sleep(0)
        if track_id in self.errors:
            if self.hold is not None:
                await self.hold.wait()
            raise self.errors[track_id]
        if quality in self.not_ready:
            raise AssetNotReadyError("Asset is not ready for playback")
        if quality not in self.allowed.get(track_id, set(Quality)):
            raise NotStreamableError(f"{quality} unavailable for {track_id}")
        lossless = quality is Quality.LOSSLESS
        return StreamInfo(
            urls=(f"https://cdn.test/{track_id}",),
            codec="flac" if lossless else "aac",
            extension="flac" if lossless else "m4a",
            quality=quality,
            bit_depth=16 if lossless else None,
            sample_rate=44100,
        )


class FakeFetcher:
    """Writes the `.part` file, then waits on `gate` when set; never removes the file itself.

    `overlapping` is set when `overlap` fetches run at once.
    """

    def __init__(self) -> None:
        self.gate: asyncio.Event | None = None
        self.started = asyncio.Event()
        self.delay = 0.0
        self.chunks = 1
        self.in_flight = 0
        self.max_in_flight = 0
        self.overlap = 2
        self.overlapping = asyncio.Event()
        self.fetched: list[str] = []

    async def fetch(self, stream: StreamInfo, dest_part: Path, on_bytes: ByteProgress) -> None:
        self.in_flight += 1
        self.max_in_flight = max(self.max_in_flight, self.in_flight)
        if self.in_flight >= self.overlap:
            self.overlapping.set()
        try:
            data = stream.urls[0].encode()
            write_file(dest_part, data)
            self.started.set()
            if self.gate is not None:
                await self.gate.wait()
            await asyncio.sleep(self.delay)
            chunk = 256 * 1024
            for index in range(1, self.chunks + 1):
                on_bytes(index * chunk, self.chunks * chunk)
            self.fetched.append(stream.urls[0].rsplit("/", 1)[1])
        finally:
            self.in_flight -= 1


class FakeArtwork:
    def __init__(self) -> None:
        self.error: BaseException | None = None
        self.next_error: BaseException | None = None
        self.calls: list[tuple[str, int]] = []

    async def get_cover(self, cover_id: str, size_px: int) -> bytes:
        self.calls.append((cover_id, size_px))
        await asyncio.sleep(0)
        if self.error is not None:
            raise self.error
        if self.next_error is not None:
            error, self.next_error = self.next_error, None
            raise error
        return f"jpeg:{cover_id}:{size_px}".encode()


class FakeTagger:
    def __init__(self) -> None:
        self.written: dict[tuple[str, str], TrackTags] = {}
        self.identities: dict[tuple[int, int, int], MediaIdentity] = {}
        self.errors: dict[str, BaseException] = {}
        self.before_write: Callable[[], None] | None = None

    def write(self, path: Path, tags: TrackTags) -> None:
        if self.before_write is not None:
            self.before_write()
        assert path.is_file()
        if tags.job.track.id in self.errors:
            raise self.errors[tags.job.track.id]
        self.written[tags.job.track.id, path.suffix] = tags
        if tags.identity is not None:
            self.identities[self.file_key(path)] = tags.identity

    @staticmethod
    def file_key(path: Path) -> tuple[int, int, int]:
        stat = path.stat()
        return stat.st_dev, stat.st_ino, stat.st_mtime_ns

    def read_identity(self, path: Path) -> MediaIdentity | None:
        if not path.is_file():
            return None
        return self.identities.get(self.file_key(path))


class FakeTranscoder:
    """`result` is `ok`, `fail` (raises MediaError), `empty` (writes nothing), or a custom error."""

    def __init__(self) -> None:
        self.present = True
        self.verify_failures = 0
        self.invalid_paths: set[Path] = set()
        self.result: str | BaseException = "ok"
        self.gate: asyncio.Event | None = None
        self.converting = asyncio.Event()
        self.calls: list[tuple[str, str]] = []

    async def verify(self, path: Path, expected_duration: float | None = None) -> None:
        await asyncio.sleep(0)
        if path in self.invalid_paths or not await asyncio.to_thread(path.is_file):
            raise MediaError(f"Verification failed for {path.name}")
        if self.verify_failures:
            self.verify_failures -= 1
            raise MediaError(f"Verification failed for {path.name}")

    def available(self) -> bool:
        return self.present

    async def convert(self, src: Path, dest_part: Path, options: ConversionOptions) -> None:
        self.calls.append((src.name, dest_part.name))
        await asyncio.sleep(0)
        if self.gate is not None:
            write_file(dest_part, b"half")
            self.converting.set()
            await self.gate.wait()
        if isinstance(self.result, BaseException):
            raise self.result
        if self.result == "fail":
            write_file(dest_part, b"half")
            raise MediaError(f"ffmpeg failed for {src.name}")
        if self.result == "ok":
            write_file(dest_part, b"converted:" + src.name.encode())


class FakeClock:
    def now(self) -> datetime:
        return NOW


class ListSink:
    def __init__(self) -> None:
        self.events: list[ProgressEvent] = []

    def emit(self, event: ProgressEvent) -> None:
        self.events.append(event)

    def of[E](self, kind: type[E]) -> list[E]:
        return [event for event in self.events if isinstance(event, kind)]


class EventToken:
    def __init__(self) -> None:
        self._event = asyncio.Event()

    def cancel(self) -> None:
        self._event.set()

    def is_cancelled(self) -> bool:
        return self._event.is_set()

    async def wait(self) -> None:
        await self._event.wait()


class CountingLibraryStore(FileLibraryStore):
    def __init__(self, read: IdentityReader) -> None:
        super().__init__(read)
        self.identity_reads = 0
        self.identity_batches: list[tuple[Path, ...]] = []
        self.walks = 0

    async def read_identity(self, path: Path) -> MediaIdentity | None:
        self.identity_reads += 1
        return await super().read_identity(path)

    async def read_identities(self, paths: Sequence[Path]) -> tuple[MediaIdentity | None, ...]:
        self.identity_batches.append(tuple(paths))
        return await super().read_identities(paths)

    async def walk_files(self, root: Path) -> tuple[Path, ...]:
        self.walks += 1
        return await super().walk_files(root)


@dataclass
class Harness:
    """All fakes of a download run."""

    catalog: FakeCatalog = field(default_factory=FakeCatalog)
    streams: FakeStreams = field(default_factory=FakeStreams)
    fetcher: FakeFetcher = field(default_factory=FakeFetcher)
    artwork: FakeArtwork = field(default_factory=FakeArtwork)
    tagger: FakeTagger = field(default_factory=FakeTagger)
    transcoder: FakeTranscoder = field(default_factory=FakeTranscoder)
    sink: ListSink = field(default_factory=ListSink)
    cancel: EventToken = field(default_factory=EventToken)
    covers_saved: list[Path] = field(default_factory=list)
    cover_save_error: OSError | None = None
    spotify: FakeSpotify | None = None

    def save_cover(self, data: bytes, path: Path) -> None:
        if self.cover_save_error is not None:
            raise self.cover_save_error
        path.write_bytes(data)
        self.covers_saved.append(path)

    @property
    def ports(self) -> DownloadPorts:
        return DownloadPorts(
            catalog=self.catalog,
            streams=self.streams,
            fetcher=self.fetcher,
            artwork=self.artwork,
            tagger=self.tagger,
            transcoder=self.transcoder,
            clock=FakeClock(),
            library=CountingLibraryStore(self.tagger.read_identity),
            save_cover=self.save_cover,
            spotify=self.spotify,
            run_blocking=run_file_mutation,
        )
