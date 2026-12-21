from collections.abc import Awaitable, Callable
from types import TracebackType
from typing import Final, Self

from rich.console import Console
from rich.markup import escape
from rich.progress import BarColumn, Progress, TaskID, TaskProgressColumn, TextColumn
from rich.table import Table
from structlog.contextvars import bound_contextvars

from uyerip.cli.context import AppContext
from uyerip.services.jobs import (
    ItemResolved,
    ProgressEvent,
    RunFinished,
    TrackFinished,
    TrackProgress,
    TrackStarted,
)
from uyerip.services.models import ItemRef, OutcomeStatus, RunReport, TrackOutcome
from uyerip.services.ports import ProgressSink
from uyerip.utils.console import build_console
from uyerip.utils.output import OutputFormat, echo_json
from uyerip.utils.progress import generate_progress_bar

STATUS_STYLES: Final = {
    OutcomeStatus.DOWNLOADED: "green",
    OutcomeStatus.SKIPPED: "dim",
    OutcomeStatus.FAILED: "red",
    OutcomeStatus.PLANNED: "cyan",
}


class RichProgressSink:
    """`ProgressSink` that draws an overall bar and one bar per active track on a console.

    Use it as a context manager. It draws nothing when `enabled` is false.
    """

    def __init__(self, console: Console, *, enabled: bool) -> None:
        self._enabled = enabled
        self._progress: Progress = generate_progress_bar(
            TextColumn("{task.description}"),
            BarColumn(),
            TaskProgressColumn(),
            console=console,
            transient=True,
            disable=not enabled,
        )
        self._overall: TaskID | None = None
        self._tracks: dict[ItemRef, list[TaskID]] = {}
        self._expected = 0

    def __enter__(self) -> Self:
        self._progress.start()
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        self._progress.stop()

    def emit(self, event: ProgressEvent) -> None:
        """Update the bars for one event."""
        if not self._enabled:
            return
        match event:
            case ItemResolved(track_count=count):
                self._expect(count)
            case TrackStarted(ref=ref, title=title):
                self._tracks.setdefault(ref, []).append(
                    self._progress.add_task(escape(title), total=None)
                )
            case TrackProgress(ref=ref, received=received, total=total):
                self._advance_track(ref, received, total)
            case TrackFinished(outcome=outcome):
                self._finish_track(outcome)
            case RunFinished():
                pass

    def _expect(self, count: int) -> None:
        self._expected += count
        if self._overall is None:
            self._overall = self._progress.add_task("Tracks", total=self._expected)
        else:
            self._progress.update(self._overall, total=self._expected)

    def _advance_track(self, ref: ItemRef, received: int, total: int | None) -> None:
        tasks = self._tracks.get(ref)
        if tasks:
            self._progress.update(tasks[-1], completed=received, total=total)

    def _finish_track(self, outcome: TrackOutcome) -> None:
        tasks = self._tracks.get(outcome.ref)
        if tasks:
            self._progress.remove_task(tasks.pop())
            if not tasks:
                del self._tracks[outcome.ref]
        if self._overall is not None:
            self._progress.advance(self._overall)


def progress_enabled(console: Console, *, json_output: bool) -> bool:
    """Whether to draw progress bars: text output on an interactive, non-quiet terminal."""
    return not json_output and not console.quiet and console.is_terminal


def report_table(report: RunReport) -> Table:
    """Build the table of outcomes."""
    table = Table(show_header=True, header_style="bold")
    table.add_column("Status")
    table.add_column("Track")
    table.add_column("Quality")
    table.add_column("Paths and details", overflow="fold")
    for outcome in report.outcomes:
        style = STATUS_STYLES[outcome.status]
        paths = (outcome.path, *outcome.extra_paths)
        lines = [escape(str(path)) for path in paths if path is not None]
        if outcome.reason:
            lines.append(escape(outcome.reason))
        lines.extend(f"[yellow]{escape(w)}[/]" for w in outcome.warnings)
        table.add_row(
            f"[{style}]{outcome.status.value}[/]",
            escape(outcome.title),
            "" if outcome.quality is None else outcome.quality.value,
            "\n".join(lines),
        )
    return table


def summary_line(report: RunReport) -> str:
    """Summarize counts, cancellation, and duration in one line."""
    parts = [
        f"{report.downloaded} downloaded",
        f"{report.skipped} skipped",
        f"{report.failed} failed",
    ]
    if report.planned:
        parts.insert(0, f"{report.planned} planned")
    text = ", ".join(parts)
    if report.cancelled:
        text += " (cancelled)"
    return f"{text} in {report.duration.total_seconds():.1f}s"


def render_report(console: Console, report: RunReport) -> None:
    """Print the outcome table and the summary line."""
    if report.outcomes:
        console.print(report_table(report))
    for old, new in report.renames:
        console.print(f"Renamed {escape(str(old))} → {escape(str(new))}")
    console.print(summary_line(report))


async def run_with_progress(
    app_context: AppContext,
    request_id: str,
    execute: Callable[[ProgressSink], Awaitable[RunReport]],
) -> RunReport:
    """Run `execute` with request-scoped logging and bars on stderr (when they are enabled)."""
    console = build_console(app_context.settings.console, stderr=True)
    enabled = progress_enabled(console, json_output=app_context.output_format == OutputFormat.json)
    with (
        bound_contextvars(request_id=request_id),
        RichProgressSink(console, enabled=enabled) as sink,
    ):
        return await execute(sink)


def render_run(app_context: AppContext, report: RunReport) -> None:
    """Print a report as JSON on stdout or as a table."""
    if app_context.output_format == OutputFormat.json:
        echo_json(report.to_dict())
    else:
        render_report(app_context.console, report)
        app_context.console.print(f"Request ID: {escape(report.request_id)}")
