from pathlib import Path

import pytest

from tests.services.fakes import CountingLibraryStore
from uyerip.services.errors import StorageError
from uyerip.services.history import scan


async def test_scan_reads_identities_in_one_batch(tmp_path: Path) -> None:
    paths = (tmp_path / "a.flac", tmp_path / "b.flac")
    for path in paths:
        path.touch()
    store = CountingLibraryStore(lambda path: None)

    assert await scan(store, tmp_path, None) == []
    assert store.identity_batches == [paths]
    assert store.identity_reads == 0


@pytest.mark.parametrize("operation", ["walk_files", "read_identities"])
async def test_scan_maps_filesystem_errors(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, operation: str
) -> None:
    failure = PermissionError("denied")

    async def fail(argument: object) -> None:
        raise failure

    store = CountingLibraryStore(lambda path: None)
    monkeypatch.setattr(store, operation, fail)

    with pytest.raises(StorageError, match="Cannot scan downloads in") as raised:
        await scan(store, tmp_path, None)

    assert raised.value.__cause__ is failure
