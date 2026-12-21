from pathlib import Path

from tests.services.fakes import CountingLibraryStore
from uyerip.services.history import scan


async def test_scan_reads_identities_in_one_batch(tmp_path: Path) -> None:
    paths = (tmp_path / "a.flac", tmp_path / "b.flac")
    for path in paths:
        path.touch()
    store = CountingLibraryStore(lambda path: None)

    assert await scan(store, tmp_path, None) == []
    assert store.identity_batches == [paths]
    assert store.identity_reads == 0
