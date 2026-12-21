import asyncio
import itertools
import os
import re
from collections.abc import Callable
from contextlib import AsyncExitStack
from dataclasses import dataclass, replace
from datetime import date
from pathlib import Path
from typing import Final
from uuid import uuid4

from uyerip.services import library
from uyerip.services.concurrency import TaskCache, first_error, until_cancelled
from uyerip.services.errors import (
    LOGIN_HINT,
    AssetNotReadyError,
    AuthRequiredError,
    DownloadIncompleteError,
    JournalError,
    MediaError,
    NotStreamableError,
    PlaybackDeniedError,
    RunCancelledError,
    ServiceError,
    StorageError,
    ToolMissingError,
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
from uyerip.services.models import (
    AlbumType,
    ItemKind,
    Lyrics,
    MediaIdentity,
    OutcomeStatus,
    Quality,
    RunReport,
    StreamInfo,
    TrackJob,
    TrackOutcome,
    TrackTags,
)
from uyerip.services.naming import (
    NamingOptions,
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
    ProgressSink,
    StreamProvider,
    Tagger,
    Transcoder,
)
from uyerip.services.resolve import ITEM_ERRORS, ResolvedItem, Resolver, failed_outcome

PART_MARK: Final = ".part"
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
    """Adapters used to download, verify, identify and publish audio."""

    catalog: Catalog
    streams: StreamProvider
    fetcher: AudioFetcher
    artwork: ArtworkSource
    tagger: Tagger
    transcoder: Transcoder
    clock: Clock
    save_cover: Callable[[bytes, Path], None]
    read_identity: library.IdentityReader
    run_blocking: BlockingRunner = asyncio.to_thread


@dataclass(frozen=True, slots=True)
class _Target:
    path: Path
    nominal: str
    codec: str
    role: str
    numbered: bool
    profile: str | None = None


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
    """Resolve and download a request, isolating track-level errors."""
    if not request.options.dry_run and not ports.transcoder.available():
        raise ToolMissingError("ffmpeg is required to verify downloads but was not found")
    run = _Run(request, ports, sink)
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


def _profile(options: ConversionOptions) -> str:
    if options.mp3_vbr_quality is not None:
        return f"v:{options.mp3_vbr_quality}"
    return f"c:{options.lossy_bitrate}"


class _Run:
    def __init__(self, request: DownloadRequest, ports: DownloadPorts, sink: ProgressSink) -> None:
        self._request_id = request.request_id
        self._refs = request.refs
        self._options = request.options
        self._root = (request.options.output_dir or Path.cwd()).resolve()
        self._ports = ports
        self._sink = sink
        self._resolver = Resolver(ports.catalog, request.options)
        self._limit = asyncio.Semaphore(request.options.max_concurrent)
        self._order = itertools.count()
        self._outcomes: dict[int, TrackOutcome] = {}
        self._covers: TaskCache[bytes] = TaskCache(max_done=COVER_CACHE_SIZE)
        self._cover_dirs: set[Path] = set()
        self._numbered: set[Path] = set()
        self._planned_files: dict[Path, MediaIdentity] = {}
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
                    self._accept(item, group, numbered)
                for index, job in sorted(
                    numbered, key=lambda pair: pair[1].album.release_date or date.max
                ):
                    await self._track(index, job)
        except BaseExceptionGroup as errors:
            raise first_error(errors) from None
        await self._renumber()

    def _accept(
        self, item: ResolvedItem, group: asyncio.TaskGroup, numbered: list[tuple[int, TrackJob]]
    ) -> None:
        self._sink.emit(
            ItemResolved(self._request_id, item.ref, item.title, len(item.jobs) + len(item.failed))
        )
        for outcome in item.failed:
            group.create_task(self._resolve_failed(next(self._order), outcome))
        for job in item.jobs:
            index = next(self._order)
            layout = self._options.layout
            if layout.enabled and (
                job.album.type is AlbumType.SINGLE
                or "{sequence" in (layout.track or "")
                or any("{sequence" in rule.track for rule in layout.rules)
            ):
                numbered.append((index, job))
            else:
                group.create_task(self._track(index, job))

    async def _resolve_failed(self, index: int, outcome: TrackOutcome) -> None:
        layout = self._options.layout
        if (
            outcome.ref.kind is ItemKind.TRACK
            and not self._options.force
            and layout.enabled
            and layout.track is None
            and not layout.rules
        ):
            matches = await self._local_direct(outcome.ref.id)
            if matches:
                primary = matches[0]
                outcome = replace(
                    outcome,
                    status=OutcomeStatus.SKIPPED,
                    path=primary,
                    extra_paths=matches[1:],
                    reason="already downloaded",
                )
        self._finish(index, outcome)

    async def _local_direct(self, track_id: str) -> tuple[Path, ...]:
        conversion = self._options.conversion
        roles = (
            ("original",)
            if conversion is None
            else (
                ("original", "converted")
                if conversion.mode is ConversionMode.COPY
                else ("converted",)
            )
        )
        paths = []
        for role in roles:
            for path in library.entries(self._root):
                identity = self._identity(path)
                if (
                    identity is None
                    or identity.track_id != track_id
                    or identity.role != role
                    or identity.source not in {"track", "favorites:tracks"}
                    or not self._matches_placement(path, identity)
                    or (
                        self._options.strict_quality
                        and identity.quality is not self._options.quality
                    )
                    or (
                        role == "original"
                        and self._options.require_flac
                        and identity.codec != "flac"
                    )
                    or (
                        role == "converted"
                        and conversion is not None
                        and identity.profile != _profile(conversion)
                    )
                ):
                    continue
                try:
                    if not self._options.dry_run:
                        await self._ports.transcoder.verify(path)
                except MediaError, OSError:
                    continue
                paths.append(path)
                break
            else:
                return ()
        return tuple(paths)

    async def _track(self, index: int, job: TrackJob) -> None:
        async with self._limit:
            self._sink.emit(TrackStarted(self._request_id, job.ref, job.track.title))
            try:
                outcome = await self._process(job)
            except FATAL_ERRORS:
                raise
            except Exception as error:  # noqa: BLE001
                outcome = failed_outcome(job.ref, job.track.title, error, job.source or job.ref)
        self._finish(index, outcome)

    def _finish(self, index: int, outcome: TrackOutcome) -> None:
        self._outcomes[index] = outcome
        self._sink.emit(TrackFinished(self._request_id, outcome))

    def _identity(self, path: Path) -> MediaIdentity | None:
        if path.is_symlink():
            return None
        return self._planned_files.get(path) or self._ports.read_identity(path)

    def _sequence(self, directory: Path, job: TrackJob) -> int:
        current = [*library.numbered_paths(directory)]
        current.extend(
            (int(match[0]), path)
            for path in self._planned_files
            if path.parent == directory and (match := library.NUMBER.match(path.name)) is not None
        )
        for number, path in current:
            identity = self._identity(path)
            if identity is not None and identity.numbered and identity.track_id == job.track.id:
                return number
        return max((number for number, _ in current), default=0) + 1

    def _target(
        self,
        job: TrackJob,
        quality: Quality,
        extension: str,
        codec: str,
        *,
        converted: bool = False,
    ) -> _Target:
        layout = self._options.layout
        profile = (
            _profile(self._options.conversion) if converted and self._options.conversion else None
        )
        role = "converted" if converted else "original"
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
            if numbered:
                stem, _ = layout_path(
                    root,
                    placement,
                    naming,
                    layout,
                    source=source,
                    extension=extension,
                    codec=codec,
                    sequence=self._sequence(stem.parent, job),
                )
            path = stem.with_name(f"{stem.name}.{extension}")
        else:
            path, numbered = job.path(extension).absolute(), False
        return _Target(path, path.name, codec, role, numbered, profile)

    @staticmethod
    def _matches_placement(path: Path, identity: MediaIdentity) -> bool:
        if identity.placement is None:
            return False
        nominal = identity.placement
        current = path.name
        if identity.numbered:
            nominal = nominal.lstrip("0123456789")
            current = current.lstrip("0123456789")
        base = Path(nominal)
        pattern = rf"{re.escape(base.stem)}(?: \([0-9]+\))?{re.escape(base.suffix)}"
        return re.fullmatch(pattern, current, flags=re.IGNORECASE) is not None

    def _candidates(self, target: _Target, job: TrackJob) -> tuple[tuple[Path, MediaIdentity], ...]:
        pattern = re.compile(
            rf"{re.escape(target.path.stem)}(?: \([0-9]+\))?{re.escape(target.path.suffix)}",
            re.IGNORECASE,
        )
        candidates = []
        for existing in self._folder_entries(target.path.parent).values():
            if pattern.fullmatch(existing.name) is None:
                continue
            identity = self._identity(existing)
            if (
                identity is not None
                and identity.track_id == job.track.id
                and identity.role == target.role
                and self._matches_placement(existing, identity)
            ):
                candidates.append((existing, identity))
        return tuple(candidates)

    def _folder_entries(self, directory: Path) -> dict[str, Path]:
        entries = {path.name.casefold(): path for path in library.entries(directory)}
        entries.update(
            {path.name.casefold(): path for path in self._planned_files if path.parent == directory}
        )
        return entries

    def _locate(self, target: _Target, job: TrackJob, quality: Quality) -> tuple[_Target, bool]:
        candidates = self._candidates(target, job)
        for existing, identity in candidates:
            if self._matches_profile(target, identity, quality):
                return replace(target, path=existing), True
        if self._options.force:
            for existing, _ in candidates:
                if existing.name.casefold() == target.path.name.casefold():
                    return replace(target, path=existing), True
        return self._available(target), False

    def _matches_profile(self, target: _Target, identity: MediaIdentity, quality: Quality) -> bool:
        return (
            identity.codec == target.codec
            and identity.profile == target.profile
            and (not self._options.strict_quality or identity.quality is quality)
        )

    def _targets(
        self, job: TrackJob, quality: Quality, extension: str, codec: str
    ) -> tuple[_Target, ...]:
        original = self._target(job, quality, extension, codec)
        conversion = self._options.conversion
        if conversion is None:
            return (original,)
        final = self._target(
            job, quality, conversion.codec.extension, conversion.codec.value.lower(), converted=True
        )
        if conversion.mode is ConversionMode.REPLACE:
            return (final,)
        if original.path == final.path:
            path = conversion_target(original.path, conversion)
            final = replace(final, path=path, nominal=path.name)
        return original, final

    async def _process(self, job: TrackJob) -> TrackOutcome:
        planned = (
            job.quality if self._options.strict_quality else (job.planned_quality or job.quality)
        )
        extension = "flac" if planned is Quality.LOSSLESS else "m4a"
        predicted = self._targets(job, planned, extension, "flac" if extension == "flac" else "aac")
        if self._options.dry_run:
            paths = tuple(self._plan(job, target, planned) for target in predicted)
            status = (
                OutcomeStatus.SKIPPED if all(found for _, found in paths) else OutcomeStatus.PLANNED
            )
            return self._outcome(job, status, tuple(target.path for target, _ in paths), planned)
        for directory in sorted({target.path.parent.resolve() for target in predicted}, key=str):
            if library.recovery_pending(directory):
                async with library.lock_folder(directory, self._root):
                    library.recover(directory)
        if not self._options.force:
            predicted = self._targets(
                job, planned, extension, "flac" if extension == "flac" else "aac"
            )
            existing = await self._ready(job, predicted, planned)
            if all(path is not None for path in existing):
                return self._outcome(
                    job, OutcomeStatus.SKIPPED, tuple(path for path in existing if path), planned
                )
        stream = await self._stream(job)
        targets = self._targets(job, stream.quality, stream.extension, _codec(stream.codec))
        async with AsyncExitStack() as stack:
            for directory in sorted({target.path.parent.resolve() for target in targets}, key=str):
                await stack.enter_async_context(library.lock_folder(directory, self._root))
                library.recover(directory)
            targets = self._targets(job, stream.quality, stream.extension, _codec(stream.codec))
            return await self._deliver(job, stream, targets)

    def _plan(self, job: TrackJob, target: _Target, quality: Quality) -> tuple[_Target, bool]:
        target, matched = self._locate(target, job, quality)
        if not matched or self._options.force:
            self._planned_files[target.path] = self._media_identity(job, target, quality)
            if target.numbered and job.album.type is AlbumType.SINGLE and not matched:
                self._numbered.add(target.path.parent)
        return target, matched and not self._options.force

    async def _ready(
        self, job: TrackJob, targets: tuple[_Target, ...], quality: Quality
    ) -> tuple[Path | None, ...]:
        ready: list[Path | None] = []
        for target in targets:
            for path, identity in self._candidates(target, job):
                if not self._matches_profile(target, identity, quality):
                    continue
                try:
                    await self._ports.transcoder.verify(path, job.track.duration or None)
                except MediaError, OSError:
                    continue
                ready.append(path)
                break
            else:
                ready.append(None)
        return tuple(ready)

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

    def _media_identity(
        self, job: TrackJob, target: _Target, quality: Quality, stream: StreamInfo | None = None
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
            bit_depth=stream.bit_depth if stream and target.role == "original" else None,
            sample_rate=stream.sample_rate if stream and target.role == "original" else None,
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
        self, job: TrackJob, stream: StreamInfo, targets: tuple[_Target, ...]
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
        ready = (
            tuple(None for _ in targets)
            if self._options.force
            else await self._ready(job, targets, stream.quality)
        )
        paths: list[Path] = []
        source: Path | None = None
        try:
            for target, existing in zip(targets, ready, strict=True):
                path = existing or await self._store(target, tags, source)
                paths.append(path)
                if target.role == "original":
                    source = path
        except FATAL_ERRORS:
            raise
        except (ServiceError, OSError) as exc:
            result = self._outcome(job, OutcomeStatus.FAILED, tuple(paths), stream.quality)
            return replace(result, reason=str(exc))
        wrote = None in ready
        if wrote and paths:
            cover_warning = await self._save_cover(job, paths[0])
            if cover_warning is not None:
                warnings += (cover_warning,)
        status = OutcomeStatus.DOWNLOADED if wrote else OutcomeStatus.SKIPPED
        result = self._outcome(job, status, tuple(paths), stream.quality)
        return replace(result, warnings=warnings)

    async def _store(self, target: _Target, tags: TrackTags, source: Path | None) -> Path:
        job, stream = tags.job, tags.stream
        located, owned = self._locate(target, job, stream.quality)
        if owned and not self._options.force:
            located = self._available(located, first=2)
            owned = False
        tags = replace(tags, identity=self._media_identity(job, located, stream.quality, stream))
        part = self._temporary(located.path)
        try:
            if located.role == "original":
                await self._fetch(job, stream, part, tags)
            else:
                await self._convert_part(tags, part, source)
            await self._ports.run_blocking(self._publish, part, located.path, owned)
        finally:
            part.unlink(missing_ok=True)
        if located.numbered and job.album.type is AlbumType.SINGLE and not owned:
            self._numbered.add(located.path.parent)
        return located.path

    async def _convert_part(self, tags: TrackTags, part: Path, source: Path | None) -> None:
        job, stream = tags.job, tags.stream
        conversion = self._options.conversion
        if conversion is None:
            raise MediaError("No conversion profile for the output")
        if source is None and not self._options.force:
            original = self._target(job, stream.quality, stream.extension, _codec(stream.codec))
            [source] = await self._ready(job, (original,), stream.quality)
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
                temporary.unlink(missing_ok=True)

    @staticmethod
    def _publish(part: Path, target: Path, owned: bool) -> None:
        with part.open("rb") as audio:
            os.fsync(audio.fileno())
        if owned:
            os.replace(part, target)
        else:
            os.link(part, target, follow_symlinks=False)

    def _available(self, target: _Target, first: int = 1) -> _Target:
        nominal = target.path.with_name(target.nominal)
        taken = self._folder_entries(nominal.parent)
        number = first
        candidate = nominal if first == 1 else nominal.with_stem(f"{nominal.stem} ({number})")
        while candidate.name.casefold() in taken:
            number += 1
            candidate = nominal.with_stem(f"{nominal.stem} ({number})")
        return replace(target, path=candidate)

    @staticmethod
    def _temporary(path: Path) -> Path:
        return path.with_name(f".uyerip-part-{uuid4().hex}{path.suffix}")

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
                await self._ports.run_blocking(part.unlink, missing_ok=True)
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

        def read(path: Path) -> MediaIdentity | None:
            return None if path in unreadable else self._identity(path)

        while True:
            moves = await self._ports.run_blocking(library.renames, directory, read)
            pending = moves.keys() - verified
            if not pending:
                return moves
            for path in pending:
                try:
                    await self._ports.transcoder.verify(path)
                except MediaError, OSError:
                    unreadable.add(path)
                else:
                    verified.add(path)

    async def _renumber(self) -> None:
        if self._options.layout.singles_numbering != "chronological":
            return
        for directory in sorted(self._numbered):
            if self._options.dry_run:
                entries = {
                    path: identity
                    for path, identity in self._planned_files.items()
                    if path.parent == directory
                }
                self.moves.update(library.renames(directory, self._identity, entries))
                continue
            try:
                async with library.lock_folder(directory, self._root):
                    library.recover(directory)
                    moves = await self._verified_renames(directory)
                    library.apply_renames(directory, moves)
                    self.moves.update(moves)
            except (StorageError, OSError) as exc:
                index = next(self._order)
                self._finish(
                    index,
                    TrackOutcome(
                        self._refs[0], directory.name, OutcomeStatus.FAILED, reason=str(exc)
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
            or layout_source(job.source) in {"track", "favorites:tracks"}
        ):
            return None
        directory = cover_directory(replace(job, directory=audio.parent), naming)
        if directory is None or directory in self._cover_dirs:
            return None
        path = directory / artwork.file_name
        invalid = None
        if path.suffix.lower() not in {".jpg", ".jpeg"}:
            invalid = "the cover name must have a JPEG extension"
        elif not directory.resolve().is_relative_to(self._root):
            invalid = "the cover directory escapes the download root"
        if invalid is not None:
            return f"Cover not saved: {invalid}"
        self._cover_dirs.add(directory)
        if library.file_identity(path) is not None:
            return f"Cover not saved: {path} already exists" if self._options.force else None
        part = self._temporary(path)
        try:
            data = await self._cover(job.cover_id, artwork.save_px)
            await self._ports.run_blocking(self._ports.save_cover, data, part)
            library.publish(part, path)
        except (ServiceError, OSError) as error:
            return f"Cover not saved: {error}"
        finally:
            part.unlink(missing_ok=True)
        return None
