from collections.abc import AsyncIterator

import pytest

from tests.services.fakes import NOW, EventToken, FakeClock
from uyerip.services import ports
from uyerip.services.errors import (
    AuthRequiredError,
    InvalidInputError,
    JournalError,
    NotFoundError,
    PlaybackDeniedError,
    RunCancelledError,
    SpotifyApiError,
    TidalApiError,
)
from uyerip.services.jobs import DownloadRequest
from uyerip.services.models import ItemKind, ItemRef, OutcomeStatus, RunReport
from uyerip.services.worker import WorkerStats, serve

REF = ItemRef(ItemKind.ALBUM, "1")


class Handle:
    def __init__(self, request_id: str, *, readable: bool = True) -> None:
        self._request = DownloadRequest(request_id, (REF,))
        self._readable = readable
        self.acked = False
        self.requeue: bool | None = None

    @property
    def request(self) -> DownloadRequest:
        if not self._readable:
            raise InvalidInputError("bad message")
        return self._request

    async def ack(self) -> None:
        self.acked = True

    async def nack(self, *, requeue: bool) -> None:
        self.requeue = requeue


class Source:
    def __init__(self, handles: list[Handle], token: EventToken | None = None) -> None:
        self._handles = handles
        self._token = token

    async def __aiter__(self) -> AsyncIterator[ports.JobHandle]:
        for handle in self._handles:
            yield handle
        if self._token is not None:
            self._token.cancel()
            await self._token.wait()


class Reports:
    def __init__(self) -> None:
        self.reports: list[RunReport] = []

    async def publish(self, report: RunReport) -> None:
        self.reports.append(report)


OUTCOMES: dict[str, BaseException | RunReport] = {
    "ok": RunReport("ok", (), NOW, NOW),
    "cancelled": RunReport("cancelled", (), NOW, NOW, cancelled=True),
    "invalid": InvalidInputError("bad option"),
    "missing": NotFoundError("gone"),
    "api": TidalApiError("down"),
    "spotify": SpotifyApiError("down"),
    "auth": AuthRequiredError("log in"),
    "denied": PlaybackDeniedError("no playback"),
    "disk": OSError("disk"),
    "journal": JournalError("journal"),
    "interrupted": RunCancelledError("stop"),
    "bug": RuntimeError("bug"),
}


async def execute(request: DownloadRequest) -> RunReport:
    result = OUTCOMES[request.request_id]
    if isinstance(result, BaseException):
        raise result
    return result


async def test_serve_classifies_outcomes() -> None:
    handles = {name: Handle(name) for name in OUTCOMES if name != "cancelled"}
    unreadable = Handle("x", readable=False)
    reports = Reports()

    stats = await serve(
        Source([*handles.values(), unreadable]), execute, reports, EventToken(), FakeClock()
    )

    assert stats == WorkerStats(acked=4, requeued=6, rejected=2)
    assert [name for name, h in handles.items() if h.acked] == ["ok", "invalid", "missing"]
    assert unreadable.acked
    assert {name: h.requeue for name, h in handles.items() if h.requeue is not None} == {
        "api": True,
        "spotify": True,
        "auth": True,
        "denied": False,
        "disk": True,
        "journal": True,
        "interrupted": True,
        "bug": False,
    }
    assert [report.request_id for report in reports.reports] == ["ok", "invalid", "missing"]
    failure = reports.reports[1].outcomes[0]
    assert (failure.ref, failure.status, failure.reason) == (
        REF,
        OutcomeStatus.FAILED,
        "bad option",
    )


async def test_cancelled_run_is_requeued_and_stops() -> None:
    token = EventToken()
    cancelled, later = Handle("cancelled"), Handle("ok")

    async def cancelling(request: DownloadRequest) -> RunReport:
        token.cancel()
        return await execute(request)

    stats = await serve(Source([cancelled, later]), cancelling, Reports(), token, FakeClock())

    assert stats == WorkerStats(requeued=1)
    assert cancelled.requeue is True
    assert not later.acked


@pytest.mark.parametrize("cancel_first", [True, False])
async def test_cancel_while_waiting_for_jobs(cancel_first: bool) -> None:
    token = EventToken()
    if cancel_first:
        token.cancel()

    stats = await serve(Source([], token), execute, Reports(), token, FakeClock())

    assert stats == WorkerStats()


async def test_source_end_stops_serving() -> None:
    stats = await serve(Source([Handle("ok")]), execute, Reports(), EventToken(), FakeClock())

    assert stats == WorkerStats(acked=1)


@pytest.mark.parametrize(
    ("request_id", "operation", "nack_fails", "expected"),
    [
        ("ok", "ack", False, (1, 0)),
        ("ok", "publish", False, (1, 1)),
        ("invalid", "publish", False, (1, 1)),
        ("ok", "publish", True, (2, 0)),
        ("api", "nack", True, (1, 0)),
    ],
)
async def test_transport_error_is_isolated(
    request_id: str,
    operation: str,
    nack_fails: bool,
    expected: tuple[int, int],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    failed, later = Handle(request_id), Handle("ok")
    reports = Reports()

    async def fail_ack() -> None:
        raise OSError("ack failed")

    async def fail_nack(*, requeue: bool) -> None:
        assert requeue
        raise OSError("nack failed")

    publish = reports.publish

    async def fail_publish_once(report: RunReport) -> None:
        monkeypatch.setattr(reports, "publish", publish)
        raise OSError("publish failed")

    if operation == "ack":
        monkeypatch.setattr(failed, "ack", fail_ack)
    if nack_fails:
        monkeypatch.setattr(failed, "nack", fail_nack)
    if operation == "publish":
        monkeypatch.setattr(reports, "publish", fail_publish_once)

    stats = await serve(Source([failed, later]), execute, reports, EventToken(), FakeClock())

    errors, requeued = expected
    assert later.acked
    assert not failed.acked
    assert failed.requeue is (True if requeued else None)
    assert stats == WorkerStats(acked=1, requeued=requeued, transport_errors=errors)


async def test_source_error_stops_serving() -> None:
    class BrokenSource:
        async def __aiter__(self) -> AsyncIterator[ports.JobHandle]:
            yield Handle("ok")
            raise OSError("source failed")

    with pytest.raises(OSError, match="source failed"):
        await serve(BrokenSource(), execute, Reports(), EventToken(), FakeClock())


async def test_unexpected_error_is_logged_with_its_traceback(
    caplog: pytest.LogCaptureFixture,
) -> None:
    await serve(Source([Handle("bug")]), execute, Reports(), EventToken(), FakeClock())

    [record] = [item for item in caplog.records if item.name == "uyerip.services.worker"]
    assert record.exc_info
    assert record.exc_info[0] is RuntimeError
    assert getattr(record, "console", True) is True
