from collections.abc import Awaitable, Callable, Sequence
from datetime import UTC, datetime
from pathlib import Path

import pytest

from uyerip.config import ConsoleSettings, Settings
from uyerip.runtime import Runtime
from uyerip.services.auth import AuthStatus, SpotifyAuthStatus
from uyerip.services.history import HistoryEntry
from uyerip.services.jobs import DownloadOptions, DownloadRequest
from uyerip.services.models import (
    DeviceLogin,
    ItemKind,
    ItemRef,
    OutcomeStatus,
    Quality,
    RunReport,
    SearchHit,
    SpotifySession,
    TidalSession,
    TrackOutcome,
)
from uyerip.services.ports import CancelToken, ProgressSink
from uyerip.utils.console import configure_console

NOW = datetime(2026, 12, 18, 12, 0, tzinfo=UTC)
LOGIN = DeviceLogin(
    verification_url="https://link.tidal.com/ABCDE",
    user_code="ABCDE",
    device_code="device",
    interval=0.01,
    expires_at=NOW,
)
SESSION = TidalSession(
    access_token="fake-access",
    refresh_token="fake-refresh",
    expires_at=NOW,
    user_id="1001",
    country_code="US",
)
LOGGED_IN = AuthStatus(
    logged_in=True,
    user_id="1001",
    country_code="US",
    expires_at=NOW,
    has_refresh_token=True,
)


SPOTIFY_URL = "https://accounts.spotify.com/authorize?state=fake"
SPOTIFY_SESSION = SpotifySession(
    access_token="fake-access",
    refresh_token="fake-refresh",
    expires_at=NOW,
    authorized_at=NOW,
    client_id="fake-client",
)


def outcome(
    status: OutcomeStatus = OutcomeStatus.DOWNLOADED,
    track_id: str = "1",
    title: str = "Song [one]",
    reason: str | None = None,
) -> TrackOutcome:
    return TrackOutcome(
        ref=ItemRef(ItemKind.TRACK, track_id),
        title=title,
        status=status,
        reason=reason,
        path=None if status is OutcomeStatus.FAILED else Path(f"/music/{track_id}.flac"),
        quality=Quality.LOSSLESS,
        warnings=("no lyrics",) if status is OutcomeStatus.DOWNLOADED else (),
    )


def make_report(*outcomes: TrackOutcome, cancelled: bool = False) -> RunReport:
    return RunReport("rid", outcomes, NOW, NOW, cancelled)


class FakeRuntime(Runtime):
    """Runtime whose operations return canned values and record their arguments."""

    def __init__(self) -> None:
        super().__init__(Settings())
        self.report = make_report(outcome())
        self.hits: Sequence[SearchHit] = ()
        self.history_records: Sequence[HistoryEntry] = ()
        self.status = AuthStatus(logged_in=False)
        self.logged_out = True
        self.spotify = SpotifyAuthStatus(logged_in=False)
        self.error: Exception | None = None
        self.on_execute: Callable[[CancelToken], Awaitable[None]] | None = None
        self.calls: list[tuple[str, object]] = []

    async def execute(
        self, request: DownloadRequest, sink: ProgressSink, cancel: CancelToken
    ) -> RunReport:
        self.calls.append(("execute", request))
        return await self._finish(sink, cancel)

    async def retry_request(
        self,
        request_id: str,
        *,
        output_dir: Path | None = None,
        force: bool = False,
        dry_run: bool = False,
    ) -> DownloadRequest:
        self.calls.append(("retry", (request_id, output_dir, force, dry_run)))
        return self.new_request([ItemRef(ItemKind.TRACK, "1")])

    async def _finish(self, sink: ProgressSink, cancel: CancelToken) -> RunReport:
        if self.error is not None:
            raise self.error
        if self.on_execute is not None:
            await self.on_execute(cancel)
        return self.report

    async def search(self, kind: ItemKind, query: str, limit: int) -> Sequence[SearchHit]:
        self.calls.append(("search", (kind, query, limit)))
        if self.error is not None:
            raise self.error
        return self.hits

    async def history(
        self, limit: int | None = None, *, output_dir: Path | None = None
    ) -> Sequence[HistoryEntry]:
        self.calls.append(("history", (limit, output_dir)))
        return self.history_records

    async def start_login(self) -> DeviceLogin:
        if self.error is not None:
            raise self.error
        return LOGIN

    async def wait_for_login(self, login: DeviceLogin, cancel: CancelToken) -> TidalSession:
        self.calls.append(("wait_for_login", login))
        return SESSION

    async def import_desktop(self) -> TidalSession:
        self.calls.append(("import_desktop", None))
        if self.error is not None:
            raise self.error
        return SESSION

    async def auth_status(self) -> AuthStatus:
        return self.status

    async def logout(self) -> bool:
        return self.logged_out

    async def spotify_login(
        self, show: Callable[[str], None], cancel: CancelToken
    ) -> SpotifySession:
        if self.error is not None:
            raise self.error
        show(SPOTIFY_URL)
        return SPOTIFY_SESSION

    async def spotify_status(self) -> SpotifyAuthStatus:
        return self.spotify

    async def spotify_logout(self) -> bool:
        return self.logged_out

    def last_options(self) -> DownloadOptions:
        for _, value in reversed(self.calls):
            if isinstance(value, DownloadRequest):
                return value.options
            if isinstance(value, DownloadOptions):
                return value
        raise AssertionError("no download call recorded")

    def last_request(self) -> DownloadRequest:
        for _, value in reversed(self.calls):
            if isinstance(value, DownloadRequest):
                return value
        raise AssertionError("no request recorded")


@pytest.fixture
def fake(monkeypatch: pytest.MonkeyPatch) -> FakeRuntime:
    """Install a FakeRuntime as the runtime the root callback builds."""
    runtime = FakeRuntime()
    monkeypatch.setattr("uyerip.cli.app.build_runtime", lambda settings: runtime)
    return runtime


@pytest.fixture(autouse=True)
def wide_console(fresh_console: None) -> None:
    """Keep Rich tables on one line."""
    configure_console(ConsoleSettings(width=200))
