import pytest

from tests.services.fakes import FakeCatalog
from uyerip.services.errors import InvalidInputError
from uyerip.services.models import ItemKind, ItemRef, SearchHit
from uyerip.services.search import search

HIT = SearchHit(ItemRef(ItemKind.ALBUM, "1"), "Album")


async def test_search_strips_the_query() -> None:
    catalog = FakeCatalog()
    catalog.hits = [HIT, HIT]

    hits = await search(catalog, ItemKind.ALBUM, "  blue  ", 1)

    assert hits == [HIT]
    assert catalog.calls == {"search:album:blue:1": 1}


@pytest.mark.parametrize(
    ("kind", "query", "limit", "message"),
    [
        (ItemKind.MIX, "x", 10, "Cannot search for mix"),
        (ItemKind.TRACK, "  ", 10, "empty"),
        (ItemKind.TRACK, "x", 0, "between 1 and 100"),
        (ItemKind.TRACK, "x", 101, "between 1 and 100"),
    ],
)
async def test_search_rejects(kind: ItemKind, query: str, limit: int, message: str) -> None:
    with pytest.raises(InvalidInputError, match=message):
        await search(FakeCatalog(), kind, query, limit)
