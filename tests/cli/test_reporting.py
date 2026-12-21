import io
from datetime import timedelta

import structlog
from rich.console import Console

from tests.cli.conftest import NOW, make_report, outcome
from uyerip.cli.context import AppContext
from uyerip.cli.reporting import (
    RichProgressSink,
    progress_enabled,
    render_report,
    report_table,
    run_with_progress,
    summary_line,
)
from uyerip.config import Settings
from uyerip.runtime import build_runtime
from uyerip.services.jobs import (
    ItemResolved,
    RunFinished,
    TrackFinished,
    TrackProgress,
    TrackStarted,
)
from uyerip.services.models import (
    ItemKind,
    ItemRef,
    OutcomeStatus,
    RunReport,
    Service,
    TrackOutcome,
)
from uyerip.services.ports import ProgressSink
from uyerip.utils.output import OutputFormat

TRACK = ItemRef(ItemKind.TRACK, "1")
OTHER = ItemRef(ItemKind.TRACK, "2")


def descriptions(sink: RichProgressSink) -> list[str]:
    return [task.description for task in sink._progress.tasks]


def terminal() -> Console:
    return Console(file=io.StringIO(), force_terminal=True, width=100)


def test_sink_tracks_overall_and_active_tracks() -> None:
    with RichProgressSink(terminal(), enabled=True) as sink:
        sink.emit(ItemResolved("r", ItemRef(ItemKind.ALBUM, "9"), "Album", 2))
        sink.emit(ItemResolved("r", ItemRef(ItemKind.ALBUM, "10"), "Album 2", 1))
        sink.emit(TrackStarted("r", TRACK, "Song [x]"))
        sink.emit(TrackStarted("r", OTHER, "Song 2"))
        sink.emit(TrackProgress("r", TRACK, 50, 100))
        sink.emit(TrackProgress("r", ItemRef(ItemKind.TRACK, "3"), 5, None))
        assert descriptions(sink) == ["Tracks", "Song \\[x]", "Song 2"]
        overall, first, _ = sink._progress.tasks
        assert overall.total == 3
        assert (first.completed, first.total) == (50, 100)

        sink.emit(TrackFinished("r", outcome()))
        sink.emit(TrackFinished("r", outcome(track_id="7")))

        assert descriptions(sink) == ["Tracks", "Song 2"]
        assert sink._progress.tasks[0].completed == 2
        sink.emit(RunFinished(make_report()))


def test_sink_finishing_without_resolution_is_harmless() -> None:
    with RichProgressSink(terminal(), enabled=True) as sink:
        sink.emit(TrackFinished("r", outcome()))

        assert descriptions(sink) == []


def test_disabled_sink_draws_nothing() -> None:
    console = terminal()
    with RichProgressSink(console, enabled=False) as sink:
        sink.emit(ItemResolved("r", ItemRef(ItemKind.ALBUM, "9"), "Album", 2))
        sink.emit(TrackStarted("r", TRACK, "Song"))

        assert descriptions(sink) == []


def test_progress_is_enabled_only_on_a_text_terminal() -> None:
    assert progress_enabled(terminal(), json_output=False)
    assert not progress_enabled(terminal(), json_output=True)
    assert not progress_enabled(
        Console(file=io.StringIO(), force_terminal=False), json_output=False
    )
    assert not progress_enabled(Console(force_terminal=True, quiet=True), json_output=False)


def test_report_table_shows_reason_for_failures_and_path_otherwise() -> None:
    report = make_report(
        outcome(),
        outcome(OutcomeStatus.FAILED, "2", "Broken", "no stream"),
        outcome(OutcomeStatus.PLANNED, "3"),
    )
    console = Console(file=io.StringIO(), width=120)

    console.print(report_table(report))

    text = console.file.getvalue()  # type: ignore[attr-defined]
    assert "no stream" in text
    assert "/music/3.flac" in text
    assert "/music/2.flac" not in text


def test_summary_line_counts_planned_and_cancelled() -> None:
    report = RunReport(
        "r",
        (outcome(OutcomeStatus.PLANNED), outcome(OutcomeStatus.SKIPPED, "2")),
        NOW,
        NOW + timedelta(seconds=2.5),
        cancelled=True,
    )

    assert (
        summary_line(report) == "1 planned, 0 downloaded, 1 skipped, 0 failed (cancelled) in 2.5s"
    )


def test_render_report_without_outcomes_prints_only_the_summary() -> None:
    console = Console(file=io.StringIO(), width=120)

    render_report(console, make_report())

    assert console.file.getvalue().strip() == "0 downloaded, 0 skipped, 0 failed in 0.0s"  # type: ignore[attr-defined]


async def test_run_with_progress_binds_the_request_id_and_returns_the_report() -> None:
    seen: list[object] = []

    async def execute(sink: ProgressSink) -> RunReport:
        seen.append(structlog.contextvars.get_contextvars().get("request_id"))
        sink.emit(ItemResolved("r", TRACK, "Song", 1))
        return make_report(outcome())

    app_context = AppContext(Settings(), Console(), OutputFormat.json, build_runtime)

    report = await run_with_progress(app_context, "req-1", execute)

    assert report.downloaded == 1
    assert seen == ["req-1"]
    assert "request_id" not in structlog.contextvars.get_contextvars()


def test_sink_keeps_one_bar_per_concurrent_track_of_a_ref() -> None:
    with RichProgressSink(terminal(), enabled=True) as sink:
        sink.emit(ItemResolved("r", ItemRef(ItemKind.ALBUM, "9"), "Album", 1))
        sink.emit(ItemResolved("r", ItemRef(ItemKind.ALBUM, "10"), "List", 1))
        sink.emit(TrackStarted("r", TRACK, "Song"))
        sink.emit(TrackStarted("r", TRACK, "Song"))
        assert descriptions(sink) == ["Tracks", "Song", "Song"]

        sink.emit(TrackFinished("r", outcome()))
        assert descriptions(sink) == ["Tracks", "Song"]
        sink.emit(TrackFinished("r", outcome()))

        assert descriptions(sink) == ["Tracks"]
        overall = sink._progress.tasks[0]
        assert overall.completed <= (overall.total or 0)


def test_report_shows_spotify_references_and_title_match_warnings() -> None:
    ref = ItemRef(ItemKind.ARTIST, "A000000000000000000001", Service.SPOTIFY)
    matched = TrackOutcome(
        ItemRef(ItemKind.TRACK, "1"),
        "Song",
        OutcomeStatus.PLANNED,
        warnings=("Matched by title instead of ISRC: [Live] (Tidal ID 1)",),
    )
    failed = TrackOutcome(ref, str(ref), OutcomeStatus.FAILED, reason="No match")
    console = Console(width=200, record=True, file=io.StringIO())

    render_report(console, make_report(matched, failed))

    text = console.export_text()
    assert "spotify:artist:A000000000000000000001" in text
    assert "Matched by title instead of ISRC: [Live] (Tidal ID 1)" in text
