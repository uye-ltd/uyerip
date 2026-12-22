import asyncio
import itertools
from collections.abc import AsyncIterator, Callable
from contextlib import AsyncExitStack, asynccontextmanager
from dataclasses import dataclass, replace
from datetime import date
from pathlib import Path
from typing import Final
from uuid import uuid4

from uyerip.services import numbering
from uyerip.services.concurrency import TaskCache, first_error, until_cancelled
from uyerip.services.errors import (
    LOGIN_HINT,
    AssetNotReadyError,
    AuthRequiredError,
    DownloadIncompleteError,
    InvalidInputError,
    JournalError,
    MediaError,
    NotStreamableError,
    PlaybackDeniedError,
    RunCancelledError,
    ServiceError,
    StorageError,
    ToolMissingError,
    error_kind,
)
from uyerip.services.jobs import (
    ConversionMode,
    ConversionOptions,
    DownloadRequest,
    ItemResolved,
    RunFinished,
    TrackFinished,
    TrackProgress,
    TrackStarted,
)
from uyerip.services.local import LocalLibrary, Target, conversion_profile
from uyerip.services.models import (
    AlbumType,
    ItemKind,
    ItemRef,
    Lyrics,
    MediaIdentity,
    MediaRole,
    OutcomeStatus,
    Quality,
    RunReport,
    Service,
    StreamInfo,
    TrackJob,
    TrackOutcome,
    TrackTags,
    quality_format,
)
from uyerip.services.naming import (
    DIRECT_SOURCES,
    NamingOptions,
    SinglesNumbering,
    TrackPlacement,
    layout_path,
    layout_source,
    uses_disc_directory,
)
from uyerip.services.ports import (
    ArtworkSource,
    AudioFetcher,
    BlockingRunner,
    ByteProgress,
    CancelToken,
    Catalog,
    Clock,
    LibraryStore,
    ProgressSink,
    SpotifyCatalog,
    StreamProvider,
    Tagger,
    Transcoder,
)
from uyerip.services.resolve import ITEM_ERRORS, ResolvedItem, Resolver, failed_outcome

PROGRESS_STEP_BYTES: Final = 512 * 1024
COVER_CACHE_SIZE: Final = 32
PLAYBACK_DENIED: Final = (
    "Tidal refused playback for this session's client (401 subStatus 4005 on every quality); "
    f"{LOGIN_HINT}, or log in with another client via "
    "UYERIP_TIDAL__CLIENT_ID and UYERIP_TIDAL__CLIENT_SECRET"
)
FATAL_ERRORS: Final = (AuthRequiredError, ToolMissingError, JournalError)


@dataclass(frozen=True, slots=True)
class DownloadPorts:
    """Adapters used to download, verify, identify and publish audio.

    Without `spotify`, Spotify references fail and the rest of the run continues.
    """

    catalog: Catalog
    streams: StreamProvider
    fetcher: AudioFetcher
    artwork: ArtworkSource
    tagger: Tagger
    transcoder: Transcoder
    clock: Clock
    save_cover: Callable[[bytes, Path], None]
    library: LibraryStore
    run_blocking: BlockingRunner
    spotify: SpotifyCatalog | None = None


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
    """Resolve and download a request, isolating track-level errors."""
    if not request.options.dry_run and not ports.transcoder.available():
        raise ToolMissingError("ffmpeg is required to verify downloads but was not found")
    root = await ports.library.resolve_path(request.options.output_dir)
    run = _Run(request, ports, sink, root)
    started = ports.clock.now()
    cancelled = False
    try:
        await until_cancelled(run.work(), cancel)
    except RunCancelledError:
        cancelled = True
    finally:
        run.close()
    report = RunReport(
        request.request_id,
        run.outcomes(),
        started,
        ports.clock.now(),
        cancelled,
        tuple(run.moves.items()),
    )
    sink.emit(RunFinished(report))
    return report


def _codec(codec: str) -> str:
    name = codec.lower()
    return "aac" if name.startswith(("mp4a", "aac")) else name


