from collections.abc import Callable
from pathlib import Path

import pytest

from tests.services.fakes import NOW, FakeLedger
from uyerip.services.errors import InvalidInputError
from uyerip.services.history import clear_failures, forget, list_failures, list_history
from uyerip.services.models import DownloadRecord, ItemKind, ItemRef, Quality

REF = ItemRef(ItemKind.ALBUM, "1")


@pytest.fixture
def ledger() -> FakeLedger:
    ledger = FakeLedger()
    for track_id in ("1", "2"):
        ledger.record_download(
            DownloadRecord(track_id, Path(f"{track_id}.flac"), Quality.HIGH, NOW)
        )
    ledger.record_failure(REF, "gone", NOW)
    return ledger


def test_history(ledger: FakeLedger) -> None:
    assert [record.track_id for record in list_history(ledger)] == ["1", "2"]
    assert len(list_history(ledger, 1)) == 1
    assert forget(ledger, [" 1 ", "9"]) == 1


def test_failures(ledger: FakeLedger) -> None:
    assert [failure.ref for failure in list_failures(ledger)] == [REF]
    assert clear_failures(ledger, [REF]) == 1
    assert clear_failures(ledger) == 0


@pytest.mark.parametrize(
    ("call", "message"),
    [
        (lambda ledger: list_history(ledger, 0), "Limit must be positive"),
        (lambda ledger: forget(ledger, []), "No track IDs"),
        (lambda ledger: forget(ledger, ["abc"]), "Invalid track ID"),
        (lambda ledger: clear_failures(ledger, []), "No references"),
    ],
)
def test_history_rejects(
    ledger: FakeLedger, call: Callable[[FakeLedger], object], message: str
) -> None:
    with pytest.raises(InvalidInputError, match=message):
        call(ledger)
