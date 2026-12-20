import asyncio
import contextlib
import itertools
import os
from collections.abc import Callable, Iterator
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Final

from uyerip.services.concurrency import TaskCache, first_error, until_cancelled
from uyerip.services.errors import (
    LOGIN_HINT,
    AssetNotReadyError,
    AuthRequiredError,
    DownloadIncompleteError,
    MediaError,
    NotStreamableError,
    PlaybackDeniedError,
    RunCancelledError,
    ServiceError,
    ToolMissingError,
)
from uyerip.services.jobs import (
    ConversionMode,
    ConversionOptions,
    DownloadOptions,
    DownloadRequest,
    ItemResolved,
    RunFinished,
    TrackFinished,
    TrackProgress,
    TrackStarted,
)
from uyerip.services.models import (
    AlbumType,
    DownloadRecord,
    Lyrics,
    OutcomeStatus,
    Quality,
    RunReport,
    StreamInfo,
    TrackJob,
    TrackOutcome,
    TrackTags,
)
from uyerip.services.naming import NamingOptions, uses_disc_directory
from uyerip.services.ports import (
    ArtworkSource,
    AudioFetcher,
    BlockingRunner,
    ByteProgress,
    CancelToken,
    Catalog,
    Clock,
    Ledger,
    ProgressSink,
    StreamProvider,
    Tagger,
    Transcoder,
)
from uyerip.services.resolve import (
    ITEM_ERRORS,
    PlaylistFile,
    ResolvedItem,
    Resolver,
    failed_outcome,
    job_key,
)

PART_MARK: Final = ".part"
PROGRESS_STEP_BYTES: Final = 512 * 1024
COVER_CACHE_SIZE: Final = 32

PLAYBACK_DENIED: Final = (
    "Tidal refused playback for this session's client (401 subStatus 4005 on every quality); "
    f"{LOGIN_HINT}, or log in with another client via "
    "UYERIP_TIDAL__CLIENT_ID and UYERIP_TIDAL__CLIENT_SECRET"
)

# Errors that abort the whole run instead of failing one track.
FATAL_ERRORS: Final = (AuthRequiredError, ToolMissingError)

_PLAYABLE: Final = frozenset({OutcomeStatus.DOWNLOADED, OutcomeStatus.SKIPPED})

type LyricsWriter = Callable[[Path, Lyrics | None], bool]
type CoverWriter = Callable[[bytes, Path], None]


@dataclass(frozen=True, slots=True)
class DownloadPorts:
    """Adapters a download run uses; blocking calls go through `run_blocking`.

    `write_lrc` writes a `.lrc` sidecar (False when there are no synced lyrics) and
    `save_cover` writes cover bytes atomically; both block.
    """

    catalog: Catalog
    streams: StreamProvider
    fetcher: AudioFetcher
    artwork: ArtworkSource
    tagger: Tagger
    ledger: Ledger
    transcoder: Transcoder
    clock: Clock
    write_lrc: LyricsWriter
    save_cover: CoverWriter
    run_blocking: BlockingRunner = asyncio.to_thread


def part_path(path: Path) -> Path:
    """Temporary file for `path`; it keeps the suffix because taggers detect formats by it."""
    return path.with_name(f"{path.stem}{PART_MARK}{path.suffix}")


def conversion_target(source: Path, options: ConversionOptions) -> Path:
    """Converted file path; a copy with the source's extension gets `copy_suffix`."""
    target = source.with_suffix(f".{options.codec.extension}")
    if target != source or options.mode is ConversionMode.REPLACE:
        return target
    suffix = options.copy_suffix or f" ({options.codec.value})"
    return source.with_name(f"{source.stem}{suffix}{source.suffix}")


def cover_directory(job: TrackJob, naming: NamingOptions) -> Path | None:
    """Album folder that gets `cover.jpg`; None for playlist folders and loose singles."""
    if job.playlist is not None and job.playlist.shapes_tags:
        return None
    if job.album.type is AlbumType.SINGLE and not naming.singles_in_album_folder:
        return None
    return job.directory.parent if uses_disc_directory(job.album, naming) else job.directory


def require_complete(report: RunReport) -> RunReport:
    """Return the report, or raise when the run was cancelled or something failed."""
    if report.cancelled:
        raise RunCancelledError(f"Cancelled after {len(report.outcomes)} finished items")
    if not report.ok:
        raise DownloadIncompleteError(f"{report.failed} of {len(report.outcomes)} items failed")
    return report


