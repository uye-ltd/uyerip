from collections.abc import Sequence
from typing import Final

from uyerip.services.errors import InvalidInputError
from uyerip.services.models import ItemKind, SearchHit
from uyerip.services.ports import Catalog

SEARCH_KINDS: Final = (ItemKind.TRACK, ItemKind.ALBUM, ItemKind.ARTIST, ItemKind.PLAYLIST)
MAX_SEARCH_LIMIT: Final = 100


async def search(catalog: Catalog, kind: ItemKind, query: str, limit: int) -> Sequence[SearchHit]:
    """Search the catalog for one kind of item."""
    if kind not in SEARCH_KINDS:
        allowed = ", ".join(SEARCH_KINDS)
        raise InvalidInputError(f"Cannot search for {kind}; expected one of {allowed}")
    text = query.strip()
    if not text:
        raise InvalidInputError("Search query is empty")
    if not 1 <= limit <= MAX_SEARCH_LIMIT:
        raise InvalidInputError(f"Limit must be between 1 and {MAX_SEARCH_LIMIT}, got {limit}")
    return await catalog.search(kind, text, limit)
