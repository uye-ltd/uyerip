import asyncio
import re
import unicodedata
from collections.abc import AsyncIterator, Coroutine, Iterable, Mapping, Sequence
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any, Final

from uyerip.services.concurrency import TaskCache, first_error, gather_all
from uyerip.services.errors import NotFoundError, NotStreamableError, TidalApiError, error_kind
from uyerip.services.jobs import DownloadOptions
from uyerip.services.models import (
    Album,
    Credits,
    FavoritesKind,
    ItemKind,
    ItemRef,
    OutcomeStatus,
    Playlist,
    PlaylistContext,
    Quality,
    Track,
    TrackJob,
    TrackOutcome,
    quality_format,
)
from uyerip.services.naming import (
    TrackPlacement,
    layout_path,
    layout_source,
    resolve_collision,
    track_location,
)
from uyerip.services.ports import Catalog

# Errors that fail one reference or track; any other error aborts the run.
ITEM_ERRORS: Final = (NotFoundError, NotStreamableError, TidalApiError)

PLAYLIST_CHUNK: Final = 50

# Turns a stem into a path, so collisions ignore the extension that the stream decides later.
_STEM_MARK: Final = ".track"

_NON_WORD: Final = re.compile(r"[\W_]+")


@dataclass(frozen=True, slots=True)
class ResolvedItem:
    """Jobs of one resolved item and the failures met while resolving it."""

    ref: ItemRef
    title: str
    jobs: tuple[TrackJob, ...] = ()
    failed: tuple[TrackOutcome, ...] = ()


def job_key(job: TrackJob) -> Path:
    """Location of a job without its extension; equal keys mean one file."""
    return job.directory / job.stem


def title_key(title: str) -> str:
    """Normalize an album title for duplicate detection."""
    text = unicodedata.normalize("NFKC", title).casefold()
    return " ".join(_NON_WORD.sub(" ", text).split())


def dedupe_albums(albums: Iterable[Album]) -> list[Album]:
    """Keep one album per normalized title: best quality, then most tracks, then newest."""
    best: dict[str, Album] = {}
    for album in albums:
        key = title_key(album.title)
        current = best.get(key)
        if current is None or _album_rank(album) > _album_rank(current):
            best[key] = album
    return list(best.values())


def _album_rank(album: Album) -> tuple[int, int, str]:
    quality = -1 if album.quality is None else album.quality.rank
    released = "" if album.release_date is None else album.release_date.isoformat()
    return quality, album.tracktotal, released


def failed_outcome(ref: ItemRef, title: str, error: BaseException, source: ItemRef) -> TrackOutcome:
    """Failed outcome with the error message as the reason."""
    reason = str(error) or type(error).__name__
    return TrackOutcome(
        ref, title, OutcomeStatus.FAILED, reason=reason, source=source, error_kind=error_kind(error)
    )


