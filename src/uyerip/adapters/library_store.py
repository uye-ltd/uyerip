import asyncio
import ctypes
import errno
import json
import os
import stat
import sys
import time
from collections.abc import AsyncIterator, Callable, Sequence
from contextlib import asynccontextmanager
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import Final
from uuid import uuid4

from uyerip.adapters.files import file_lock, remove_file, run_file_mutation
from uyerip.services.errors import StorageError
from uyerip.services.models import MediaIdentity
from uyerip.services.naming import TEMPORARY_PREFIX
from uyerip.services.numbering import FileIdentity, IdentityReader
from uyerip.utils.log import get_logger

_INTERNAL_PREFIX: Final = ".uyerip"
_JOURNAL: Final = f"{_INTERNAL_PREFIX}-renumber.json"
_LOCK: Final = f"{_INTERNAL_PREFIX}.lock"
_FORCE_JOURNAL: Final = f"{_INTERNAL_PREFIX}-replace.json"
_NUMBERING: Final = f"{_INTERNAL_PREFIX}-number-"
_PROBE: Final = f"{_INTERNAL_PREFIX}-probe-"

# The download use case names its staged files; journals never refer to files with these prefixes.
_TEMPORARY: Final = (TEMPORARY_PREFIX, _PROBE)

_TEMPORARY_MAX_AGE_SECONDS: Final = 24 * 60 * 60
_RENAME_EXCL: Final = 4
_RENAME_NOREPLACE: Final = 1
_AT_FDCWD: Final = -100
_LINK_UNSUPPORTED: Final = {errno.ENOSYS, errno.ENOTSUP, errno.EPERM, errno.EXDEV, errno.EMLINK}


log = get_logger()
_libc = ctypes.CDLL(None, use_errno=True)


def _fingerprint(info: os.stat_result) -> FileIdentity:
    return FileIdentity(info.st_dev, info.st_ino, info.st_mode, info.st_size, info.st_mtime_ns)


def file_identity(path: Path) -> FileIdentity | None:
    """Read an entry fingerprint, returning None when the name is absent."""
    try:
        info = path.lstat()
    except FileNotFoundError:
        return None
    return _fingerprint(info)


def entries(directory: Path) -> tuple[Path, ...]:
    """List local entries outside the internal namespace without following links."""
    if not directory.exists():
        return ()
    return tuple(
        sorted(
            (path for path in directory.iterdir() if not path.name.startswith(_INTERNAL_PREFIX)),
            key=lambda path: path.name.casefold(),
        )
    )


def _sync_directory(directory: Path) -> None:
    fd = os.open(directory, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def _write_journal(directory: Path, state: dict[str, object], name: str = _JOURNAL) -> None:
    with NamedTemporaryFile(
        mode="w", dir=directory, prefix=f"{_INTERNAL_PREFIX}-", delete=False
    ) as file:
        temporary = Path(file.name)
        try:
            json.dump(state, file)
            file.flush()
            os.fsync(file.fileno())
            os.replace(temporary, directory / name)
            _sync_directory(directory)
        finally:
            temporary.unlink(missing_ok=True)


def _present(path: Path) -> bool:
    return path.exists() or path.is_symlink()


def _exclusive_rename(source: Path, target: Path) -> None:
    old, new = os.fsencode(source), os.fsencode(target)
    result = -1
    ctypes.set_errno(errno.ENOTSUP)
    if sys.platform == "darwin" and hasattr(_libc, "renamex_np"):
        result = _libc.renamex_np(old, new, _RENAME_EXCL)
    elif sys.platform == "linux" and hasattr(_libc, "renameat2"):
        result = _libc.renameat2(_AT_FDCWD, old, _AT_FDCWD, new, _RENAME_NOREPLACE)
    if result:
        code = ctypes.get_errno()
        raise OSError(code, os.strerror(code), str(target))


def _link_or_move(source: Path, target: Path) -> None:
    try:
        os.link(source, target, follow_symlinks=False)
    except OSError as error:
        if error.errno not in _LINK_UNSUPPORTED:
            raise
        _exclusive_rename(source, target)
    _sync_directory(target.parent)


def ensure_publish_supported(directory: Path, *, replacement: bool = False) -> None:
    """Verify that the locked output folder supports exclusive publication."""
    target = directory / f"{_PROBE}{uuid4().hex}"
    try:
        with NamedTemporaryFile(dir=directory, prefix=_PROBE, delete=False) as file:
            source = Path(file.name)
        try:
            if replacement:
                _exclusive_rename(source, target)
            else:
                _link_or_move(source, target)
        finally:
            source.unlink(missing_ok=True)
            target.unlink(missing_ok=True)
            _sync_directory(directory)
    except OSError as error:
        raise StorageError(f"Cannot publish files in {directory}: {error}") from error


def _remove_journal(path: Path) -> None:
    path.unlink()
    _sync_directory(path.parent)


def _journal_entry(directory: Path, name: object) -> Path:
    if not isinstance(name, str) or name in {"", ".", ".."} or Path(name).name != name:
        raise ValueError("invalid journal filename")
    return directory / name


def _read_identity(raw: object) -> FileIdentity:
    if (
        not isinstance(raw, list)
        or len(raw) != len(FileIdentity._fields)
        or any(type(value) is not int for value in raw)
    ):
        raise ValueError("invalid file fingerprint")
    return FileIdentity(*raw)


def _read_journal(path: Path) -> dict[str, object]:
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd) as file:
        if not stat.S_ISREG(os.fstat(file.fileno()).st_mode):
            raise ValueError("expected a regular journal file")
        state = json.load(file)
    if not isinstance(state, dict):
        raise ValueError("expected a journal object")
    return state


