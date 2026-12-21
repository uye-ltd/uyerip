from collections.abc import Awaitable, Callable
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
    TidalApiError,
    ToolMissingError,
)
from uyerip.services.jobs import DownloadRequest
from uyerip.services.models import OutcomeStatus, RunReport, TrackOutcome
from uyerip.services.ports import CancelToken, Clock, JobHandle, JobSource, ReportSink

# Errors that another attempt, possibly on another worker, may not meet again.
TRANSIENT_ERRORS: Final = (
    TidalApiError,
    AuthRequiredError,
    ToolMissingError,
    JournalError,
    OSError,
)

# Errors that retrying the same request cannot fix.
REQUEST_ERRORS: Final = (InvalidInputError, NotFoundError, NotStreamableError)

type Execute = Callable[[DownloadRequest], Awaitable[RunReport]]


@dataclass(slots=True)
class WorkerStats:
    """Counts of how jobs ended."""

    acked: int = 0
    requeued: int = 0
    rejected: int = 0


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
    try:
        report = await execute(handle.request)
    except REQUEST_ERRORS as error:
        await _report_failure(handle, error, reports, clock)
        stats.acked += 1
        await handle.ack()
        return
    except PlaybackDeniedError:
        stats.rejected += 1
        await handle.nack(requeue=False)
        return
    except (*TRANSIENT_ERRORS, RunCancelledError):
        stats.requeued += 1
        await handle.nack(requeue=True)
        return
    # A job must never stop the worker; the transport dead-letters rejected jobs.
    except Exception:  # noqa: BLE001
        stats.rejected += 1
        await handle.nack(requeue=False)
        return

    if report.cancelled:
        stats.requeued += 1
        await handle.nack(requeue=True)
        return
    await reports.publish(report)
    stats.acked += 1
    await handle.ack()


async def _report_failure(
    handle: JobHandle,
    error: Exception,
    reports: ReportSink,
    clock: Clock,
) -> None:
    try:
        request = handle.request
    except InvalidInputError:
        return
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
    await reports.publish(RunReport(request.request_id, outcomes, now, now))
