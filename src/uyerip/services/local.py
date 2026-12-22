import asyncio
import json
import re
from collections.abc import Collection, Mapping
from dataclasses import asdict, dataclass, field, replace
from hashlib import sha256
from pathlib import Path
from typing import Final

from uyerip.services import numbering
from uyerip.services.errors import InvalidInputError, MediaError, StorageError
from uyerip.services.jobs import ConversionMode, ConversionOptions, DownloadOptions
from uyerip.services.models import MediaIdentity, MediaRole, Quality, TrackJob
from uyerip.services.naming import (
    DIRECT_SOURCES,
    STEM_RESERVE_BYTES,
    LayoutOptions,
    NamingOptions,
    component,
    render,
    select_template,
)
from uyerip.services.numbering import FileIdentity, strip_number
from uyerip.services.ports import LibraryStore, Transcoder

# The ` (N)` of a collision name, before the extension if there is one.
_VARIANT: Final = re.compile(r" \([0-9]+\)(?=(?:\.[^.]*)?\Z)")


@dataclass(frozen=True, slots=True)
class Target:
    """Identify an intended local audio output."""

    path: Path
    nominal: str
    codec: str
    role: MediaRole
    numbered: bool
    profile: str | None = None


def conversion_profile(options: ConversionOptions) -> str:
    """Identify the encoding profile stored in ownership tags."""
    if options.mp3_vbr_quality is not None:
        return f"v:{options.mp3_vbr_quality}"
    return f"c:{options.lossy_bitrate}"


def _layout_key(layout: LayoutOptions, naming: NamingOptions) -> str:
    values = json.dumps((asdict(layout), asdict(naming)), sort_keys=True)
    return sha256(values.encode()).hexdigest()


def _placement_pattern(stem: str, suffix: str) -> re.Pattern[str]:
    return re.compile(rf"{re.escape(stem)}(?: \([0-9]+\))?{re.escape(suffix)}", re.IGNORECASE)


def _match_key(name: str) -> str:
    """Fold a name so that names equal under `re.IGNORECASE` share a key."""
    # `casefold` alone separates the dotted and dotless I from `i`.
    return name.casefold().replace("i\u0307", "i").replace("\u0131", "i")


@dataclass(slots=True)
class _Folder:
    """Index one folder's entries and planned files by name."""

    listing: tuple[Path, ...]
    paths: dict[Path, None] = field(default_factory=dict)
    names: dict[str, Path] = field(default_factory=dict)

    # Entries under their own key and under the key without ` (N)`.
    variants: dict[str, dict[str, Path]] = field(default_factory=dict)

    def add(self, path: Path) -> None:
        if path in self.paths:
            return
        self.paths[path] = None
        name = path.name.casefold()
        self.names[name] = path
        key = _match_key(name)
        self.variants.setdefault(key, {})[name] = path

        # The check for ")" only saves the substitution for most names.
        if ")" in key and (base := _VARIANT.sub("", key)) != key:
            self.variants.setdefault(base, {})[name] = path


