from dataclasses import dataclass
from pathlib import Path

from uyerip.services.errors import StorageError
from uyerip.services.models import MediaIdentity
from uyerip.services.ports import LibraryStore


@dataclass(frozen=True, slots=True)
class HistoryEntry:
    """One audio file and its embedded download metadata."""

    path: Path
    identity: MediaIdentity


async def scan(store: LibraryStore, root: Path, limit: int | None) -> list[HistoryEntry]:
    """Return tagged downloads ordered from newest to oldest."""
    try:
        paths = await store.walk_files(root)
        identities = await store.read_identities(paths)
        entries = [
            HistoryEntry(path, identity)
            for path, identity in zip(paths, identities, strict=True)
            if identity is not None
        ]
    except OSError as error:
        raise StorageError(f"Cannot scan downloads in {root}") from error
    entries.sort(
        key=lambda entry: (entry.identity.saved_at.timestamp(), str(entry.path)), reverse=True
    )
    return entries[:limit]
