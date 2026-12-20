import asyncio
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from pathlib import Path

import pytest

from uyerip.services import ports
from uyerip.services.errors import NotStreamableError
from uyerip.services.jobs import ConversionOptions, DownloadRequest, ProgressEvent, TrackStarted
from uyerip.services.models import ItemKind, ItemRef, Quality, RunReport, StreamInfo

NOW = datetime(2026, 12, 18, tzinfo=UTC)
REQUEST = DownloadRequest("req-1", (ItemRef(ItemKind.TRACK, "1"),))


class FixedClock:
    def now(self) -> datetime:
        return NOW


class ListSink:
    def __init__(self) -> None:
        self.events: list[ProgressEvent] = []

    def emit(self, event: ProgressEvent) -> None:
        self.events.append(event)


class EventToken:
    def __init__(self) -> None:
        self._event = asyncio.Event()

    def cancel(self) -> None:
        self._event.set()

    def is_cancelled(self) -> bool:
        return self._event.is_set()

    async def wait(self) -> None:
        await self._event.wait()


class MemoryHandle:
    def __init__(self, request: DownloadRequest) -> None:
        self._request = request
        self.acked = False
        self.requeued: bool | None = None

    @property
    def request(self) -> DownloadRequest:
        return self._request

    async def ack(self) -> None:
        self.acked = True

    async def nack(self, *, requeue: bool) -> None:
        self.requeued = requeue


class MemorySource:
    def __init__(self, handles: list[MemoryHandle]) -> None:
        self._handles = handles

    async def __aiter__(self) -> AsyncIterator[ports.JobHandle]:
        for handle in self._handles:
            yield handle


class ListReports:
    def __init__(self) -> None:
        self.reports: list[RunReport] = []

    async def publish(self, report: RunReport) -> None:
        self.reports.append(report)


class LosslessOnly:
    async def get_stream(self, track_id: str, quality: Quality) -> StreamInfo:
        if quality is not Quality.LOSSLESS:
            raise NotStreamableError(f"{track_id} only in LOSSLESS")
        return StreamInfo(urls=("https://cdn/1",), codec="flac", extension="flac", quality=quality)


class MissingTranscoder:
    def available(self) -> bool:
        return False

    async def convert(self, src: Path, dest_part: Path, options: ConversionOptions) -> None:
        raise AssertionError

    async def verify(self, path: Path, expected_duration: float | None = None) -> None:
        raise AssertionError


@pytest.mark.asyncio
async def test_interface_side_fakes_satisfy_ports() -> None:
    clock: ports.Clock = FixedClock()
    sink: ports.ProgressSink = ListSink()
    token = EventToken()
    cancel: ports.CancelToken = token
    handle = MemoryHandle(REQUEST)
    source: ports.JobSource = MemorySource([handle])
    reports: ports.ReportSink = ListReports()

    sink.emit(TrackStarted("req-1", ItemRef(ItemKind.TRACK, "1"), "Song"))
    token.cancel()
    await cancel.wait()
    async for job in source:
        await reports.publish(RunReport(job.request.request_id, (), clock.now(), clock.now()))
        await job.ack()
        await job.nack(requeue=True)

    assert cancel.is_cancelled()
    assert handle.acked
    assert handle.requeued is True


@pytest.mark.asyncio
async def test_download_side_fakes_satisfy_ports() -> None:
    streams: ports.StreamProvider = LosslessOnly()
    transcoder: ports.Transcoder = MissingTranscoder()

    stream = await streams.get_stream("1", Quality.LOSSLESS)

    assert stream.extension == "flac"
    assert not transcoder.available()
