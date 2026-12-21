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
        entries = [
            HistoryEntry(path, identity)
            for path in await store.walk_files(root)
            if not path.name.startswith((".uyerip-move-", ".uyerip-part-"))
            and (identity := await store.read_identity(path)) is not None
        ]
    except OSError as error:
        raise StorageError(f"Cannot scan downloads in {root}") from error
    entries.sort(
        key=lambda entry: (entry.identity.saved_at.timestamp(), str(entry.path)), reverse=True
    )
    return entries[:limit]
