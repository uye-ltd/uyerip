from collections.abc import Collection

from uyerip.services.download import DownloadPorts, download
from uyerip.services.jobs import DownloadOptions, DownloadRequest
from uyerip.services.models import ItemRef, OutcomeStatus, RunReport
from uyerip.services.ports import CancelToken, ProgressSink


def succeeded_refs(refs: Collection[ItemRef], report: RunReport) -> list[ItemRef]:
    """References without a failed outcome of their own or of a track resolved from them."""
    if report.cancelled:
        return []
    failed = {
        ref
        for outcome in report.outcomes
        if outcome.status is OutcomeStatus.FAILED
        for ref in (outcome.ref, outcome.source)
    }
    return [ref for ref in refs if ref not in failed]


async def retry_failed(
    request_id: str,
    options: DownloadOptions,
    ports: DownloadPorts,
    sink: ProgressSink,
    cancel: CancelToken,
) -> RunReport:
    """Download every reference in the failure list again and clear those that succeed.

    With no recorded failures the report is empty and nothing is downloaded.
    """
    run_blocking, ledger = ports.run_blocking, ports.ledger
    failures = await run_blocking(ledger.list_failures)
    refs = tuple(dict.fromkeys(failure.ref for failure in failures))
    if not refs:
        now = ports.clock.now()
        return RunReport(request_id, (), now, now)

    report = await download(DownloadRequest(request_id, refs, options), ports, sink, cancel)
    succeeded = [] if options.dry_run else succeeded_refs(refs, report)
    if succeeded:
        await run_blocking(ledger.clear_failures, succeeded)
    return report