@dataclass(frozen=True, slots=True)
class _Staging:
    """Output chosen under the folder lock; `expected` is the file that it replaces."""

    target: Target
    tags: TrackTags
    expected: numbering.FileIdentity | None = None
    source: Path | None = None
    source_identity: numbering.FileIdentity | None = None


class _Run:
    def __init__(
        self, request: DownloadRequest, ports: DownloadPorts, sink: ProgressSink, root: Path
    ) -> None:
        self._request_id = request.request_id
        self._refs = request.refs
        self._options = request.options
        self._root = root
        self._ports = ports
        self._sink = sink
        self._resolver = Resolver(ports.catalog, request.options, ports.spotify)
        self._limit = asyncio.Semaphore(request.options.max_concurrent)
        self._order = itertools.count()
        self._outcomes: dict[int, TrackOutcome] = {}
        self._covers: TaskCache[bytes] = TaskCache(max_done=COVER_CACHE_SIZE)
        self._cover_dirs: set[Path] = set()
        self._cover_locks: dict[Path, asyncio.Lock] = {}
        self._cover_warnings: set[tuple[Path, str]] = set()
        self._numbered: dict[Path, ItemRef] = {}
        self._blocked: dict[Path, BaseException] = {}
        self._local = LocalLibrary(ports.library, ports.transcoder, request.options, root)
        self._planning_lock = asyncio.Lock()
        self._path_locks: dict[Path, asyncio.Lock] = {}
        self.moves: dict[Path, Path] = {}

    def outcomes(self) -> tuple[TrackOutcome, ...]:
        """Return final outcomes with paths adjusted for successful renumbering."""
        results = []
        for _, outcome in sorted(self._outcomes.items()):
            results.append(
                replace(
                    outcome,
                    path=self.moves.get(outcome.path, outcome.path)
                    if outcome.path is not None
                    else None,
                    extra_paths=tuple(self.moves.get(path, path) for path in outcome.extra_paths),
                )
            )
        return tuple(results)

    def close(self) -> None:
        self._resolver.close()
        self._covers.close()

    async def work(self) -> None:
        numbered: list[tuple[int, TrackJob]] = []
        try:
            async with asyncio.TaskGroup() as group:
                async for item in self._resolver.resolve_all(self._refs):
                    await self._accept(item, group, numbered)
                for index, job in sorted(
                    numbered, key=lambda pair: pair[1].album.release_date or date.max
                ):
                    await self._track(index, job)
        except BaseExceptionGroup as errors:
            raise first_error(errors) from None
        await self._renumber()

    async def _accept(
        self, item: ResolvedItem, group: asyncio.TaskGroup, numbered: list[tuple[int, TrackJob]]
    ) -> None:
        self._sink.emit(
            ItemResolved(self._request_id, item.ref, item.title, len(item.jobs) + len(item.failed))
        )
        for outcome in item.failed:
            group.create_task(self._resolve_failed(next(self._order), outcome))
        for job in item.jobs:
            index = next(self._order)
            try:
                targets = await self._planned_targets(job, assign_sequence=False)
            except ServiceError, OSError:
                # _track records planning failures as outcomes.
                targets = ()
            if any(target.numbered for target in targets):
                numbered.append((index, job))
            elif targets:
                group.create_task(self._track_at(targets[0].path, index, job))
            else:
                group.create_task(self._track(index, job))

    async def _resolve_failed(self, index: int, outcome: TrackOutcome) -> None:
        source = layout_source(outcome.source)
        if (
            outcome.ref.kind is ItemKind.TRACK
            and outcome.ref.service is Service.TIDAL
            and source in DIRECT_SOURCES
            and not self._options.force
        ):
            try:
                matches = await self._local.local_direct(outcome.ref.id, source)
            except (StorageError, OSError) as exc:
                matches = ()
                outcome = replace(
                    outcome,
                    warnings=(*outcome.warnings, f"Cannot check local placement: {exc}"),
                )
            if matches:
                outcome = replace(
                    outcome,
                    status=OutcomeStatus.SKIPPED,
                    path=matches[0],
                    extra_paths=matches[1:],
                    reason="already downloaded",
                    error_kind=None,
                )
        self._finish(index, outcome)

    async def _track_at(self, path: Path, index: int, job: TrackJob) -> None:
        # Taken before a download slot. The suffix is ignored because it depends on the quality.
        async with self._path_locks.setdefault(path.with_suffix(""), asyncio.Lock()):
            await self._track(index, job)

    async def _track(self, index: int, job: TrackJob) -> None:
        async with self._limit:
            self._sink.emit(TrackStarted(self._request_id, job.ref, job.track.title))
            try:
                outcome = await self._process(job)
            except FATAL_ERRORS:
                raise
            except Exception as error:  # noqa: BLE001
                outcome = failed_outcome(job.ref, job.track.title, error, job.source or job.ref)
        outcome = replace(outcome, warnings=job.warnings + outcome.warnings)
        self._finish(index, outcome)

    def _finish(self, index: int, outcome: TrackOutcome) -> None:
        self._outcomes[index] = outcome
        self._sink.emit(TrackFinished(self._request_id, outcome))

    async def _target(
        self,
        job: TrackJob,
        quality: Quality,
        media_format: tuple[str, str],
        *,
        converted: bool = False,
        assign_sequence: bool = True,
    ) -> Target:
        extension, codec = media_format
        layout = self._options.layout
        profile = (
            conversion_profile(self._options.conversion)
            if converted and self._options.conversion
            else None
        )
        role = MediaRole.CONVERTED if converted else MediaRole.ORIGINAL
        source = layout_source(job.source)
        if layout.enabled:
            placement = TrackPlacement(
                job.track,
                job.album,
                quality,
                job.album.quality,
                ", ".join(job.credits.composers) if job.credits else None,
                job.playlist,
            )
            root = self._root
            naming = self._options.naming
            stem, numbered = layout_path(
                root, placement, naming, layout, source=source, extension=extension, codec=codec
            )
            if not (await self._ports.library.resolve_path(stem.parent)).is_relative_to(root):
                raise InvalidInputError(f"Output directory escapes download root: {stem.parent}")
            if numbered and assign_sequence:
                stem, _ = layout_path(
                    root,
                    placement,
                    naming,
                    layout,
                    source=source,
                    extension=extension,
                    codec=codec,
                    sequence=await self._local.sequence(stem.parent, job),
                )
            path = stem.with_name(f"{stem.name}.{extension}")
        else:
            path, numbered = await self._ports.library.absolute_path(job.path(extension)), False
        return Target(path, path.name, codec, role, numbered, profile)

    async def _locate(self, target: Target, job: TrackJob, quality: Quality) -> tuple[Target, bool]:
        candidates = await self._local.candidates(target, job)
        for existing, identity in candidates:
            if self._local.matches_profile(target, identity, quality):
                return replace(target, path=existing), True
        if self._options.force:
            for existing, _ in candidates:
                if existing.name.casefold() == target.path.name.casefold():
                    return replace(target, path=existing), True
        return await self._available(target), False

    async def _targets(
        self,
        job: TrackJob,
        quality: Quality,
        extension: str,
        codec: str,
        *,
        assign_sequence: bool = True,
    ) -> tuple[Target, ...]:
        original = await self._target(
            job, quality, (extension, codec), assign_sequence=assign_sequence
        )
        conversion = self._options.conversion
        if conversion is None:
            return (original,)
        final = await self._target(
            job,
            quality,
            (conversion.codec.extension, conversion.codec.value.lower()),
            converted=True,
            assign_sequence=assign_sequence,
        )
        if conversion.mode is ConversionMode.REPLACE:
            return (final,)
        if original.path == final.path:
            path = conversion_target(original.path, conversion)
            final = replace(final, path=path, nominal=path.name)
        return original, final

    def _planned_quality(self, job: TrackJob) -> Quality:
        return job.quality if self._options.strict_quality else (job.planned_quality or job.quality)

    async def _planned_targets(
        self, job: TrackJob, *, assign_sequence: bool = True
    ) -> tuple[Target, ...]:
        quality = self._planned_quality(job)
        extension, codec = quality_format(quality)
        return await self._targets(job, quality, extension, codec, assign_sequence=assign_sequence)

    async def _process(self, job: TrackJob) -> TrackOutcome:
        planned = self._planned_quality(job)
        if self._options.dry_run:
            async with self._planning_lock:
                predicted = await self._planned_targets(job)
                paths = [await self._plan(job, target, planned) for target in predicted]
            status = (
                OutcomeStatus.SKIPPED if all(found for _, found in paths) else OutcomeStatus.PLANNED
            )
            result = self._outcome(job, status, tuple(target.path for target, _ in paths), planned)
            warnings = tuple(
                [
                    f"Pending file recovery in {path}"
                    for path in sorted({target.path.parent for target in predicted})
                    if await self._ports.library.recovery_pending(path)
                ]
            )
            return replace(result, warnings=warnings)

        predicted = await self._planned_targets(job)
        await self._recover_targets(job, predicted)
        predicted = await self._planned_targets(job)
        if not self._options.force:
            if existing := await self._existing(job, predicted, planned):
                return existing
            local = await self._conversion_source(job)
            if local is not None:
                source, stream = local
                targets = await self._targets(
                    job, stream.quality, stream.extension, _codec(stream.codec)
                )
                return await self._deliver(job, stream, targets, source=source)
        stream = await self._stream(job)
        targets = await self._targets(job, stream.quality, stream.extension, _codec(stream.codec))
        return await self._deliver(job, stream, targets)

    async def _existing(
        self, job: TrackJob, targets: tuple[Target, ...], quality: Quality
    ) -> TrackOutcome | None:
        """Return a skipped outcome when every output is on disk."""
        found = await self._local.ready(job, targets, quality, self._blocked)
        paths = tuple(path for path in found if path is not None)
        if len(paths) != len(targets):
            return None
        return self._outcome(job, OutcomeStatus.SKIPPED, paths, quality)

    async def _recover(self, directory: Path) -> None:
        try:
            await self._ports.library.recover(directory)
        finally:
            self._local.invalidate(directory)

    async def _recover_targets(self, job: TrackJob, targets: tuple[Target, ...]) -> None:
        for directory in sorted(
            {await self._ports.library.resolve_path(target.path.parent) for target in targets}
        ):
            try:
                if await self._ports.library.recovery_pending(directory):
                    async with self._ports.library.lock_folder(directory, self._root):
                        await self._recover(directory)
                        if await self._ports.library.numbering_pending(directory):
                            self._numbered.setdefault(directory, job.source or job.ref)
                        else:
                            await self._ports.library.clear_numbering(directory)
            except (StorageError, OSError) as exc:
                self._blocked[directory] = exc

    async def _conversion_source(self, job: TrackJob) -> tuple[Path, StreamInfo] | None:
        if self._options.conversion is None:
            return None
        qualities = (job.quality,) if self._options.strict_quality else job.quality.fallbacks()
        for quality in qualities:
            extension, codec = quality_format(quality)
            original = await self._target(job, quality, (extension, codec))
            await self._recover_targets(job, (original,))
            [path] = await self._local.ready(job, (original,), quality, self._blocked)
            if path is not None and (identity := await self._local.identity(path)) is not None:
                return path, StreamInfo(
                    (),
                    codec,
                    extension,
                    identity.quality,
                    bit_depth=identity.bit_depth,
                    sample_rate=identity.sample_rate,
                )
        return None

    async def _plan(self, job: TrackJob, target: Target, quality: Quality) -> tuple[Target, bool]:
        target, matched = await self._locate(target, job, quality)
        if not matched or self._options.force:
            self._local.plan(target.path, await self._media_identity(job, target, quality))
            if target.numbered and job.album.type is AlbumType.SINGLE and not matched:
                self._numbered.setdefault(target.path.parent, job.source or job.ref)
        return target, matched and not self._options.force

    @staticmethod
    def _outcome(
        job: TrackJob, status: OutcomeStatus, paths: tuple[Path, ...], quality: Quality
    ) -> TrackOutcome:
        return TrackOutcome(
            job.ref,
            job.track.title,
            status,
            path=paths[0] if paths else None,
            extra_paths=paths[1:],
            source=job.source,
            quality=quality,
            reason="already downloaded" if status is OutcomeStatus.SKIPPED else None,
        )

    async def _media_identity(
        self, job: TrackJob, target: Target, quality: Quality, stream: StreamInfo | None = None
    ) -> MediaIdentity:
        return MediaIdentity(
            job.track.id,
            job.album.id,
            job.album.type,
            job.album.release_date,
            layout_source(job.source),
            self._ports.clock.now(),
            quality,
            target.role,
            target.numbered,
            codec=target.codec,
            profile=target.profile,
            placement=target.nominal,
            layout_key=self._local.layout_key,
            relative_placement=str(
                (
                    (await self._ports.library.resolve_path(target.path.parent)) / target.nominal
                ).relative_to(self._root)
            ),
            bit_depth=stream.bit_depth if stream and target.role == MediaRole.ORIGINAL else None,
            sample_rate=stream.sample_rate
            if stream and target.role == MediaRole.ORIGINAL
            else None,
            isrc=job.track.isrc,
        )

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
        qualities = (job.quality,) if self._options.strict_quality else job.quality.fallbacks()
        for quality in qualities:
            try:
                stream = await self._ports.streams.get_stream(job.track.id, quality)
                if self._options.strict_quality and stream.quality is not quality:
                    raise NotStreamableError(f"Exact quality {quality.value} is unavailable")
                return stream
            except NotStreamableError as error:
                all_not_ready = all_not_ready and isinstance(error, AssetNotReadyError)
                reason = str(error) or reason
        if all_not_ready and job.track.streamable and not self._options.strict_quality:
            raise PlaybackDeniedError(PLAYBACK_DENIED)
        raise NotStreamableError(reason)

    async def _deliver(
        self,
        job: TrackJob,
        stream: StreamInfo,
        targets: tuple[Target, ...],
        *,
        source: Path | None = None,
    ) -> TrackOutcome:
        if not self._options.force:
            await self._recover_targets(job, targets)
            if existing := await self._existing(job, targets, stream.quality):
                return existing
        return await self._write_missing(job, stream, targets, source)

    async def _write_missing(
        self, job: TrackJob, stream: StreamInfo, targets: tuple[Target, ...], source: Path | None
    ) -> TrackOutcome:
        flags = self._options.metadata
        cover, warnings = await self._embedded_cover(job)
        tags = TrackTags(
            job,
            stream,
            cover=cover,
            lyrics=await self._lyrics(job),
            credits=job.credits if flags.credits else None,
            replaygain=flags.replaygain,
            exclude_tags=frozenset(flags.exclude_tags),
        )
        paths: list[Path] = []
        wrote = False
        failures: list[BaseException] = []
        for target in targets:
            try:
                path, published = await self._process_target(target, tags, source)
            except FATAL_ERRORS:
                raise
            except (ServiceError, OSError) as exc:
                failures.append(exc)
                continue
            paths.append(path)
            wrote |= published
            if target.role == MediaRole.ORIGINAL:
                source = path
        if wrote and paths:
            cover_warning = await self._save_cover(job, paths[0])
            if cover_warning is not None:
                warnings += (cover_warning,)
        status = OutcomeStatus.DOWNLOADED if wrote else OutcomeStatus.SKIPPED
        result = self._outcome(job, status, tuple(paths), stream.quality)
        if failures:
            return replace(
                result,
                status=OutcomeStatus.FAILED,
                reason="; ".join(map(str, failures)),
                error_kind=error_kind(failures[0]),
                warnings=warnings,
            )
        return replace(result, warnings=warnings)

    async def _process_target(
        self, target: Target, tags: TrackTags, source: Path | None
    ) -> tuple[Path, bool]:
        async with self._locked(target, source):
            staging = await self._stage(target, tags, source)
            if isinstance(staging, Path):
                return staging, False
            if staging.target.numbered:
                return await self._store_numbered(staging), True

        part = self._temporary(staging.target.path)
        try:
            await self._fill(staging, part)
            async with self._locked(target, staging.source):
                located = await self._relocate(staging)
                if isinstance(located, Path):
                    return located, False
                await self._publish(part, located.path, staging.expected)
        finally:
            await self._ports.library.remove(part)
        return located.path, True

    @asynccontextmanager
    async def _locked(self, target: Target, source: Path | None) -> AsyncIterator[None]:
        """Lock the folders of the output and its conversion source, and recover the first."""
        directory = await self._ports.library.resolve_path(target.path.parent)
        if directory in self._blocked:
            raise StorageError(str(self._blocked[directory]))
        folders = {directory}
        if source is not None and target.role == MediaRole.CONVERTED:
            folders.add(await self._ports.library.resolve_path(source.parent))
        async with AsyncExitStack() as stack:
            for folder in sorted(folders):
                await stack.enter_async_context(self._ports.library.lock_folder(folder, self._root))
            await self._recover(directory)
            yield

    async def _stage(self, target: Target, tags: TrackTags, source: Path | None) -> Path | _Staging:
        """Return the existing output, or choose the file to write; the folder is locked."""
        job, stream = tags.job, tags.stream
        targets = await self._targets(job, stream.quality, stream.extension, _codec(stream.codec))
        target = next(item for item in targets if item.role == target.role)
        if not self._options.force:
            [ready] = await self._local.ready(job, (target,), stream.quality, self._blocked)
            if ready is not None:
                return ready
        if not stream.urls and target.role == MediaRole.ORIGINAL:
            raise MediaError(f"Local conversion source changed: {source}")

        located, expected = await self._choose(target, job, stream.quality)
        await self._ports.library.ensure_publish_supported(
            located.path.parent, replacement=expected is not None
        )
        tags = replace(
            tags, identity=await self._media_identity(job, located, stream.quality, stream)
        )
        if located.role == MediaRole.ORIGINAL:
            return _Staging(located, tags, expected)
        source, source_identity = await self._conversion_input(job, stream, source)
        return _Staging(located, tags, expected, source, source_identity)

    async def _choose(
        self, target: Target, job: TrackJob, quality: Quality
    ) -> tuple[Target, numbering.FileIdentity | None]:
        """Choose a free name, or a file to replace and its fingerprint."""
        located, owned = await self._locate(target, job, quality)
        if owned and not self._options.force:
            located = await self._available(located, first=2)
            owned = False
        expected = await self._ports.library.file_identity(located.path) if owned else None
        if owned:
            identity = await self._local.identity(located.path)
            if (
                expected is None
                or identity is None
                or identity.track_id != job.track.id
                or identity.role != located.role
                or not self._local.matches_placement(located.path, identity)
                or await self._ports.library.file_identity(located.path) != expected
            ):
                raise StorageError(f"Replacement target changed: {located.path}")
        return located, expected

    async def _conversion_input(
        self, job: TrackJob, stream: StreamInfo, source: Path | None
    ) -> tuple[Path | None, numbering.FileIdentity | None]:
        """Return the local file to convert and its fingerprint; None means to fetch the audio."""
        if source is None and not self._options.force:
            original = await self._target(
                job, stream.quality, (stream.extension, _codec(stream.codec))
            )
            [source] = await self._local.ready(job, (original,), stream.quality, self._blocked)
        if source is None:
            return None, None
        identity = await self._ports.library.file_identity(source)
        if identity is None:
            raise MediaError(f"Local conversion source changed: {source}")
        return source, identity

    async def _fill(self, staging: _Staging, part: Path) -> None:
        if staging.target.role == MediaRole.ORIGINAL:
            await self._fetch(staging.tags.job, staging.tags.stream, part, staging.tags)
        else:
            await self._convert_part(staging.tags, part, staging.source)

    async def _relocate(self, staging: _Staging) -> Path | Target:
        """Check the chosen output again after the folder was unlocked.

        The ownership tag holds the nominal name, so another free name keeps it valid.
        """
        target, job, stream = staging.target, staging.tags.job, staging.tags.stream
        if staging.expected is None:
            nominal = replace(target, path=target.path.with_name(target.nominal))

            # Also with `force`: a matching file here was published during this download.
            [ready] = await self._local.ready(job, (nominal,), stream.quality, self._blocked)

            if ready is not None:
                return ready
        if (
            staging.source is not None
            and await self._ports.library.file_identity(staging.source) != staging.source_identity
        ):
            raise MediaError(f"Local conversion source changed: {staging.source}")
        if staging.expected is not None:
            return target
        taken = await self._local.folder_entries(target.path.parent)
        if target.path.name.casefold() in taken:
            return await self._available(target, first=2)
        return target

    async def _store_numbered(self, staging: _Staging) -> Path:
        """Write a numbered output without releasing the lock, because its tag holds the number."""
        located, job = staging.target, staging.tags.job
        owned = staging.expected is not None
        part = self._temporary(located.path)
        try:
            await self._fill(staging, part)
            if self._uses_chronology(job, located) and not owned:
                await self._ports.library.mark_numbering(located.path, part)
            await self._publish(part, located.path, staging.expected)
        finally:
            await self._ports.library.remove(part)
        if job.album.type is AlbumType.SINGLE and not owned:
            self._numbered.setdefault(located.path.parent, job.source or job.ref)
        return located.path

    async def _publish(
        self, part: Path, path: Path, expected: numbering.FileIdentity | None = None
    ) -> None:
        directory = await self._ports.library.resolve_path(path.parent)
        try:
            await self._ports.library.publish(part, path, expected)
        finally:
            self._local.invalidate(directory)

    async def _convert_part(self, tags: TrackTags, part: Path, source: Path | None) -> None:
        job, stream = tags.job, tags.stream
        conversion = self._options.conversion
        if conversion is None:
            raise MediaError("No conversion profile for the output")
        temporary = None
        try:
            if source is None:
                temporary = self._temporary(part.with_suffix(f".{stream.extension}"))
                await self._fetch(job, stream, temporary, None)
                source = temporary
            await self._ports.transcoder.convert(source, part, conversion)
            await self._tag_verify(job, part, tags)
        finally:
            if temporary is not None:
                await self._ports.library.remove(temporary)

    def _uses_chronology(self, job: TrackJob, target: Target) -> bool:
        return (
            self._options.layout.singles_numbering is SinglesNumbering.CHRONOLOGICAL
            and target.numbered
            and job.album.type is AlbumType.SINGLE
        )

    async def _available(self, target: Target, first: int = 1) -> Target:
        nominal = target.path.with_name(target.nominal)
        taken = await self._local.folder_entries(nominal.parent)
        number = first
        candidate = nominal if first == 1 else nominal.with_stem(f"{nominal.stem} ({number})")
        while candidate.name.casefold() in taken:
            number += 1
            candidate = nominal.with_stem(f"{nominal.stem} ({number})")
        return replace(target, path=candidate)

    _TEMPORARY_PREFIX: Final = ".uyerip-part-"

    @staticmethod
    def _temporary(path: Path) -> Path:
        return path.with_name(f"{_Run._TEMPORARY_PREFIX}{uuid4().hex}{path.suffix}")

    async def _tag_verify(self, job: TrackJob, part: Path, tags: TrackTags) -> None:
        await self._ports.run_blocking(self._ports.tagger.write, part, tags)
        await self._ports.transcoder.verify(part, job.track.duration or None)

    async def _fetch(
        self, job: TrackJob, stream: StreamInfo, part: Path, tags: TrackTags | None
    ) -> None:
        for attempt in range(self._options.verification_retries + 1):
            try:
                await self._ports.fetcher.fetch(stream, part, self._progress(job))
                if tags is None:
                    await self._ports.transcoder.verify(part, job.track.duration or None)
                else:
                    await self._tag_verify(job, part, tags)
            except MediaError:
                await self._ports.library.remove(part)
                if attempt >= self._options.verification_retries:
                    raise
                replacement = await self._ports.streams.get_stream(job.track.id, stream.quality)
                if (
                    replacement.extension != stream.extension
                    or replacement.quality is not stream.quality
                    or _codec(replacement.codec) != _codec(stream.codec)
                ):
                    raise MediaError(
                        "The replacement stream differs from the requested format"
                    ) from None
                stream = replacement
            else:
                return

    async def _verified_renames(self, directory: Path) -> dict[Path, Path]:
        verified: set[Path] = set()
        unreadable: set[Path] = set()

        while True:
            moves = await self._numbering_moves(directory, unreadable=unreadable)
            pending = moves.keys() - verified
            if not pending:
                return moves
            for path in pending:
                try:
                    await self._local.verify(path)
                except MediaError, OSError:
                    unreadable.add(path)
                else:
                    verified.add(path)

    async def _numbering_moves(
        self, directory: Path, unreadable: set[Path] | None = None
    ) -> dict[Path, Path]:
        paths = await self._local.entries(directory)
        identities = {
            path: await self._local.identity(path)
            for _, path in numbering.numbered_paths(paths)
            if unreadable is None or path not in unreadable
        }
        return numbering.renames(paths, identities.get)

    async def _renumber(self) -> None:
        if self._options.layout.singles_numbering is not SinglesNumbering.CHRONOLOGICAL:
            return
        for directory, ref in sorted(self._numbered.items()):
            if self._options.dry_run:
                self.moves.update(await self._numbering_moves(directory))
                continue
            try:
                async with self._ports.library.lock_folder(directory, self._root):
                    await self._recover(directory)
                    moves = await self._verified_renames(directory)
                    try:
                        await self._ports.library.apply_renames(directory, moves)
                    finally:
                        self._local.invalidate(directory)
                    self.moves.update(moves)
                    await self._ports.library.clear_numbering(directory)
            except (StorageError, OSError) as exc:
                index = next(self._order)
                self._finish(
                    index,
                    TrackOutcome(
                        ref,
                        directory.name,
                        OutcomeStatus.FAILED,
                        reason=str(exc),
                        error_kind=error_kind(exc),
                    ),
                )

    async def _lyrics(self, job: TrackJob) -> Lyrics | None:
        if not self._options.metadata.embed_lyrics:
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

    def _progress(self, job: TrackJob) -> ByteProgress:
        last = -PROGRESS_STEP_BYTES

        def report(received: int, total: int | None) -> None:
            nonlocal last
            if received - last < PROGRESS_STEP_BYTES and received != total:
                return
            last = received
            self._sink.emit(TrackProgress(self._request_id, job.ref, received, total))

        return report

    async def _save_cover(self, job: TrackJob, audio: Path) -> str | None:
        artwork = self._options.artwork
        layout = self._options.layout
        naming = self._options.naming
        if (
            not artwork.save
            or job.cover_id is None
            or layout.track is not None
            or layout.rules
            or naming.album_folder != NamingOptions().album_folder
            or job.album.type is AlbumType.SINGLE
            or layout_source(job.source) in DIRECT_SOURCES
        ):
            return None
        directory = cover_directory(replace(job, directory=audio.parent), naming)
        if directory is None or directory in self._cover_dirs:
            return None
        path = directory / artwork.file_name
        invalid = None
        if path.suffix.lower() not in {".jpg", ".jpeg"}:
            invalid = "the cover name must have a JPEG extension"
        elif not (await self._ports.library.resolve_path(directory)).is_relative_to(self._root):
            invalid = "the cover directory escapes the download root"
        if invalid is not None:
            return f"Cover not saved: {invalid}"
        async with self._cover_locks.setdefault(directory, asyncio.Lock()):
            if directory in self._cover_dirs:
                return None
            return await self._publish_cover(job.cover_id, path)

    async def _publish_cover(self, cover_id: str, path: Path) -> str | None:
        directory = path.parent
        size_px = self._options.artwork.save_px
        if await self._ports.library.file_identity(path) is not None:
            if self._options.force:
                return self._cover_warning(directory, f"{path} already exists")
            return None
        part = self._temporary(path)
        try:
            data = await self._cover(cover_id, size_px)
            await self._ports.run_blocking(self._ports.save_cover, data, part)
            await self._publish(part, path)
            self._cover_dirs.add(directory)
        except (ServiceError, OSError) as error:
            self._covers.discard_failed(f"{cover_id}:{size_px}")
            return self._cover_warning(directory, str(error))
        finally:
            await self._ports.library.remove(part)
        return None

    def _cover_warning(self, directory: Path, reason: str) -> str | None:
        key = (directory, reason)
        if key in self._cover_warnings:
            return None
        self._cover_warnings.add(key)
        return f"Cover not saved: {reason}"
