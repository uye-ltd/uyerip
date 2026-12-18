import asyncio
from collections import Counter
from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from pathlib import Path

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
    AlbumRef,
    Artist,
    Credits,
    DownloadRecord,
    FailureRecord,
    FavoritesKind,
    ItemKind,
    ItemRef,
    Lyrics,
    Mix,
    Playlist,
    Quality,
    SearchHit,
    StreamInfo,
    Track,
    TrackTags,
)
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

    async def get_artist(self, artist_id: str) -> Artist:
        await self._call(f"get_artist:{artist_id}")
        return ARTIST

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
    """Writes the `.part` file, then waits on `gate` when set; never removes the file itself."""

    def __init__(self) -> None:
        self.gate: asyncio.Event | None = None
        self.started = asyncio.Event()
        self.delay = 0.0
        self.chunks = 1
        self.in_flight = 0
        self.max_in_flight = 0
        self.fetched: list[str] = []

    async def fetch(self, stream: StreamInfo, dest_part: Path, on_bytes: ByteProgress) -> None:
        self.in_flight += 1
        self.max_in_flight = max(self.max_in_flight, self.in_flight)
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
        self.calls: list[tuple[str, int]] = []

    async def get_cover(self, cover_id: str, size_px: int) -> bytes:
        self.calls.append((cover_id, size_px))
        await asyncio.sleep(0)
        if self.error is not None:
            raise self.error
        return f"jpeg:{cover_id}:{size_px}".encode()


class FakeTagger:
    def __init__(self) -> None:
        self.written: dict[str, TrackTags] = {}
        self.errors: dict[str, BaseException] = {}

    def write(self, path: Path, tags: TrackTags) -> None:
        assert path.is_file()
        if tags.job.track.id in self.errors:
            raise self.errors[tags.job.track.id]
        self.written[path.name] = tags


class FakeLedger:
    def __init__(self) -> None:
        self.downloads: dict[str, DownloadRecord] = {}
        self.failures: dict[ItemRef, FailureRecord] = {}
        self.calls: Counter[str] = Counter()
        self.failure_error: BaseException | None = None
        self.check_files = True

    def is_downloaded(self, track_id: str) -> tuple[Path, ...] | None:
        self.calls["is_downloaded"] += 1
        record = self.downloads.get(track_id)
        if record is None or (self.check_files and not record.path.exists()):
            return None
        return (record.path, *record.extra_paths)

    def record_download(self, record: DownloadRecord) -> None:
        self.calls["record_download"] += 1
        self.downloads[record.track_id] = record
        self.failures.pop(ItemRef(ItemKind.TRACK, record.track_id), None)

    def record_failure(self, ref: ItemRef, reason: str, at: datetime) -> None:
        self.calls["record_failure"] += 1
        if self.failure_error is not None:
            raise self.failure_error
        previous = self.failures.get(ref)
        attempts = 1 if previous is None else previous.attempts + 1
        self.failures[ref] = FailureRecord(ref, reason, attempts, at)

    def list_history(self, limit: int | None = None) -> Sequence[DownloadRecord]:
        records = list(self.downloads.values())
        return records if limit is None else records[:limit]

    def forget(self, track_ids: Collection[str]) -> int:
        return sum(1 for track_id in track_ids if self.downloads.pop(track_id, None))

    def list_failures(self) -> Sequence[FailureRecord]:
        return list(self.failures.values())

    def clear_failures(self, refs: Collection[ItemRef] | None = None) -> int:
        self.calls["clear_failures"] += 1
        targets = list(self.failures) if refs is None else [r for r in refs if r in self.failures]
        for ref in targets:
            del self.failures[ref]
        return len(targets)


class FakeTranscoder:
    """`result` is `ok`, `fail` (raises MediaError), `empty` (writes nothing), or a custom error."""

    def __init__(self) -> None:
        self.present = True
        self.result: str | BaseException = "ok"
        self.calls: list[tuple[str, str]] = []

    def available(self) -> bool:
        return self.present

    async def convert(self, src: Path, dest_part: Path, options: ConversionOptions) -> None:
        self.calls.append((src.name, dest_part.name))
        await asyncio.sleep(0)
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


@dataclass
class Harness:
    """All fakes of a download run."""

    catalog: FakeCatalog = field(default_factory=FakeCatalog)
    streams: FakeStreams = field(default_factory=FakeStreams)
    fetcher: FakeFetcher = field(default_factory=FakeFetcher)
    artwork: FakeArtwork = field(default_factory=FakeArtwork)
    tagger: FakeTagger = field(default_factory=FakeTagger)
    ledger: FakeLedger = field(default_factory=FakeLedger)
    transcoder: FakeTranscoder = field(default_factory=FakeTranscoder)
    sink: ListSink = field(default_factory=ListSink)
    cancel: EventToken = field(default_factory=EventToken)
    lrc_written: list[Path] = field(default_factory=list)
    covers_saved: list[Path] = field(default_factory=list)
    cover_save_error: OSError | None = None
    lrc_error: OSError | None = None

    def write_lrc(self, path: Path, lyrics: Lyrics | None) -> bool:
        if self.lrc_error is not None:
            raise self.lrc_error
        if lyrics is None or not lyrics.synced:
            return False
        path.write_text(lyrics.synced, encoding="utf-8")
        self.lrc_written.append(path)
        return True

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
            ledger=self.ledger,
            transcoder=self.transcoder,
            clock=FakeClock(),
            write_lrc=self.write_lrc,
            save_cover=self.save_cover,
        )