async def download(
    request: DownloadRequest,
    ports: DownloadPorts,
    sink: ProgressSink,
    cancel: CancelToken,
) -> RunReport:
    """Resolve and download a request; one failed track never stops the others.

    Raises `ToolMissingError` before any download when conversion is on and the transcoder is
    missing, and re-raises `AuthRequiredError` or `ToolMissingError` met during the run after
    cancelling the other tracks. Setting `cancel` stops the run, removes temporary files, and
    returns a partial report with `cancelled` set. Every report is also emitted as `RunFinished`.
    """
    if request.options.conversion is not None and not ports.transcoder.available():
        raise ToolMissingError("ffmpeg is required for conversion but was not found")

    run = _Run(request, ports, sink)
    started = ports.clock.now()
    cancelled = False
    try:
        await until_cancelled(run.work(), cancel)
    except RunCancelledError:
        cancelled = True
    finally:
        run.close()

    report = RunReport(request.request_id, run.outcomes(), started, ports.clock.now(), cancelled)
    sink.emit(RunFinished(report))
    return report


class _Run:
    def __init__(self, request: DownloadRequest, ports: DownloadPorts, sink: ProgressSink) -> None:
        self._request_id = request.request_id
        self._refs = request.refs
        self._options: DownloadOptions = request.options
        self._ports = ports
        self._sink = sink
        self._resolver = Resolver(ports.catalog, request.options)
        self._limit = asyncio.Semaphore(request.options.max_concurrent)
        self._order = itertools.count()
        self._outcomes: dict[int, TrackOutcome] = {}
        self._results: dict[Path, TrackOutcome] = {}
        self._playlists: list[PlaylistFile] = []
        self._covers: TaskCache[bytes] = TaskCache(max_done=COVER_CACHE_SIZE)
        self._cover_dirs: set[Path] = set()

    def outcomes(self) -> tuple[TrackOutcome, ...]:
        return tuple(self._outcomes[index] for index in sorted(self._outcomes))

    def close(self) -> None:
        self._resolver.close()
        self._covers.close()

    async def work(self) -> None:
        try:
            async with asyncio.TaskGroup() as group:
                async for item in self._resolver.resolve_all(self._refs):
                    self._accept(item, group)
        except BaseExceptionGroup as errors:
            raise first_error(errors) from None
        await self._write_playlists()

    def _accept(self, item: ResolvedItem, group: asyncio.TaskGroup) -> None:
        self._sink.emit(
            ItemResolved(self._request_id, item.ref, item.title, len(item.jobs) + len(item.failed))
        )
        for outcome in item.failed:
            group.create_task(self._resolve_failed(next(self._order), outcome))
        for job in item.jobs:
            group.create_task(self._track(next(self._order), job))
        if item.playlist_file is not None:
            self._playlists.append(item.playlist_file)

    async def _resolve_failed(self, index: int, outcome: TrackOutcome) -> None:
        await self._note_failure(outcome)
        self._finish(index, outcome)

    async def _track(self, index: int, job: TrackJob) -> None:
        async with self._limit:
            self._sink.emit(TrackStarted(self._request_id, job.ref, job.track.title))
            try:
                outcome = await self._process(job)
            except FATAL_ERRORS:
                raise
            # Isolation: any other error fails only this track.
            except Exception as error:  # noqa: BLE001
                outcome = failed_outcome(job.ref, job.track.title, error, job.source or job.ref)
            if outcome.status is OutcomeStatus.FAILED:
                await self._note_failure(self._failure_of(job, outcome))
        self._results[job_key(job)] = outcome
        self._finish(index, outcome)

    def _finish(self, index: int, outcome: TrackOutcome) -> None:
        self._outcomes[index] = outcome
        self._sink.emit(TrackFinished(self._request_id, outcome))

    @staticmethod
    def _failure_of(job: TrackJob, outcome: TrackOutcome) -> TrackOutcome:
        """Failure to record: a playlist track is retried through its playlist."""
        if job.playlist is None:
            return outcome
        return replace(outcome, ref=job.playlist.ref)

    async def _note_failure(self, outcome: TrackOutcome) -> None:
        if not self._options.use_db or self._options.dry_run:
            return
        ports = self._ports
        with contextlib.suppress(ServiceError, OSError):
            reason = outcome.reason or "failed"
            await ports.run_blocking(
                ports.ledger.record_failure, outcome.ref, reason, ports.clock.now()
            )

    async def _process(self, job: TrackJob) -> TrackOutcome:
        existing = await self._existing(job)
        if existing is not None:
            return existing
        if self._options.dry_run:
            return self._planned(job)
        stream = await self._stream(job)
        return await self._deliver(job, stream)

    async def _existing(self, job: TrackJob) -> TrackOutcome | None:
        options = self._options
        if options.force:
            return None
        if options.use_db:
            paths = await self._ports.run_blocking(self._ports.ledger.is_downloaded, job.track.id)
        else:
            paths = tuple(path for path in self._candidates(job) if path.exists())[:1]
        if not paths:
            return None
        skipped = self._outcome(job, OutcomeStatus.SKIPPED, paths[0])
        return replace(skipped, extra_paths=paths[1:], reason="already downloaded")

    def _candidates(self, job: TrackJob) -> Iterator[Path]:
        conversion = self._options.conversion
        for extension in ("flac", "m4a"):
            final = job.path(extension)
            yield final
            if conversion is not None and conversion.mode is ConversionMode.REPLACE:
                yield conversion_target(final, conversion)

    def _planned(self, job: TrackJob) -> TrackOutcome:
        quality = job.planned_quality or job.quality
        final = job.path("flac" if quality is Quality.LOSSLESS else "m4a")
        planned = replace(self._outcome(job, OutcomeStatus.PLANNED, final), quality=quality)
        conversion = self._options.conversion
        if conversion is None:
            return planned
        target = conversion_target(final, conversion)
        if conversion.mode is ConversionMode.REPLACE:
            return replace(planned, path=target)
        return replace(planned, extra_paths=(target,))

    def _outcome(self, job: TrackJob, status: OutcomeStatus, path: Path) -> TrackOutcome:
        return TrackOutcome(job.ref, job.track.title, status, path=path, source=job.source)

    async def _stream(self, job: TrackJob) -> StreamInfo:
        if self._options.require_flac:
            try:
                stream = await self._ports.streams.get_stream(job.track.id, Quality.LOSSLESS)
            except NotStreamableError as error:
                raise NotStreamableError(f"FLAC unavailable: {error}") from error
            if stream.quality is not Quality.LOSSLESS or stream.extension != "flac":
                raise NotStreamableError("FLAC unavailable: Tidal returned a different format")
            return stream

        reason = f"No stream for track {job.track.id}"
        all_not_ready = True
        for quality in job.quality.fallbacks():
            try:
                return await self._ports.streams.get_stream(job.track.id, quality)
            except NotStreamableError as error:
                all_not_ready = all_not_ready and isinstance(error, AssetNotReadyError)
                reason = str(error) or reason
        if all_not_ready and job.track.streamable:
            raise PlaybackDeniedError(PLAYBACK_DENIED)
        raise NotStreamableError(reason)

    async def _deliver(self, job: TrackJob, stream: StreamInfo) -> TrackOutcome:
        metadata = self._options.metadata
        final = job.path(stream.extension)
        lyrics = await self._lyrics(job)
        cover, warnings = await self._embedded_cover(job)
        tags = TrackTags(
            job,
            stream,
            cover=cover,
            lyrics=lyrics if metadata.embed_lyrics else None,
            credits=job.credits if metadata.credits else None,
            replaygain=metadata.replaygain,
            exclude_tags=frozenset(metadata.exclude_tags),
        )

        await self._fetch(job, stream, final, tags)
        warnings += await self._sidecars(job, final, lyrics)
        try:
            path, extra_paths = await self._convert(final, tags)
        except FATAL_ERRORS:
            raise
        except (ServiceError, OSError) as error:
            reason = f"Conversion failed: {error}"
            failed = self._outcome(job, OutcomeStatus.FAILED, final)
            return replace(failed, reason=reason, quality=stream.quality)

        await self._record(job, stream, path, extra_paths)
        downloaded = self._outcome(job, OutcomeStatus.DOWNLOADED, path)
        return replace(
            downloaded,
            extra_paths=extra_paths,
            quality=stream.quality,
            warnings=warnings,
        )

    async def _lyrics(self, job: TrackJob) -> Lyrics | None:
        metadata = self._options.metadata
        if not (metadata.embed_lyrics or metadata.write_lrc):
            return None
        try:
            return await self._ports.catalog.get_lyrics(job.track.id)
        except ITEM_ERRORS:
            return None

    async def _embedded_cover(self, job: TrackJob) -> tuple[bytes | None, tuple[str, ...]]:
        artwork = self._options.artwork
        if not artwork.embed or job.cover_id is None:
            return None, ()
        try:
            return await self._cover(job.cover_id, artwork.embed_px), ()
        except (ServiceError, OSError) as error:
            return None, (f"Cover not embedded: {error}",)

    async def _cover(self, cover_id: str, size_px: int) -> bytes:
        artwork = self._ports.artwork
        return await self._covers.get(
            f"{cover_id}:{size_px}", lambda: artwork.get_cover(cover_id, size_px)
        )

    async def _fetch(self, job: TrackJob, stream: StreamInfo, final: Path, tags: TrackTags) -> None:
        ports = self._ports
        part = part_path(final)
        part.parent.mkdir(parents=True, exist_ok=True)
        try:
            await ports.fetcher.fetch(stream, part, self._progress(job))
            await ports.run_blocking(ports.tagger.write, part, tags)
            os.replace(part, final)
        except BaseException:
            _remove(part)
            raise

    def _progress(self, job: TrackJob) -> ByteProgress:
        last = -PROGRESS_STEP_BYTES

        def report(received: int, total: int | None) -> None:
            nonlocal last
            if received - last < PROGRESS_STEP_BYTES and received != total:
                return
            last = received
            self._sink.emit(TrackProgress(self._request_id, job.ref, received, total))

        return report

    async def _sidecars(self, job: TrackJob, final: Path, lyrics: Lyrics | None) -> tuple[str, ...]:
        warnings: list[str] = []
        if self._options.metadata.write_lrc and lyrics is not None:
            try:
                await self._ports.run_blocking(
                    self._ports.write_lrc, final.with_suffix(".lrc"), lyrics
                )
            except OSError as error:
                warnings.append(f"Lyrics file not written: {error}")
        warning = await self._save_cover(job)
        if warning is not None:
            warnings.append(warning)
        return tuple(warnings)

    async def _save_cover(self, job: TrackJob) -> str | None:
        artwork = self._options.artwork
        directory = cover_directory(job, self._options.naming)
        if not artwork.save or job.cover_id is None or directory is None:
            return None
        if directory in self._cover_dirs:
            return None
        self._cover_dirs.add(directory)

        path = directory / artwork.file_name
        if path.exists() and not self._options.force:
            return None
        try:
            data = await self._cover(job.cover_id, artwork.save_px)
            await self._ports.run_blocking(self._ports.save_cover, data, path)
        except (ServiceError, OSError) as error:
            return f"Cover not saved: {error}"
        return None

    async def _convert(self, final: Path, tags: TrackTags) -> tuple[Path, tuple[Path, ...]]:
        conversion = self._options.conversion
        if conversion is None:
            return final, ()

        ports = self._ports
        target = conversion_target(final, conversion)
        part = part_path(target)
        try:
            await ports.transcoder.convert(final, part, conversion)
            if not part.is_file() or part.stat().st_size == 0:
                raise MediaError(f"Conversion produced no output for {final.name}")
            await ports.run_blocking(ports.tagger.write, part, tags)
            os.replace(part, target)
        except BaseException:
            _remove(part)
            raise

        if conversion.mode is ConversionMode.COPY:
            return final, (target,)
        if target != final:
            _remove(final)
        return target, ()

    async def _record(
        self, job: TrackJob, stream: StreamInfo, path: Path, extra_paths: tuple[Path, ...]
    ) -> None:
        if not self._options.use_db:
            return
        ports = self._ports
        record = DownloadRecord(
            track_id=job.track.id,
            path=path,
            quality=stream.quality,
            downloaded_at=ports.clock.now(),
            bit_depth=stream.bit_depth,
            sample_rate=stream.sample_rate,
            isrc=job.track.isrc,
            album_id=job.album.id,
            extra_paths=extra_paths,
        )
        await ports.run_blocking(ports.ledger.record_download, record)

    async def _write_playlists(self) -> None:
        if self._options.dry_run:
            return
        for playlist in self._playlists:
            text = "\n".join(self._m3u8_lines(playlist)) + "\n"
            try:
                await self._ports.run_blocking(_write_text_atomic, playlist.path, text)
            except OSError as error:
                outcome = failed_outcome(playlist.ref, playlist.title, error, playlist.ref)
                # Not a track: the event would advance the sink's track counter past its total.
                self._outcomes[next(self._order)] = outcome

    def _m3u8_lines(self, playlist: PlaylistFile) -> list[str]:
        lines = ["#EXTM3U"]
        for job in playlist.entries:
            path = _playable_path(self._results.get(job_key(job)))
            if path is None:
                continue
            relative = Path(os.path.relpath(path, playlist.path.parent)).as_posix()
            track = job.track
            lines += [f"#EXTINF:{track.duration},{track.artist} - {track.title}", relative]
        return lines


def _write_text_atomic(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = part_path(path)
    try:
        temp.write_text(text, encoding="utf-8")
        os.replace(temp, path)
    except BaseException:
        _remove(temp)
        raise


def _playable_path(outcome: TrackOutcome | None) -> Path | None:
    if outcome is None or outcome.status not in _PLAYABLE or outcome.path is None:
        return None
    return outcome.path if outcome.path.exists() else None


def _remove(path: Path) -> None:
    path.unlink(missing_ok=True)
