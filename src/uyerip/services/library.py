import asyncio
import fcntl
import json
import os
import re
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from datetime import date
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import Final
from uuid import uuid4

from uyerip.services.errors import StorageError
from uyerip.services.models import AlbumType, MediaIdentity

type IdentityReader = Callable[[Path], MediaIdentity | None]

NUMBER: Final = re.compile(r"^(\d+)(?=\D)")
_JOURNAL: Final = ".uyerip-renumber.json"
_LOCK: Final = ".uyerip.lock"


def entries(directory: Path) -> tuple[Path, ...]:
    """List visible local entries without following symbolic links."""
    if not directory.exists():
        return ()
    return tuple(
        sorted(
            (path for path in directory.iterdir() if not path.name.startswith(".")),
            key=lambda path: path.name.casefold(),
        )
    )


def _open_lock(directory: Path, root: Path) -> int:
    if not directory.resolve().is_relative_to(root.resolve()):
        raise StorageError(f"Output directory escapes download root: {directory}")
    directory.mkdir(parents=True, exist_ok=True)
    return os.open(directory / _LOCK, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)


@asynccontextmanager
async def lock_folder(directory: Path, root: Path) -> AsyncIterator[None]:
    """Hold an exclusive folder lock across processes and coroutines."""
    fd = _open_lock(directory, root)
    try:
        while True:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                await asyncio.sleep(0.05)
            else:
                break
        yield
    finally:
        os.close(fd)


def numbered_paths(directory: Path) -> tuple[tuple[int, Path], ...]:
    """Find all visible names with numeric prefixes, including unmanaged names."""
    return tuple(
        (int(match[0]), path)
        for path in entries(directory)
        if (match := NUMBER.match(path.name)) is not None
    )


def renames(
    directory: Path, read: IdentityReader, planned: dict[Path, MediaIdentity] | None = None
) -> dict[Path, Path]:
    """Compute chronological names using only verified ownership metadata."""
    reserved: set[int] = set()
    groups: dict[str, list[tuple[int, Path, MediaIdentity]]] = {}
    candidates = {
        path: int(match[0])
        for path in [*entries(directory), *(planned or {})]
        if (match := NUMBER.match(path.name)) is not None
    }
    for path, number in candidates.items():
        identity = None if path.is_symlink() else read(path)
        if (
            identity is None
            or not identity.numbered
            or identity.release_type is not AlbumType.SINGLE
        ):
            reserved.add(number)
        else:
            groups.setdefault(identity.track_id, []).append((number, path, identity))
    ordered = sorted(
        groups.values(),
        key=lambda group: (
            min(identity.release_date or date.max for _, _, identity in group),
            min(number for number, _, _ in group),
            group[0][2].track_id,
        ),
    )
    number = 0
    moves = {}
    for group in ordered:
        number += 1
        while number in reserved:
            number += 1
        for previous, path, _ in group:
            if previous != number:
                prefix = str(number).zfill(len(path.name) - len(path.name.lstrip("0123456789")))
                target = path.with_name(prefix + path.name.lstrip("0123456789"))
                moves[path] = target
    return moves


def _sync_directory(directory: Path) -> None:
    fd = os.open(directory, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def _write_journal(directory: Path, state: dict[str, object]) -> None:
    with NamedTemporaryFile(mode="w", dir=directory, prefix=".uyerip-", delete=False) as file:
        temporary = Path(file.name)
        try:
            json.dump(state, file)
            file.flush()
            os.fsync(file.fileno())
            os.replace(temporary, directory / _JOURNAL)
            _sync_directory(directory)
        finally:
            temporary.unlink(missing_ok=True)


def _present(path: Path) -> bool:
    return path.exists() or path.is_symlink()


def _move(source: Path, target: Path, inode: int) -> None:
    if _present(target):
        if target.is_symlink() or target.stat().st_ino != inode:
            raise StorageError(f"Renumbering target is occupied: {target}")
    else:
        if source.is_symlink() or not source.is_file() or source.stat().st_ino != inode:
            raise StorageError(f"Renumbering source changed: {source}")
        os.link(source, target, follow_symlinks=False)
        _sync_directory(source.parent)
    if _present(source):
        if source.is_symlink() or source.stat().st_ino != inode:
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
            or not staged.startswith(".uyerip-move-")
            or type(inode) is not int
        ):
            raise ValueError("invalid rename entry")
    return phase, rows


def recovery_pending(directory: Path) -> bool:
    """Check whether an interrupted rename needs recovery."""
    return _present(directory / _JOURNAL)


def recover(directory: Path) -> None:
    """Finish an interrupted rename without overwriting an unrelated file."""
    path = directory / _JOURNAL
    if not _present(path):
        return
    try:
        if path.is_symlink():
            raise ValueError("unexpected symbolic link")
        state = json.loads(path.read_text())
        phase, rows = _read_moves(state)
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
    rows = [
        (old.name, f".uyerip-move-{uuid4().hex}", new.name, old.stat().st_ino)
        for old, new in moves.items()
    ]
    _write_journal(directory, {"phase": "stage", "moves": rows})
    recover(directory)
