import re
import stat
from collections.abc import Callable, Iterable
from datetime import date
from pathlib import Path
from typing import Final, NamedTuple

from uyerip.services.models import AlbumType, MediaIdentity

type IdentityReader = Callable[[Path], MediaIdentity | None]

NUMBER: Final = re.compile(r"^(\d+)(?=\D)")


class FileIdentity(NamedTuple):
    """Fingerprint a directory entry without following symbolic links."""

    device: int
    inode: int
    mode: int
    size: int
    modified: int

    @property
    def regular(self) -> bool:
        """Check whether the entry is a regular file."""
        return stat.S_ISREG(self.mode)

    @property
    def symlink(self) -> bool:
        """Check whether the entry is a symbolic link."""
        return stat.S_ISLNK(self.mode)


def numbered_paths(entries: Iterable[Path]) -> tuple[tuple[int, Path], ...]:
    """Find all visible names with numeric prefixes, including unmanaged names."""
    return tuple(
        (int(match[0]), path) for path in entries if (match := NUMBER.match(path.name)) is not None
    )


def strip_number(name: str) -> tuple[str, str]:
    """Split the leading ASCII digits from the rest of a name."""
    rest = name.lstrip("0123456789")
    return name[: len(name) - len(rest)], rest


def renames(entries: Iterable[Path], read: IdentityReader) -> dict[Path, Path]:
    """Compute chronological names using only verified ownership metadata."""
    reserved: set[int] = set()
    groups: dict[str, list[tuple[int, Path, MediaIdentity]]] = {}
    candidates = {
        path: int(match[0]) for path in entries if (match := NUMBER.match(path.name)) is not None
    }
    for path, number in candidates.items():
        identity = read(path)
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
                previous_prefix, rest = strip_number(path.name)
                target = path.with_name(str(number).zfill(len(previous_prefix)) + rest)
                moves[path] = target
    return moves
