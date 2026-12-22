import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Final

from uyerip.services.concurrency import TaskCache
from uyerip.services.errors import ServiceError
from uyerip.services.jobs import DownloadOptions
from uyerip.services.models import AlbumType, TrackJob
from uyerip.services.naming import (
    DIRECT_SOURCES,
    NamingOptions,
    layout_source,
    temporary_path,
    uses_disc_directory,
)
from uyerip.services.ports import ArtworkSource, BlockingRunner, LibraryStore

COVER_CACHE_SIZE: Final = 32


def cover_directory(job: TrackJob, naming: NamingOptions) -> Path | None:
    """Album folder that gets `cover.jpg`; None for playlist folders and loose singles."""
    if job.playlist is not None and job.playlist.shapes_tags:
        return None
    if job.album.type is AlbumType.SINGLE and not naming.singles_in_album_folder:
        return None
    return job.directory.parent if uses_disc_directory(job.album, naming) else job.directory


@dataclass(frozen=True, slots=True)
class CoverPorts:
    """Adapters and operations used for cover art.

    `publish(part, path)` moves a staged file into the library.
    """

    artwork: ArtworkSource
    library: LibraryStore
    run_blocking: BlockingRunner
    save_cover: Callable[[bytes, Path], None]
    publish: Callable[[Path, Path], Awaitable[None]]


class Covers:
    """Fetch, cache, embed and save the cover art of one download run."""

    def __init__(self, ports: CoverPorts, options: DownloadOptions, root: Path) -> None:
        self._ports = ports
        self._options = options
        self._root = root
        self._cache: TaskCache[bytes] = TaskCache(max_done=COVER_CACHE_SIZE)
        self._saved: set[Path] = set()
        self._locks: dict[Path, asyncio.Lock] = {}
        self._warnings: set[tuple[Path, str]] = set()

    def close(self) -> None:
        """Cancel cover fetches that are still running."""
        self._cache.close()

    async def embedded(self, job: TrackJob) -> tuple[bytes | None, tuple[str, ...]]:
        """Return the cover to embed, if any, and warnings."""
        artwork = self._options.artwork
        if not artwork.embed or job.cover_id is None:
            return None, ()
        try:
            return await self._fetch(job.cover_id, artwork.embed_px), ()
        except (ServiceError, OSError) as error:
            return None, (f"Cover not embedded: {error}",)

    async def save(self, job: TrackJob, audio: Path) -> str | None:
        """Save the cover file of the release folder of `audio`; return a warning on failure."""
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
        if directory is None or directory in self._saved:
            return None
        path = directory / artwork.file_name
        invalid = None
        if path.suffix.lower() not in {".jpg", ".jpeg"}:
            invalid = "the cover name must have a JPEG extension"
        elif not (await self._ports.library.resolve_path(directory)).is_relative_to(self._root):
            invalid = "the cover directory escapes the download root"
        if invalid is not None:
            return f"Cover not saved: {invalid}"
        async with self._locks.setdefault(directory, asyncio.Lock()):
            if directory in self._saved:
                return None
            return await self._write(job.cover_id, path)

    async def _fetch(self, cover_id: str, size_px: int) -> bytes:
        return await self._cache.get(
            f"{cover_id}:{size_px}", lambda: self._ports.artwork.get_cover(cover_id, size_px)
        )

    async def _write(self, cover_id: str, path: Path) -> str | None:
        directory = path.parent
        size_px = self._options.artwork.save_px
        if await self._ports.library.file_identity(path) is not None:
            if self._options.force:
                return self._warning(directory, f"{path} already exists")
            return None
        part = temporary_path(path)
        try:
            data = await self._fetch(cover_id, size_px)
            await self._ports.run_blocking(self._ports.save_cover, data, part)
            await self._ports.publish(part, path)
            self._saved.add(directory)
        except (ServiceError, OSError) as error:
            self._cache.discard_failed(f"{cover_id}:{size_px}")
            return self._warning(directory, str(error))
        finally:
            await self._ports.library.remove(part)
        return None

    def _warning(self, directory: Path, reason: str) -> str | None:
        key = (directory, reason)
        if key in self._warnings:
            return None
        self._warnings.add(key)
        return f"Cover not saved: {reason}"