class Resolver:
    """Turn references into track jobs; one instance serves one run.

    Full albums and credits are fetched once per album ID, and paths are unique across the run.
    """

    def __init__(self, catalog: Catalog, options: DownloadOptions) -> None:
        self._catalog = catalog
        self._options = options
        self._root = options.output_dir or Path()
        self._albums: TaskCache[Album] = TaskCache()
        self._credits: TaskCache[Mapping[str, Credits]] = TaskCache()
        self._taken: set[Path] = set()
        self._claims: dict[tuple[str, str], str] = {}
        self._scheduled: set[tuple[str, ...]] = set()

    def close(self) -> None:
        """Cancel metadata requests that are still running."""
        self._albums.close()
        self._credits.close()

    async def resolve_all(self, refs: Iterable[ItemRef]) -> AsyncIterator[ResolvedItem]:
        """Resolve references in order, yielding each item as soon as it is ready."""
        for ref in refs:
            async for item in self.resolve(ref):
                yield item

    async def resolve(self, ref: ItemRef) -> AsyncIterator[ResolvedItem]:
        """Resolve one reference; item errors become failed items instead of raising."""
        match ref.kind:
            case ItemKind.ARTIST:
                items = self._artist(ref)
            case ItemKind.FAVORITES:
                items = self._favorites(ref)
            case _:
                items = self._single(ref)
        try:
            async for item in items:
                yield item
        except ITEM_ERRORS as error:
            yield _failed_item(ref, str(ref), error, ref)

    async def _single(self, ref: ItemRef) -> AsyncIterator[ResolvedItem]:
        catalog = self._catalog
        match ref.kind:
            case ItemKind.TRACK:
                yield await self._track(await catalog.get_track(ref.id), ref)
            case ItemKind.ALBUM:
                yield await self._album(ref.id, ref)
            case ItemKind.PLAYLIST:
                playlist = await catalog.get_playlist(ref.id)
                tracks = await catalog.get_playlist_tracks(ref.id)
                async for item in self._playlist(playlist, tracks, ref):
                    yield item
            case _:
                mix = await catalog.get_mix(ref.id)
                tracks = await catalog.get_mix_tracks(ref.id)
                async for item in self._playlist(
                    Playlist(mix.id, mix.title), tracks, ref, kind=ref.kind
                ):
                    yield item

    async def _artist(self, ref: ItemRef) -> AsyncIterator[ResolvedItem]:
        options = self._options.artist
        albums: Sequence[Album] = await self._catalog.get_artist_albums(
            ref.id, include_eps_singles=options.include_eps_singles
        )
        if options.main_artist_only:
            albums = [album for album in albums if ref.id in {a.id for a in album.artists}]
        if options.dedupe_titles:
            albums = dedupe_albums(albums)
        for album in albums:
            yield await _guarded(album.ref, album.title, ref, self._album(album.id, ref))

    async def _favorites(self, ref: ItemRef) -> AsyncIterator[ResolvedItem]:
        for entry in await self._catalog.get_favorites(FavoritesKind(ref.id)):
            match entry:
                case Track():
                    yield await _guarded(entry.ref, entry.title, ref, self._track(entry, ref))
                case Album():
                    yield await _guarded(entry.ref, entry.title, ref, self._album(entry.id, ref))
                case _:
                    playlist_ref = ItemRef(ItemKind.PLAYLIST, entry.id)
                    work = self._favorite_playlist(entry, ref)
                    async for item in _guarded_items(playlist_ref, entry.title, ref, work):
                        yield item

    async def _favorite_playlist(
        self, playlist: Playlist, source: ItemRef
    ) -> AsyncIterator[ResolvedItem]:
        tracks = await self._catalog.get_playlist_tracks(playlist.id)
        async for item in self._playlist(playlist, tracks, source):
            yield item

    async def _track(self, track: Track, source: ItemRef) -> ResolvedItem:
        album = await self._album_of(track.album.id)
        credits_by_track = await self._credits_of(album.id)
        job = self._place(track, album, source, credits_by_track.get(track.id))
        return ResolvedItem(track.ref, track.title, jobs=self._new_jobs([job]))

    async def _album(self, album_id: str, source: ItemRef) -> ResolvedItem:
        try:
            async with asyncio.TaskGroup() as group:
                album_task = group.create_task(self._album_of(album_id))
                tracks_task = group.create_task(self._catalog.get_album_tracks(album_id))
                credits_task = group.create_task(self._credits_of(album_id))
        except BaseExceptionGroup as errors:
            raise first_error(errors) from None
        album, tracks, credits_by_track = (
            album_task.result(),
            tracks_task.result(),
            credits_task.result(),
        )
        jobs = [
            self._place(track, album, source, credits_by_track.get(track.id)) for track in tracks
        ]
        title = f"{album.albumartist} - {album.title}"
        return ResolvedItem(album.ref, title, jobs=self._new_jobs(jobs))

    async def _playlist(
        self,
        playlist: Playlist,
        tracks: Sequence[Track],
        source: ItemRef,
        kind: ItemKind = ItemKind.PLAYLIST,
    ) -> AsyncIterator[ResolvedItem]:
        playlist = replace(playlist, tracks_count=len(tracks))
        ref = ItemRef(kind, playlist.id)
        if not tracks:
            yield ResolvedItem(ref, playlist.title)
        for offset in range(0, len(tracks), PLAYLIST_CHUNK):
            chunk = tracks[offset : offset + PLAYLIST_CHUNK]
            yield await self._playlist_chunk(playlist, ref, chunk, source, offset)

    async def _playlist_chunk(
        self,
        playlist: Playlist,
        ref: ItemRef,
        tracks: Sequence[Track],
        source: ItemRef,
        offset: int,
    ) -> ResolvedItem:
        album_ids = list(dict.fromkeys(track.album.id for track in tracks))
        fetched_albums, fetched_credits = await asyncio.gather(
            gather_all(map(self._album_or_error, album_ids)),
            gather_all(map(self._credits_of, album_ids)),
        )
        albums = dict(zip(album_ids, fetched_albums, strict=True))
        credits_of = dict(zip(album_ids, fetched_credits, strict=True))

        entries: list[TrackJob] = []
        failed: list[TrackOutcome] = []
        for position, track in enumerate(tracks, start=offset + 1):
            album = albums[track.album.id]
            if isinstance(album, Exception):
                failed.append(failed_outcome(track.ref, track.title, album, source))
                continue
            credits_by_track = credits_of[album.id]
            context = self._context(playlist, ref, position)
            entries.append(
                self._place(track, album, source, credits_by_track.get(track.id), context)
            )

        return ResolvedItem(
            ref,
            playlist.title,
            jobs=self._new_jobs(entries),
            failed=tuple(failed),
        )

    def _context(self, playlist: Playlist, ref: ItemRef, position: int) -> PlaylistContext:
        options = self._options
        return PlaylistContext(
            playlist,
            ref,
            position,
            layout=options.playlist_layout,
            album_as_playlist=options.album_as_playlist,
            renumber=options.renumber,
        )

    async def _album_or_error(self, album_id: str) -> Album | Exception:
        try:
            return await self._album_of(album_id)
        except ITEM_ERRORS as error:
            return error

    async def _album_of(self, album_id: str) -> Album:
        return await self._albums.get(album_id, lambda: self._catalog.get_album(album_id))

    async def _credits_of(self, album_id: str) -> Mapping[str, Credits]:
        if not self._options.metadata.credits:
            return {}
        try:
            return await self._credits.get(
                album_id, lambda: self._catalog.get_album_credits(album_id)
            )
        except ITEM_ERRORS:
            return {}

    def _place(
        self,
        track: Track,
        album: Album,
        source: ItemRef,
        track_credits: Credits | None,
        context: PlaylistContext | None = None,
    ) -> TrackJob:
        options = self._options
        composer = None if track_credits is None else ", ".join(track_credits.composers) or None
        quality = _planned_quality(options.quality, track.quality or album.quality)
        album_quality = _planned_quality(options.quality, album.quality)
        if options.strict_quality:
            quality = album_quality = options.quality
        if options.require_flac:
            quality = album_quality = Quality.LOSSLESS
        placement = TrackPlacement(track, album, quality, album_quality, composer, context)
        directory, stem = self._location(placement, source, quality)
        return TrackJob(
            ref=track.ref,
            track=track,
            album=album,
            directory=directory,
            stem=stem,
            quality=options.quality,
            planned_quality=quality,
            playlist=context,
            cover_id=album.cover_id or track.album.cover_id,
            credits=track_credits,
            source=source,
        )

    def _location(
        self, placement: TrackPlacement, source: ItemRef, quality: Quality
    ) -> tuple[Path, str]:
        options = self._options
        reserve = self._copy_suffix_reserve()
        if options.layout.enabled:
            extension, codec = quality_format(quality)
            path, _ = layout_path(
                self._root,
                placement,
                options.naming,
                options.layout,
                source=layout_source(source),
                extension=extension,
                codec=codec,
                reserve=reserve,
            )
            return path.parent, path.name
        directory, stem = track_location(self._root, placement, options.naming, reserve)
        return directory, self._claim(directory, stem, placement.track.id)

    def _copy_suffix_reserve(self) -> int:
        conversion = self._options.conversion
        if conversion is None:
            return 0
        return len((conversion.copy_suffix or f" ({conversion.codec.value})").encode())

    def _claim(self, directory: Path, stem: str, track_id: str) -> str:
        """Reserve a stem; the same track at the same wanted location gets the same stem."""
        wanted = directory / f"{stem}{_STEM_MARK}"
        key = (str(wanted).casefold(), track_id)
        claimed = self._claims.get(key)
        if claimed is None:
            path = resolve_collision(wanted, self._taken)
            self._taken.add(path)
            claimed = self._claims[key] = path.name.removesuffix(_STEM_MARK)
        return claimed

    def _new_jobs(self, jobs: Iterable[TrackJob]) -> tuple[TrackJob, ...]:
        """Jobs whose location the run has not scheduled yet."""
        fresh: list[TrackJob] = []
        for job in jobs:
            path = str(job_key(job)).casefold()
            key: tuple[str, ...] = (path,)
            if self._options.layout.enabled:
                context = job.playlist
                key = (path, job.track.id, layout_source(job.source))
                if context is not None:
                    key += (str(context.ref), str(context.position))
            if key not in self._scheduled:
                self._scheduled.add(key)
                fresh.append(job)
        return tuple(fresh)


async def _guarded(
    ref: ItemRef,
    title: str,
    source: ItemRef,
    work: Coroutine[Any, Any, ResolvedItem],
) -> ResolvedItem:
    try:
        return await work
    except ITEM_ERRORS as error:
        return _failed_item(ref, title, error, source)


async def _guarded_items(
    ref: ItemRef, title: str, source: ItemRef, items: AsyncIterator[ResolvedItem]
) -> AsyncIterator[ResolvedItem]:
    try:
        async for item in items:
            yield item
    except ITEM_ERRORS as error:
        yield _failed_item(ref, title, error, source)


def _failed_item(ref: ItemRef, title: str, error: Exception, source: ItemRef) -> ResolvedItem:
    return ResolvedItem(ref, title, failed=(failed_outcome(ref, title, error, source),))


def _planned_quality(requested: Quality, available: Quality | None) -> Quality:
    if available is None or available.rank >= requested.rank:
        return requested
    return available
