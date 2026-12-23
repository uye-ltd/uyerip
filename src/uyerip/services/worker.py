import logging
from collections.abc import Awaitable, Callable
from contextlib import suppress
from dataclasses import dataclass
from typing import Final

from uyerip.services.concurrency import until_cancelled
from uyerip.services.errors import (
    AuthRequiredError,
    InvalidInputError,
    JournalError,
    NotFoundError,
    NotStreamableError,
    PlaybackDeniedError,
    RunCancelledError,
    SpotifyApiError,
    TidalApiError,
    ToolMissingError,
)
from uyerip.services.jobs import DownloadRequest
from uyerip.services.models import OutcomeStatus, RunReport, TrackOutcome
from uyerip.services.ports import CancelToken, Clock, JobHandle, JobSource, ReportSink

# Errors that another attempt, possibly on another worker, may not meet again.
TRANSIENT_ERRORS: Final = (
    TidalApiError,
    SpotifyApiError,
    AuthRequiredError,
    ToolMissingError,
    JournalError,
    OSError,
)

# Errors that retrying the same request cannot fix.
REQUEST_ERRORS: Final = (InvalidInputError, NotFoundError, NotStreamableError)

_logger = logging.getLogger(__name__)

type Execute = Callable[[DownloadRequest], Awaitable[RunReport]]


@dataclass(slots=True)
class WorkerStats:
    """Counts of how jobs ended."""

    acked: int = 0
    requeued: int = 0
    rejected: int = 0
    transport_errors: int = 0


async def serve(
    jobs: JobSource,
    execute: Execute,
    reports: ReportSink,
    cancel: CancelToken,
    clock: Clock,
) -> WorkerStats:
    """Execute jobs until the source closes or `cancel` is set; publish a report for each.

    Completed runs, including those with failed tracks, are acked. Requests that cannot succeed
    (`REQUEST_ERRORS`) are acked with a failure report when the request can be read. Transient
    errors and cancelled runs are requeued. Playback denial and unexpected errors are rejected.
    Failed publish, ack, and nack calls count as transport errors. A failed publish triggers
    requeue. Errors retrieving jobs from the source propagate.
    """
    stats = WorkerStats()
    iterator = aiter(jobs)
    while not cancel.is_cancelled():
        try:
            handle = await until_cancelled(anext(iterator), cancel)
        except StopAsyncIteration, RunCancelledError:
            break
        await _handle(handle, execute, reports, clock, stats)
    return stats


async def _handle(
    handle: JobHandle,
    execute: Execute,
    reports: ReportSink,
    clock: Clock,
    stats: WorkerStats,
) -> None:
    report: RunReport | None
    try:
        report = await execute(handle.request)
    except REQUEST_ERRORS as error:
        report = _failure_report(handle, error, clock)
    except PlaybackDeniedError:
        await _nack(handle, stats, requeue=False)
        return
    except (*TRANSIENT_ERRORS, RunCancelledError):
        await _nack(handle, stats, requeue=True)
        return
    # A job must never stop the worker; the transport dead-letters rejected jobs.
    except Exception:
        _logger.exception("Rejected a job after an unexpected error")
        await _nack(handle, stats, requeue=False)
        return

    if report is not None:
        if report.cancelled:
            await _nack(handle, stats, requeue=True)
            return
        if not await _publish(reports, report, stats):
            await _nack(handle, stats, requeue=True)
            return
    with suppress(Exception):
        await handle.ack()
        stats.acked += 1
        return
    stats.transport_errors += 1


async def _publish(reports: ReportSink, report: RunReport, stats: WorkerStats) -> bool:
    with suppress(Exception):
        await reports.publish(report)
        return True
    stats.transport_errors += 1
    return False


async def _nack(handle: JobHandle, stats: WorkerStats, *, requeue: bool) -> None:
    with suppress(Exception):
        await handle.nack(requeue=requeue)
        if requeue:
            stats.requeued += 1
        else:
            stats.rejected += 1
        return
    stats.transport_errors += 1


def _failure_report(handle: JobHandle, error: Exception, clock: Clock) -> RunReport | None:
    try:
        request = handle.request
    except InvalidInputError:
        return None
    now = clock.now()
    outcomes = tuple(
        TrackOutcome(
            ref,
            str(ref),
            OutcomeStatus.FAILED,
            reason=str(error),
            source=ref,
            error_kind=type(error).__name__,
        )
        for ref in request.refs
    )
    return RunReport(request.request_id, outcomes, now, now)
