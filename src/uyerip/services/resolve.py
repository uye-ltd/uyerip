import asyncio
import unicodedata
from collections.abc import AsyncIterator, Callable, Coroutine, Iterable, Mapping, Sequence
from dataclasses import dataclass, replace
from itertools import batched
from pathlib import Path
from typing import Any, Final

from uyerip.services.concurrency import TaskCache, first_error, gather_all
from uyerip.services.errors import (
    SPOTIFY_SETUP_HINT,
    InvalidInputError,
    NotFoundError,
    NotStreamableError,
    SpotifyApiError,
    SpotifyAuthRequiredError,
    TidalApiError,
    error_kind,
)
from uyerip.services.jobs import DownloadOptions
from uyerip.services.match import ARTIST_RELEASES, Match, Matcher, describe, title_key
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
    Service,
    SpotifyEntry,
    SpotifyPlaylist,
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
    uses_field,
)
from uyerip.services.ports import Catalog, SpotifyCatalog

# Errors that fail one reference or track; any other error aborts the run.
ITEM_ERRORS: Final = (NotFoundError, NotStreamableError, TidalApiError, SpotifyApiError)

PLAYLIST_CHUNK: Final = 50

# Playlist entries matched at the same time.
MATCH_CONCURRENCY: Final = 8

# Turns a stem into a path, so collisions ignore the extension that the stream decides later.
_STEM_MARK: Final = ".track"


@dataclass(frozen=True, slots=True)
class ResolvedItem:
    """Jobs of one resolved item and the failures met while resolving it."""

    ref: ItemRef
    title: str
    jobs: tuple[TrackJob, ...] = ()
    failed: tuple[TrackOutcome, ...] = ()


@dataclass(frozen=True, slots=True)
class _PlaylistTrack:
    """Tidal track at a playlist position."""

    position: int
    track: Track
    warnings: tuple[str, ...] = ()


def job_key(job: TrackJob) -> Path:
    """Location of a job without its extension; equal keys mean one file."""
    return job.directory / job.stem


