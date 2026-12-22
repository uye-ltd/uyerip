import json
import os
import re
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime, timedelta
from pathlib import Path
from typing import Final, TextIO

from uyerip.config.settings import LogSettings
from uyerip.runtime.control import new_request_id
from uyerip.services.errors import InvalidInputError, JournalError, ServiceError, StorageError
from uyerip.services.jobs import DownloadRequest, ProgressEvent, RunFinished, TrackFinished
from uyerip.services.models import SKIP_ALREADY_DOWNLOADED, OutcomeStatus
from uyerip.services.ports import ProgressSink

_ERROR_SUMMARIES: Final = {
    "AssetNotReadyError": "Tidal stream is not ready",
    "AuthRequiredError": "Tidal authentication is required",
    "InvalidInputError": "Invalid download input",
    "MediaError": "Audio processing failed",
    "NotFoundError": "Tidal item was not found",
    "NotStreamableError": "No stream is available at the allowed qualities",
    "OSError": "A file operation failed",
    "PlaybackDeniedError": "Tidal client is not allowed to play streams",
    "RunCancelledError": "Download was cancelled",
    "SpotifyApiError": "Spotify request failed",
    "SpotifyAuthRequiredError": "Spotify setup or login is required",
    "StorageError": "Local storage operation failed",
    "TidalApiError": "Tidal request failed",
    "ToolMissingError": "An external download tool is missing",
}


def _safe_error(kind: str | None, fallback: str) -> tuple[str, str]:
    if kind is not None and kind in _ERROR_SUMMARIES:
        return kind, _ERROR_SUMMARIES[kind]
    return "UnknownError", fallback


def journal_dir(settings: LogSettings) -> Path:
    """Locate per-request download journals."""
    return settings.resolved_dir / "downloads"


def _journal_path(settings: LogSettings, request_id: str) -> Path:
    if re.fullmatch(r"[a-zA-Z0-9_-]{1,128}", request_id) is None:
        raise InvalidInputError("Invalid download request ID")
    return journal_dir(settings) / f"{request_id}.jsonl"


def _cutoff(settings: LogSettings, now: datetime) -> float:
    return (now - timedelta(days=settings.download_retention_days)).timestamp()


def _write(file: TextIO, record: dict[str, object]) -> None:
    try:
        file.write(json.dumps(record, ensure_ascii=True) + "\n")
        file.flush()
        os.fsync(file.fileno())
    except OSError as error:
        raise JournalError(f"Cannot write download journal {file.name}") from error


class JournalSink:
    """Persist completed outcomes before forwarding progress."""

    def __init__(self, file: TextIO, sink: ProgressSink) -> None:
        self._file = file
        self._sink = sink

    def emit(self, event: ProgressEvent) -> None:
        """Save safe outcome fields and forward the progress event."""
        match event:
            case TrackFinished(outcome=outcome):
                reason = (
                    SKIP_ALREADY_DOWNLOADED if outcome.reason == SKIP_ALREADY_DOWNLOADED else None
                )
                error_kind = None
                if outcome.status is OutcomeStatus.FAILED:
                    error_kind, reason = _safe_error(outcome.error_kind, "Track download failed")
                _write(
                    self._file,
                    {
                        "type": "track_finished",
                        "ref": str(outcome.ref),
                        "source": None if outcome.source is None else str(outcome.source),
                        "status": outcome.status.value,
                        "reason": reason,
                        "error_kind": error_kind,
                        "path": None if outcome.path is None else str(outcome.path),
                        "extra_paths": [str(path) for path in outcome.extra_paths],
                        "quality": None if outcome.quality is None else outcome.quality.value,
                    },
                )
            case RunFinished(report=report):
                _write(
                    self._file,
                    {
                        "type": "run_finished",
                        "finished_at": report.finished_at.isoformat(),
                        "cancelled": report.cancelled,
                        "downloaded": report.downloaded,
                        "skipped": report.skipped,
                        "failed": report.failed,
                        "renames": [
                            {"from": str(old), "to": str(new)} for old, new in report.renames
                        ],
                    },
                )
        self._sink.emit(event)


@contextmanager
def record_attempt(
    settings: LogSettings, request: DownloadRequest, now: datetime, sink: ProgressSink
) -> Iterator[JournalSink]:
    """Create a durable request record before handing control to the downloader."""
    path = _journal_path(settings, request.request_id)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        for previous in path.parent.glob("*.jsonl"):
            try:
                if previous.is_file() and previous.stat().st_mtime < _cutoff(settings, now):
                    previous.unlink()
            except FileNotFoundError:
                continue
        try:
            file = path.open("x", encoding="utf-8")
        except FileExistsError:
            path = path.with_suffix(f".{new_request_id()}.jsonl")
            file = path.open("x", encoding="utf-8")
    except OSError as error:
        raise JournalError(f"Cannot access download journal {path}") from error
    with file:
        _write(
            file,
            {
                "type": "request",
                "started_at": now.isoformat(),
                "request": request.to_dict(),
            },
        )
        try:
            yield JournalSink(file, sink)
        except JournalError:
            raise
        except ServiceError as error:
            kind, reason = _safe_error(type(error).__name__, "Download run failed")
            _write(file, {"type": "run_aborted", "error": kind, "reason": reason})
            raise


def load_attempt(settings: LogSettings, request_id: str, now: datetime) -> DownloadRequest:
    """Load a retained request from its journal's first complete record."""
    path = _journal_path(settings, request_id)
    candidates = _retained_attempts(path, _cutoff(settings, now))

    for _, candidate in sorted(candidates, reverse=True):
        try:
            with candidate.open("rb") as file:
                first = file.readline()
            request = _read_header(first, request_id)
        except InvalidInputError, OSError, KeyError, TypeError, ValueError:
            continue
        return request

    if candidates:
        raise StorageError(f"Invalid or unreadable download journal for {request_id}")
    raise InvalidInputError(f"No retained download request {request_id}")


def _retained_attempts(path: Path, cutoff: float) -> list[tuple[int, Path]]:
    candidates: list[tuple[int, Path]] = []
    try:
        for candidate in (path, *path.parent.glob(f"{path.stem}.*.jsonl")):
            if candidate.is_symlink():
                continue
            try:
                status = candidate.stat()
            except FileNotFoundError:
                continue
            if status.st_mtime >= cutoff and candidate.is_file():
                candidates.append((status.st_mtime_ns, candidate))
    except OSError as error:
        raise StorageError(f"Cannot read download journals in {path.parent}") from error
    return candidates


def _read_header(first: bytes, request_id: str) -> DownloadRequest:
    record = json.loads(first)
    if not first.endswith(b"\n") or record["type"] != "request":
        raise ValueError
    request = DownloadRequest.from_dict(record["request"])
    if request.request_id != request_id:
        raise ValueError
    return request
