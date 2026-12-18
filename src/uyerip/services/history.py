from collections.abc import Collection, Sequence

from uyerip.services.errors import InvalidInputError
from uyerip.services.models import DownloadRecord, FailureRecord, ItemKind, ItemRef
from uyerip.services.ports import Ledger


def list_history(ledger: Ledger, limit: int | None = None) -> Sequence[DownloadRecord]:
    """Return downloads, newest first; blocks."""
    if limit is not None and limit < 1:
        raise InvalidInputError(f"Limit must be positive, got {limit}")
    return ledger.list_history(limit)


def forget(ledger: Ledger, track_ids: Collection[str]) -> int:
    """Remove tracks from the history so they download again; returns the count. Blocks."""
    if not track_ids:
        raise InvalidInputError("No track IDs given")
    ids = [ItemRef(ItemKind.TRACK, track_id.strip()).id for track_id in track_ids]
    return ledger.forget(ids)


def list_failures(ledger: Ledger) -> Sequence[FailureRecord]:
    """Return failed references, newest first; blocks."""
    return ledger.list_failures()


def clear_failures(ledger: Ledger, refs: Collection[ItemRef] | None = None) -> int:
    """Remove the given failures, or all when `refs` is None; returns the count. Blocks."""
    if refs is not None and not refs:
        raise InvalidInputError("No references given; pass None to clear all failures")
    return ledger.clear_failures(refs)