def dedupe_albums(albums: Iterable[Album]) -> list[Album]:
    """Keep one album per normalized title: best quality, then most tracks, then newest."""
    best: dict[str, Album] = {}
    for album in albums:
        # A title of symbols only has an empty key; the raw form cannot equal a non-empty one.
        key = (
            title_key(album.title) or unicodedata.normalize("NFKC", album.title).casefold().strip()
        )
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
    Jobs carry credits only when a path template uses them; others are read with `track_credits`.
    """

    def __init__(
        self,
        catalog: Catalog,
        options: DownloadOptions,
        spotify: SpotifyCatalog | None = None,
    ) -> None:
        self._catalog = catalog
        self._spotify = spotify
        self._matching = asyncio.Semaphore(MATCH_CONCURRENCY)
        self._options = options
        self._root = options.output_dir or Path()
        self._credits_in_paths = options.metadata.credits and _uses_composer(options)
        self._albums: TaskCache[Album] = TaskCache()
        self._credits: TaskCache[Mapping[str, Credits]] = TaskCache()
        self._taken: set[str] = set()  # case-folded paths
        self._claims: dict[tuple[str, str], str] = {}
        self._scheduled: set[tuple[str, ...]] = set()

    def close(self) -> None:
        """Cancel metadata requests that are still running."""
        self._albums.close()
        self._credits.close()

    async def track_credits(self, job: TrackJob) -> tuple[Credits | None, str | None]:
        """Return the credits of a job's track and a warning when they cannot be fetched."""
        if not self._options.metadata.credits:
            return None, None
        try:
            credits_by_track = await self._credits_of(job.album.id)
        except NotFoundError:
            return None, None
        except ITEM_ERRORS as error:
            return None, f"Credits not embedded: {error}"
        return credits_by_track.get(job.track.id), None

    async def resolve_all(self, refs: Iterable[ItemRef]) -> AsyncIterator[ResolvedItem]:
        """Resolve references in order, yielding each item as soon as it is ready."""
        for ref in refs:
            async for item in self.resolve(ref):
                yield item

    async def resolve(self, ref: ItemRef) -> AsyncIterator[ResolvedItem]:
        """Resolve one reference; item errors become failed items instead of raising."""
        match ref.kind:
            case _ if ref.service is Service.SPOTIFY:
                items = self._from_spotify(ref)
            case ItemKind.ARTIST:
                items = self._artist(ref.id, ref)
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
                yield await self._track_by_id(ref.id, ref)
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

    async def _from_spotify(self, ref: ItemRef) -> AsyncIterator[ResolvedItem]:
        """Find the Tidal counterpart of a Spotify item and resolve it with `ref` as the source."""
        spotify = self._spotify
        if spotify is None:
            raise SpotifyAuthRequiredError(f"Spotify is not configured: {SPOTIFY_SETUP_HINT}")
        matcher = Matcher(self._catalog, spotify, by_title=self._options.match_by_title)
        match ref.kind:
            case ItemKind.TRACK:
                found = await matcher.track(await spotify.get_track(ref.id))
                yield await self._matched(ItemKind.TRACK, found, ref, self._track_by_id)
            case ItemKind.ALBUM:
                found = await matcher.album(await spotify.get_album(ref.id))
                yield await self._matched(ItemKind.ALBUM, found, ref, self._album)
            case ItemKind.ARTIST:
                artist = await spotify.get_artist_releases(ref.id, ARTIST_RELEASES)
                async for item in self._artist(await matcher.artist(artist), ref):
                    yield item
            case _:
                playlist = await spotify.get_playlist(ref.id)
                async for item in self._spotify_playlist(playlist, spotify, matcher, ref):
                    yield item

    async def _matched(
        self,
        kind: ItemKind,
        found: Match,
        source: ItemRef,
        resolve: Callable[[str, ItemRef], Coroutine[Any, Any, ResolvedItem]],
    ) -> ResolvedItem:
        """Resolve a matched Tidal item, adding the match warnings to its jobs and failures."""
        work = resolve(found.id, source)
        item = await _guarded(ItemRef(kind, found.id), found.title, source, work)
        return replace(
            item,
            jobs=tuple(replace(job, warnings=found.warnings) for job in item.jobs),
            failed=tuple(replace(outcome, warnings=found.warnings) for outcome in item.failed),
        )

    async def _spotify_playlist(
        self,
        found: SpotifyPlaylist,
        spotify: SpotifyCatalog,
        matcher: Matcher,
        ref: ItemRef,
    ) -> AsyncIterator[ResolvedItem]:
        last = max((entry.position for entry in found.entries), default=0)
        playlist = Playlist(found.id, found.title, found.owner, max(found.total, last))
        if not found.entries and not found.truncated:
            yield ResolvedItem(ref, found.title)

        # Matching a chunk only when it is needed lets the first downloads start early.
        for chunk in batched(found.entries, PLAYLIST_CHUNK, strict=False):
            entries = await gather_all(
                self._match_entry(entry, spotify, matcher, ref) for entry in chunk
            )
            yield await self._playlist_chunk(playlist, ref, entries, ref)

        if found.truncated:
            size = f"{last} of {found.total}" if found.total > last else str(last)
            error = SpotifyApiError(
                f"Spotify listed only the first {size} entries of {found.title!r}, so the rest "
                "were not downloaded; if the playlist is not yours, copy it into your own "
                "account and download the copy (a private copy needs 'uyerip spotify login')"
            )
            yield _failed_item(ref, found.title, error, ref)

    async def _match_entry(
        self,
        entry: SpotifyEntry,
        spotify: SpotifyCatalog,
        matcher: Matcher,
        source: ItemRef,
    ) -> _PlaylistTrack | TrackOutcome:
        if entry.id is None:
            name = describe(entry.title, entry.artists)
            missing = NotFoundError(f"{name} is a local file or no longer on Spotify")
            return failed_outcome(source, entry.title, missing, source)

        ref = ItemRef(ItemKind.TRACK, entry.id, Service.SPOTIFY)
        warnings: tuple[str, ...] = ()
        async with self._matching:
            try:
                found = await matcher.track(entry.track or await spotify.get_track(entry.id))
                ref, warnings = ItemRef(ItemKind.TRACK, found.id), found.warnings
                track = await self._catalog.get_track(found.id)
            except ITEM_ERRORS as error:
                return replace(
                    failed_outcome(ref, entry.title, error, source),
                    warnings=warnings,
                )
        return _PlaylistTrack(entry.position, track, warnings)

    async def _artist(self, artist_id: str, ref: ItemRef) -> AsyncIterator[ResolvedItem]:
        options = self._options.artist
        albums: Sequence[Album] = await self._catalog.get_artist_albums(
            artist_id, include_eps_singles=options.include_eps_singles
        )
        if options.main_artist_only:
            albums = [album for album in albums if artist_id in {a.id for a in album.artists}]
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

    async def _track_by_id(self, track_id: str, source: ItemRef) -> ResolvedItem:
        return await self._track(await self._catalog.get_track(track_id), source)

    async def _track(self, track: Track, source: ItemRef) -> ResolvedItem:
        album = await self._album_of(track.album.id)
        credits_by_track = await self._path_credits(album.id)
        placed = self._try_place(track, album, source, credits_by_track.get(track.id))
        if isinstance(placed, TrackOutcome):
            return ResolvedItem(track.ref, track.title, failed=(placed,))
        return ResolvedItem(track.ref, track.title, jobs=self._new_jobs([placed]))

    async def _album(self, album_id: str, source: ItemRef) -> ResolvedItem:
        try:
            async with asyncio.TaskGroup() as group:
                album_task = group.create_task(self._album_of(album_id))
                tracks_task = group.create_task(self._catalog.get_album_tracks(album_id))
                credits_task = group.create_task(self._path_credits(album_id))
        except BaseExceptionGroup as errors:
            raise first_error(errors) from None
        album, tracks, credits_by_track = (
            album_task.result(),
            tracks_task.result(),
            credits_task.result(),
        )
        jobs: list[TrackJob] = []
        failed: list[TrackOutcome] = []
        for track in tracks:
            placed = self._try_place(track, album, source, credits_by_track.get(track.id))
            if isinstance(placed, TrackOutcome):
                failed.append(placed)
            else:
                jobs.append(placed)
        title = f"{album.albumartist} - {album.title}"
        return ResolvedItem(album.ref, title, jobs=self._new_jobs(jobs), failed=tuple(failed))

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
        entries = (_PlaylistTrack(position, track) for position, track in enumerate(tracks, 1))
        for chunk in batched(entries, PLAYLIST_CHUNK, strict=False):
            yield await self._playlist_chunk(playlist, ref, chunk, source)

    async def _playlist_chunk(
        self,
        playlist: Playlist,
        ref: ItemRef,
        entries: Sequence[_PlaylistTrack | TrackOutcome],
        source: ItemRef,
    ) -> ResolvedItem:
        """Place the tracks of one chunk; entries that already failed are passed through."""
        album_ids = list(
            dict.fromkeys(
                entry.track.album.id for entry in entries if isinstance(entry, _PlaylistTrack)
            )
        )
        fetched_albums, fetched_credits = await asyncio.gather(
            gather_all(map(self._album_or_error, album_ids)),
            gather_all(map(self._path_credits, album_ids)),
        )
        albums = dict(zip(album_ids, fetched_albums, strict=True))
        credits_of = dict(zip(album_ids, fetched_credits, strict=True))

        jobs: list[TrackJob] = []
        failed: list[TrackOutcome] = []
        for entry in entries:
            if isinstance(entry, TrackOutcome):
                failed.append(entry)
                continue
            track = entry.track
            album = albums[track.album.id]
            if isinstance(album, Exception):
                outcome = failed_outcome(track.ref, track.title, album, source)
                failed.append(replace(outcome, warnings=entry.warnings))
                continue
            credits_by_track = credits_of[album.id]
            context = self._context(playlist, ref, entry.position)
            placed = self._try_place(track, album, source, credits_by_track.get(track.id), context)
            if isinstance(placed, TrackOutcome):
                failed.append(replace(placed, warnings=entry.warnings))
            else:
                jobs.append(replace(placed, warnings=entry.warnings))

        return ResolvedItem(
            ref,
            playlist.title,
            jobs=self._new_jobs(jobs),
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

    async def _path_credits(self, album_id: str) -> Mapping[str, Credits]:
        """Credits needed to place the tracks of an album; `track_credits` reports failures."""
        if not self._credits_in_paths:
            return {}
        try:
            return await self._credits_of(album_id)
        except ITEM_ERRORS:
            return {}

    async def _credits_of(self, album_id: str) -> Mapping[str, Credits]:
        return await self._credits.get(album_id, lambda: self._catalog.get_album_credits(album_id))

    def _try_place(
        self,
        track: Track,
        album: Album,
        source: ItemRef,
        track_credits: Credits | None,
        context: PlaylistContext | None = None,
    ) -> TrackJob | TrackOutcome:
        """Place a track, or fail only that track when it has no valid path."""
        try:
            return self._place(track, album, source, track_credits, context)
        except InvalidInputError as error:
            return failed_outcome(track.ref, track.title, error, source)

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
            self._taken.add(str(path).casefold())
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


def _uses_composer(options: DownloadOptions) -> bool:
    """Whether a template that places tracks reads `{composer}`."""
    layout = options.layout
    if layout.enabled:
        templates = [layout.track or "", *(rule.track for rule in layout.rules)]
    else:
        templates = [options.naming.track_file]
    return any(uses_field(template, "composer") for template in templates)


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
