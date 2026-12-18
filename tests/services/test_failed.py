from pathlib import Path

from tests.services.fakes import NOW, Harness, make_album, make_track
from uyerip.services.errors import NotFoundError
from uyerip.services.failed import retry_failed, succeeded_refs
from uyerip.services.jobs import DownloadOptions
from uyerip.services.models import ItemKind, ItemRef, OutcomeStatus, RunReport, TrackOutcome

ALBUM = ItemRef(ItemKind.ALBUM, "10")
TRACK = ItemRef(ItemKind.TRACK, "1")
MISSING = ItemRef(ItemKind.ALBUM, "99")


async def retry(harness: Harness, tmp_path: Path) -> RunReport:
    options = DownloadOptions(output_dir=tmp_path)
    return await retry_failed("retry-1", options, harness.ports, harness.sink, harness.cancel)


async def test_retry_clears_successful_refs(tmp_path: Path) -> None:
    harness = Harness()
    album = make_album()
    harness.catalog.add_album(album, [make_track("1", album, 1), make_track("2", album, 2)])
    for ref in (ALBUM, TRACK, MISSING):
        harness.ledger.record_failure(ref, "earlier", NOW)

    report = await retry(harness, tmp_path)

    assert report.request_id == "retry-1"
    assert report.failed == 1
    assert list(harness.ledger.failures) == [MISSING]
    assert harness.ledger.failures[MISSING].attempts == 2


async def test_retry_without_failures_downloads_nothing(tmp_path: Path) -> None:
    harness = Harness()

    report = await retry(harness, tmp_path)

    assert (report.outcomes, report.started_at) == ((), NOW)
    assert harness.catalog.calls == {}


async def test_cancelled_retry_clears_nothing(tmp_path: Path) -> None:
    harness = Harness()
    harness.ledger.record_failure(ALBUM, "earlier", NOW)
    harness.cancel.cancel()

    report = await retry(harness, tmp_path)

    assert report.cancelled
    assert list(harness.ledger.failures) == [ALBUM]
    assert "clear_failures" not in harness.ledger.calls


def test_succeeded_refs_checks_sources() -> None:
    track_failed = TrackOutcome(
        ItemRef(ItemKind.TRACK, "5"), "x", OutcomeStatus.FAILED, source=ALBUM
    )
    done = TrackOutcome(TRACK, "y", OutcomeStatus.DOWNLOADED, source=TRACK)
    report = RunReport("r", (track_failed, done), NOW, NOW)

    assert succeeded_refs([ALBUM, TRACK, MISSING], report) == [TRACK, MISSING]


async def test_track_error_keeps_the_failure(tmp_path: Path) -> None:
    harness = Harness()
    album = make_album()
    harness.catalog.add_album(album, [make_track("1", album, 1)])
    harness.streams.errors["1"] = NotFoundError("gone")
    harness.ledger.record_failure(ALBUM, "earlier", NOW)

    await retry(harness, tmp_path)

    assert set(harness.ledger.failures) == {ALBUM, TRACK}


async def test_dry_run_retry_keeps_the_failures(tmp_path: Path) -> None:
    harness = Harness()
    album = make_album()
    harness.catalog.add_album(album, [make_track("1", album, 1)])
    harness.ledger.record_failure(ALBUM, "earlier", NOW)

    options = DownloadOptions(output_dir=tmp_path, dry_run=True)
    report = await retry_failed("retry-1", options, harness.ports, harness.sink, harness.cancel)

    assert report.planned == 1
    assert list(harness.ledger.failures) == [ALBUM]
    assert "clear_failures" not in harness.ledger.calls