def _recover_force(directory: Path) -> None:
    journal = directory / _FORCE_JOURNAL
    if not _present(journal):
        return
    try:
        state = _read_journal(journal)
        target = _journal_entry(directory, state["target"])
        backup = _journal_entry(directory, state["backup"])
        if target.name.startswith(_INTERNAL_PREFIX) or not backup.name.startswith(
            f"{_INTERNAL_PREFIX}-backup-"
        ):
            raise ValueError("invalid replacement filenames")
        old, new = _read_identity(state["old"]), _read_identity(state["new"])
        saved, visible = file_identity(backup), file_identity(target)
        if saved is not None:
            if visible is None:
                _exclusive_rename(backup, target)
                _sync_directory(directory)
            elif saved == old and visible == new:
                backup.unlink()
                _sync_directory(directory)
            else:
                raise StorageError(f"Replacement conflict preserved in {target} and {backup}")
        _remove_journal(journal)
    except (OSError, ValueError, TypeError, KeyError) as error:
        raise StorageError(f"Cannot recover replacement in {directory}: {error}") from error


def publish(part: Path, target: Path, expected: FileIdentity | None = None) -> None:
    """Publish a staged file under the folder lock, with an optional verified replacement."""
    try:
        staged = file_identity(part)
        if staged is None or not staged.regular:
            raise StorageError(f"Publication source is not a regular file: {part}")
        fd = os.open(part, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        try:
            if _fingerprint(os.fstat(fd)) != staged:
                raise StorageError(f"Publication source changed: {part}")
            os.fsync(fd)
        finally:
            os.close(fd)
        if expected is None:
            _link_or_move(part, target)
            part.unlink(missing_ok=True)
            _sync_directory(target.parent)
            return
        if not expected.regular or file_identity(target) != expected:
            raise StorageError(f"Replacement target changed: {target}")

        directory = target.parent
        backup = directory / f"{_INTERNAL_PREFIX}-backup-{uuid4().hex}"
        _write_journal(
            directory,
            {"target": target.name, "backup": backup.name, "old": expected, "new": staged},
            _FORCE_JOURNAL,
        )
        try:
            _exclusive_rename(target, backup)
            _sync_directory(directory)
            if file_identity(backup) != expected:
                raise StorageError(f"Replacement target changed: {target}")
            _link_or_move(part, target)
            part.unlink(missing_ok=True)
            _sync_directory(directory)
        finally:
            _recover_force(directory)
    except OSError as error:
        raise StorageError(f"Cannot publish {target}: {error}") from error


def mark_numbering(path: Path, part: Path) -> None:
    """Record the fingerprint of a staged chronological download before publication."""
    try:
        identity = file_identity(part)
        if identity is None or not identity.regular:
            raise StorageError(f"Numbering source is not a regular file: {part}")
        _write_journal(
            path.parent,
            {"target": path.name, "file": identity},
            f"{_NUMBERING}{uuid4().hex}.json",
        )
    except OSError as error:
        raise StorageError(f"Cannot record numbering for {path}: {error}") from error


def _numbering_journals(directory: Path) -> list[Path]:
    # Runs for every track; `Path.glob` is much slower in large folders.
    try:
        names = os.listdir(directory)
    except OSError:
        return []
    return [
        directory / name for name in names if name.startswith(_NUMBERING) and name.endswith(".json")
    ]


def numbering_pending(directory: Path) -> bool:
    """Check whether a recorded chronological download was published."""
    try:
        for journal in _numbering_journals(directory):
            state = _read_journal(journal)
            target = _journal_entry(directory, state["target"])
            if file_identity(target) == _read_identity(state["file"]):
                return True
    except (OSError, ValueError, TypeError, KeyError) as error:
        raise StorageError(f"Cannot read pending numbering in {directory}: {error}") from error
    return False


def clear_numbering(directory: Path) -> None:
    """Clear the chronological download records after finalization."""
    try:
        for journal in _numbering_journals(directory):
            journal.unlink()
        _sync_directory(directory)
    except OSError as error:
        raise StorageError(f"Cannot clear pending numbering in {directory}: {error}") from error


def _move(source: Path, target: Path, inode: int) -> None:
    current = file_identity(target)
    if current is None:
        original = file_identity(source)
        if original is None or not original.regular or original.inode != inode:
            raise StorageError(f"Renumbering source changed: {source}")
        _link_or_move(source, target)
        current = file_identity(target)
    if current is None or not current.regular or current.inode != inode:
        raise StorageError(f"Renumbering target is occupied: {target}")
    original = file_identity(source)
    if original is not None:
        if original != current:
            raise StorageError(f"Renumbering source changed: {source}")
        source.unlink()
        _sync_directory(source.parent)


def _read_moves(state: dict[str, object]) -> tuple[str, list[tuple[str, str, str, int]]]:
    phase = state["phase"]
    rows = state["moves"]
    if phase not in {"stage", "publish"} or not isinstance(rows, list):
        raise ValueError("invalid phase or moves")
    for old, staged, new, inode in rows:
        if (
            any(
                not isinstance(name, str) or name in {"", ".", ".."} or Path(name).name != name
                for name in (old, staged, new)
            )
            or old.startswith(".")
            or new.startswith(".")
            or not staged.startswith(f"{_INTERNAL_PREFIX}-move-")
            or type(inode) is not int
        ):
            raise ValueError("invalid rename entry")
    return phase, rows


def recovery_pending(directory: Path) -> bool:
    """Check whether publication or numbering requires recovery."""
    return (
        _present(directory / _JOURNAL)
        or _present(directory / _FORCE_JOURNAL)
        or bool(_numbering_journals(directory))
    )


def recover(directory: Path) -> None:
    """Recover interrupted replacements and renames without overwriting files."""
    _recover_force(directory)
    path = directory / _JOURNAL
    if not _present(path):
        return
    try:
        phase, rows = _read_moves(_read_journal(path))
        if phase == "stage":
            for old, staged, _, inode in rows:
                _move(directory / old, directory / staged, inode)
            _write_journal(directory, {"phase": "publish", "moves": rows})
        for _, staged, new, inode in rows:
            _move(directory / staged, directory / new, inode)
        path.unlink()
        _sync_directory(directory)
    except (OSError, ValueError, TypeError, KeyError) as error:
        raise StorageError(f"Cannot recover renumbering in {directory}: {error}") from error


def remove_abandoned(directory: Path, modified_before: float) -> None:
    """Remove old staged and probe files that a stopped process left in a locked folder."""
    try:
        paths = [path for path in directory.iterdir() if path.name.startswith(_TEMPORARY)]
    except OSError as error:
        log.warning("cannot list temporary files", directory=str(directory), error=str(error))
        return
    for path in paths:
        try:
            info = path.lstat()
            if stat.S_ISREG(info.st_mode) and info.st_mtime < modified_before:
                path.unlink()
        except FileNotFoundError:
            continue
        except OSError as error:
            log.warning("cannot remove temporary file", path=str(path), error=str(error))


def apply_renames(directory: Path, moves: dict[Path, Path]) -> None:
    """Publish a recoverable, no-clobber rename transaction while the folder is locked."""
    if not moves:
        return
    destinations = {target.name.casefold() for target in moves.values()}
    if len(destinations) != len(moves):
        raise StorageError(f"Renumbering has duplicate targets in {directory}")
    for path in entries(directory):
        if path not in moves and path.name.casefold() in destinations:
            raise StorageError(f"Renumbering target is occupied: {path}")
    rows = []
    for old, new in moves.items():
        identity = file_identity(old)
        if identity is None or not identity.regular:
            raise StorageError(f"Renumbering source changed: {old}")
        rows.append((old.name, f"{_INTERNAL_PREFIX}-move-{uuid4().hex}", new.name, identity.inode))
    _write_journal(directory, {"phase": "stage", "moves": rows})
    recover(directory)


def _walk_files(root: Path) -> tuple[Path, ...]:
    return tuple(
        path
        for directory, _, filenames in root.walk()
        for name in sorted(filenames, key=str.casefold)
        if not name.startswith(_INTERNAL_PREFIX)
        and not (path := directory / name).is_symlink()
        and path.is_file()
    )


def _resolve_path(path: Path | None) -> Path:
    return (path if path is not None else Path.cwd()).resolve()


def _prepare_folder(directory: Path, root: Path) -> None:
    if not directory.resolve().is_relative_to(root.resolve()):
        raise StorageError(f"Output directory escapes download root: {directory}")
    directory.mkdir(parents=True, exist_ok=True)


class FileLibraryStore:
    """Store staged audio and recoverable transactions on the local filesystem."""

    def __init__(self, read: IdentityReader, *, now: Callable[[], float] = time.time) -> None:
        self._read = read
        self._now = now
        self._swept: set[Path] = set()
        self._supported: set[tuple[Path, bool]] = set()

    @asynccontextmanager
    async def lock_folder(self, directory: Path, root: Path) -> AsyncIterator[None]:
        """Hold an exclusive folder lock across processes and coroutines."""
        await asyncio.to_thread(_prepare_folder, directory, root)
        async with file_lock(directory / _LOCK):
            yield

    async def resolve_path(self, path: Path | None) -> Path:
        """Resolve a path or the working directory in a worker thread."""
        return await asyncio.to_thread(_resolve_path, path)

    async def absolute_path(self, path: Path) -> Path:
        """Make a path absolute without resolving symbolic links."""
        return await asyncio.to_thread(path.absolute)

    async def remove(self, path: Path) -> None:
        """Delete a staged file if it exists."""
        await run_file_mutation(remove_file, path)

    async def walk_files(self, root: Path) -> tuple[Path, ...]:
        """List visible regular files without following symbolic links."""
        return await asyncio.to_thread(_walk_files, root)

    async def read_identity(self, path: Path) -> MediaIdentity | None:
        """Read ownership metadata from a file."""
        return await asyncio.to_thread(self._read_owned, path)

    async def read_identities(self, paths: Sequence[Path]) -> tuple[MediaIdentity | None, ...]:
        """Read ownership metadata in input order in one worker call."""
        return await asyncio.to_thread(self._read_batch, paths)

    def _read_batch(self, paths: Sequence[Path]) -> tuple[MediaIdentity | None, ...]:
        return tuple(self._read_owned(path) for path in paths)

    def _read_owned(self, path: Path) -> MediaIdentity | None:
        return None if path.is_symlink() else self._read(path)

    async def ensure_publish_supported(self, directory: Path, *, replacement: bool = False) -> None:
        """Probe publication support once per locked directory and operation."""
        key = directory, replacement
        if key not in self._supported:
            await run_file_mutation(ensure_publish_supported, directory, replacement=replacement)
            self._supported.add(key)

    async def entries(self, directory: Path) -> tuple[Path, ...]:
        """List visible directory entries."""
        return await asyncio.to_thread(entries, directory)

    async def file_identity(self, path: Path) -> FileIdentity | None:
        """Read a directory entry fingerprint."""
        return await asyncio.to_thread(file_identity, path)

    async def recovery_pending(self, directory: Path) -> bool:
        """Check for interrupted work."""
        return await asyncio.to_thread(recovery_pending, directory)

    async def numbering_pending(self, directory: Path) -> bool:
        """Check for published files pending renumbering."""
        return await asyncio.to_thread(numbering_pending, directory)

    async def recover(self, directory: Path) -> None:
        """Recover interrupted work, and remove abandoned temporary files on the first call."""
        await run_file_mutation(recover, directory)
        if directory not in self._swept:
            self._swept.add(directory)
            modified_before = self._now() - _TEMPORARY_MAX_AGE_SECONDS
            await run_file_mutation(remove_abandoned, directory, modified_before)

    async def clear_numbering(self, directory: Path) -> None:
        """Clear completed numbering records."""
        await run_file_mutation(clear_numbering, directory)

    async def mark_numbering(self, path: Path, part: Path) -> None:
        """Record an impending numbered publication."""
        await run_file_mutation(mark_numbering, path, part)

    async def publish(self, part: Path, target: Path, expected: FileIdentity | None = None) -> None:
        """Publish a staged file under the folder lock."""
        await run_file_mutation(publish, part, target, expected)

    async def apply_renames(self, directory: Path, moves: dict[Path, Path]) -> None:
        """Apply a recoverable rename transaction."""
        await run_file_mutation(apply_renames, directory, moves)