class LocalLibrary:
    """Inspect local media and keep the run's planned files and cached reads."""

    def __init__(
        self, store: LibraryStore, transcoder: Transcoder, options: DownloadOptions, root: Path
    ) -> None:
        self._store = store
        self._transcoder = transcoder
        self._options = options
        self._root = root
        self.layout_key = _layout_key(options.layout, options.naming)
        self._planned_files: dict[Path, dict[Path, MediaIdentity]] = {}
        self._identities: dict[tuple[Path, FileIdentity], MediaIdentity | None] = {}
        self._verified: set[tuple[Path, FileIdentity, float | None]] = set()
        self._verification_locks: dict[Path, asyncio.Lock] = {}
        self._folders: dict[Path, tuple[Path, ...]] = {}
        self._indexes: dict[Path, _Folder] = {}
        self._listing_generation = 0
        self._walked: dict[Path, tuple[Path, ...]] | None = None
        self._walk_error: StorageError | OSError | None = None
        self._dirty: set[Path] = set()
        self._walk_lock = asyncio.Lock()
        self._identity_locks: dict[Path, asyncio.Lock] = {}

    def plan(self, path: Path, identity: MediaIdentity) -> None:
        """Register a file proposed by the dry run."""
        self._planned_files.setdefault(path.parent, {})[path] = identity
        if (index := self._indexes.get(path.parent)) is not None:
            index.add(path)

    def invalidate(self, directory: Path) -> None:
        """Discard listings after a storage operation or external lock acquisition."""
        self._listing_generation += 1
        self._folders.pop(directory, None)
        if directory.is_relative_to(self._root):
            self._dirty.add(directory)

    async def entries(self, directory: Path) -> tuple[Path, ...]:
        """Return directory entries including the dry-run overlay."""
        return tuple((await self._index(directory)).paths)

    async def _index(self, directory: Path) -> _Folder:
        canonical, listing = await self._listing(directory)
        index = self._indexes.get(directory)

        # `invalidate` drops the listing, so an index is current while its listing is.
        if index is None or index.listing is not listing:
            index = self._indexes[directory] = _Folder(listing)
            physical = (
                listing if directory == canonical else (directory / path.name for path in listing)
            )
            for path in physical:
                index.add(path)
            for path in self._planned_files.get(directory, ()):
                index.add(path)
        return index

    async def _listing(self, directory: Path) -> tuple[Path, tuple[Path, ...]]:
        """Return the resolved directory and its cached physical entries."""
        canonical = await self._store.resolve_path(directory)
        if canonical not in self._folders:
            generation = self._listing_generation
            entries = await self._store.entries(canonical)
            if generation == self._listing_generation:
                self._folders[canonical] = entries
        else:
            entries = self._folders[canonical]
        return canonical, entries

    async def _physical_entries(self, directory: Path) -> tuple[Path, ...]:
        canonical, entries = await self._listing(directory)
        if directory != canonical:
            return tuple(directory / path.name for path in entries)
        return entries

    async def _walk_library(self) -> dict[Path, tuple[Path, ...]]:
        if self._walk_error is not None:
            raise self._walk_error
        self._dirty.clear()
        try:
            paths = await self._store.walk_files(self._root)
        except (StorageError, OSError) as exc:
            self._walk_error = exc
            raise
        directories: dict[Path, list[Path]] = {}
        for path in paths:
            directories.setdefault(path.parent, []).append(path)
        return {directory: tuple(files) for directory, files in directories.items()}

    async def _library_files(self) -> tuple[Path, ...]:
        async with self._walk_lock:
            if self._walked is None:
                self._walked = await self._walk_library()
            dirty = self._dirty.copy()
            self._dirty.clear()
            for directory in sorted(dirty):
                try:
                    if await self._store.resolve_path(directory) == directory:
                        self._walked[directory] = await self._physical_entries(directory)
                    else:
                        self._walked.pop(directory, None)
                except BaseException:
                    self._dirty.update(dirty)
                    raise
            return tuple(path for files in self._walked.values() for path in files)

    async def identity(self, path: Path) -> MediaIdentity | None:
        """Read ownership metadata for the current file at a path."""
        fingerprint = await self._store.file_identity(path)
        planned = self._planned_files.get(path.parent, {}).get(path)
        if planned is not None:
            return planned if fingerprint is None or not fingerprint.symlink else None
        if fingerprint is None or not fingerprint.regular:
            return None
        key = path, fingerprint
        if key not in self._identities:
            async with self._identity_locks.setdefault(path, asyncio.Lock()):
                if key not in self._identities:
                    result = await self._store.read_identity(path)
                    if await self._store.file_identity(path) != fingerprint:
                        return None
                    self._identities[key] = result
        return self._identities[key]

    async def verify(self, path: Path, expected_duration: float | None = None) -> None:
        """Verify readability, reusing a successful check of the same file."""
        async with self._verification_locks.setdefault(path, asyncio.Lock()):
            fingerprint = await self._store.file_identity(path)
            if fingerprint is None or not fingerprint.regular:
                raise MediaError(f"Cannot verify file: {path}")
            key = path, fingerprint, expected_duration
            if key not in self._verified:
                await self._transcoder.verify(path, expected_duration)
                if await self._store.file_identity(path) != fingerprint:
                    raise MediaError(f"File changed during verification: {path}")
                self._verified.add(key)

    def _offline_location(self, path: Path, identity: MediaIdentity, source: str) -> bool:
        if not self.matches_placement(path, identity):
            return False
        layout = self._options.layout
        if identity.relative_placement is not None:
            relative = Path(identity.relative_placement)
            return (
                identity.layout_key == self.layout_key
                and (identity.source == source or not (layout.rules or layout.track))
                and not relative.is_absolute()
                and ".." not in relative.parts
                and path.parent == self._root / relative.parent
                and relative.name == identity.placement
            )
        if not layout.enabled or (layout.track is None and not layout.rules):
            return layout.enabled and path.parent == self._root
        return self._legacy_offline_location(path, identity, source)

    def _legacy_offline_location(self, path: Path, identity: MediaIdentity, source: str) -> bool:
        layout = self._options.layout
        if identity.source != source:
            return False
        conditions = {
            "source": source,
            "ext": path.suffix[1:],
            "codec": (identity.codec or "").upper(),
            "quality": identity.quality.value,
            "release_type": identity.release_type.value.lower(),
            "playlist_layout": "",
        }
        template = select_template(layout, conditions)
        if template is None:
            return False
        release = identity.release_date
        number = numbering.NUMBER.match(path.name)
        fields: dict[str, str | int] = dict(identity.legacy_naming)
        fields.update(
            {
                "ext": conditions["ext"],
                "codec": conditions["codec"],
                "quality": conditions["quality"],
                "track_id": identity.track_id,
                "album_id": identity.album_id,
                "year": str(release.year) if release else "",
                "date": release.isoformat() if release else "",
                "isrc": identity.isrc or "",
                "sequence": int(number[0]) if number else 0,
            }
        )
        try:
            parts = template.split("/")
            naming = self._options.naming
            directory = self._root.joinpath(
                *(component(render(part, fields), naming) for part in parts[:-1])
            )
            stem = component(render(parts[-1], fields), naming, reserve=STEM_RESERVE_BYTES)
        except InvalidInputError:
            return False
        actual = replace(identity, placement=f"{stem}{path.suffix}")
        return path.parent == directory and self.matches_placement(path, actual)

    async def local_direct(self, track_id: str, source: str) -> tuple[Path, ...]:
        """Match an offline direct track against its current local placement."""
        conversion = self._options.conversion
        roles = (
            (MediaRole.ORIGINAL,)
            if conversion is None
            else (
                (MediaRole.ORIGINAL, MediaRole.CONVERTED)
                if conversion.mode is ConversionMode.COPY
                else (MediaRole.CONVERTED,)
            )
        )
        layout = self._options.layout
        candidates = (
            await self._library_files()
            if layout.track or layout.rules or not layout.enabled
            else await self._physical_entries(self._root)
        )
        paths = []
        for role in roles:
            for path in candidates:
                identity = await self.identity(path)
                if (
                    identity is None
                    or identity.track_id != track_id
                    or identity.role != role
                    or identity.source not in DIRECT_SOURCES
                    or not self._offline_location(path, identity, source)
                    or (
                        self._options.strict_quality
                        and identity.quality is not self._options.quality
                    )
                    or (
                        role == MediaRole.ORIGINAL
                        and self._options.require_flac
                        and identity.codec != "flac"
                    )
                    or (
                        role == MediaRole.CONVERTED
                        and conversion is not None
                        and (
                            identity.profile != conversion_profile(conversion)
                            or identity.codec != conversion.codec.value.lower()
                        )
                    )
                ):
                    continue
                try:
                    if await self._store.resolve_path(path.parent) != path.parent:
                        continue
                    if not self._options.dry_run and self._options.verify_existing:
                        await self.verify(path)
                except MediaError, OSError:
                    continue
                paths.append(path)
                break
            else:
                return ()
        return tuple(paths)

    async def sequence(self, directory: Path, job: TrackJob) -> int:
        """Return the track's existing number or the next available number."""
        current = numbering.numbered_paths(await self.entries(directory))
        for number, path in current:
            identity = await self.identity(path)
            if identity is not None and identity.numbered and identity.track_id == job.track.id:
                return number
        return max((number for number, _ in current), default=0) + 1

    @staticmethod
    def matches_placement(path: Path, identity: MediaIdentity) -> bool:
        """Check whether a path still agrees with its ownership tag."""
        if identity.placement is None:
            return False
        nominal = identity.placement
        current = path.name
        if identity.numbered:
            _, nominal = strip_number(nominal)
            _, current = strip_number(current)
        base = Path(nominal)
        return _placement_pattern(base.stem, base.suffix).fullmatch(current) is not None

    async def candidates(
        self, target: Target, job: TrackJob
    ) -> tuple[tuple[Path, MediaIdentity], ...]:
        """Find local candidates with matching ownership and placement."""
        pattern = _placement_pattern(target.path.stem, target.path.suffix)
        index = await self._index(target.path.parent)
        similar = index.variants.get(_match_key(target.path.name), {})

        # Matched before the next await, which may add planned files to the index.
        matching = [path for path in similar.values() if pattern.fullmatch(path.name)]

        candidates = []
        for existing in matching:
            identity = await self.identity(existing)
            if (
                identity is not None
                and identity.track_id == job.track.id
                and identity.role == target.role
                and self.matches_placement(existing, identity)
            ):
                candidates.append((existing, identity))
        return tuple(candidates)

    async def folder_entries(self, directory: Path) -> Mapping[str, Path]:
        """Index directory entries by case-insensitive name."""
        return (await self._index(directory)).names

    def matches_profile(self, target: Target, identity: MediaIdentity, quality: Quality) -> bool:
        """Check the expected codec, encoding profile and quality."""
        return (
            identity.codec == target.codec
            and identity.profile == target.profile
            and (not self._options.strict_quality or identity.quality is quality)
        )

    async def ready(
        self,
        job: TrackJob,
        targets: tuple[Target, ...],
        quality: Quality,
        blocked: Collection[Path],
    ) -> tuple[Path | None, ...]:
        """Find matching local outputs, decoding them when configured."""
        ready: list[Path | None] = []
        for target in targets:
            if blocked and await self._store.resolve_path(target.path.parent) in blocked:
                ready.append(None)
                continue
            for path, identity in await self.candidates(target, job):
                if not self.matches_profile(target, identity, quality):
                    continue
                if self._options.verify_existing:
                    try:
                        await self.verify(path, job.track.duration or None)
                    except MediaError, OSError:
                        continue
                ready.append(path)
                break
            else:
                ready.append(None)
        return tuple(ready)
