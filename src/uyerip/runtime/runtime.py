import asyncio
from collections.abc import Collection, Sequence
from contextlib import AsyncExitStack
from dataclasses import dataclass
from types import TracebackType
from typing import Self

import httpx

from uyerip.adapters.artwork import TidalArtwork, save_cover
from uyerip.adapters.fetch import HttpAudioFetcher
from uyerip.adapters.ffmpeg import FfmpegTranscoder
from uyerip.adapters.ledger import NullLedger, SqliteLedger
from uyerip.adapters.lyrics import write_lrc
from uyerip.adapters.session_store import JsonSessionStore
from uyerip.adapters.tagging import MutagenTagger
from uyerip.adapters.tidal.auth import TidalAuth
from uyerip.adapters.tidal.catalog import TidalCatalog
from uyerip.adapters.tidal.desktop import import_desktop_session
from uyerip.adapters.tidal.http import RetryPolicy, TidalApi, TidalHttp, build_client
from uyerip.adapters.tidal.limiter import TokenBucket
from uyerip.adapters.tidal.session import TidalSessionManager
from uyerip.adapters.tidal.streams import TidalStreams
from uyerip.config import Settings
from uyerip.runtime.control import SystemClock, new_request_id
from uyerip.runtime.options import OptionOverrides, default_options, resolve_options
from uyerip.services import auth, download, failed, history, search
from uyerip.services.auth import AuthStatus
from uyerip.services.download import DownloadPorts
from uyerip.services.jobs import DownloadOptions, DownloadRequest
from uyerip.services.models import (
    DeviceLogin,
    DownloadRecord,
    FailureRecord,
    ItemKind,
    ItemRef,
    RunReport,
    SearchHit,
    TidalSession,
)
from uyerip.services.ports import CancelToken, Clock, Ledger, ProgressSink


@dataclass(frozen=True, slots=True)
class _Tidal:
    """Tidal adapters that share one HTTP client and session."""

    auth: TidalAuth
    catalog: TidalCatalog
    streams: TidalStreams


class Runtime:
    """Settings wired into adapters and use cases; an async context manager.

    Resources (HTTP client, history database) are created on first use and released on exit.
    A client passed in by the caller is not closed.
    """

    def __init__(
        self,
        settings: Settings,
        *,
        client: httpx.AsyncClient | None = None,
        clock: Clock | None = None,
    ) -> None:
        self.settings = settings
        self.clock: Clock = clock or SystemClock()
        self.store = JsonSessionStore(settings.tidal.resolved_session_file)
        self._client = client
        self._tidal: _Tidal | None = None
        self._ledger: Ledger | None = None
        self._stack = AsyncExitStack()

    async def __aenter__(self) -> Self:
        await self._stack.__aenter__()
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        await self._stack.__aexit__(exc_type, exc, traceback)

    def default_options(self) -> DownloadOptions:
        """Return the download options that the settings define."""
        return default_options(self.settings)

    def options(self, overrides: OptionOverrides | None = None) -> DownloadOptions:
        """Return the default options with per-run overrides applied."""
        return resolve_options(self.settings, overrides)

    def new_request(
        self, refs: Sequence[ItemRef], options: DownloadOptions | None = None
    ) -> DownloadRequest:
        """Create a request with a fresh ID; options default to the settings."""
        return DownloadRequest(
            new_request_id(),
            tuple(refs),
            options if options is not None else self.default_options(),
        )

    def request_from_dict(self, data: object) -> DownloadRequest:
        """Validate a serialized request; missing options take the settings' values."""
        return DownloadRequest.from_dict(data, self.default_options())

    async def execute(
        self, request: DownloadRequest, sink: ProgressSink, cancel: CancelToken
    ) -> RunReport:
        """Download a request and return its report."""
        ports = self._ports(use_db=request.options.use_db)
        return await download.download(request, ports, sink, cancel)

    async def retry_failed(
        self,
        options: DownloadOptions,
        sink: ProgressSink,
        cancel: CancelToken,
        request_id: str | None = None,
    ) -> RunReport:
        """Download every recorded failure again."""
        ports = self._ports(use_db=True)
        return await failed.retry_failed(
            request_id or new_request_id(), options, ports, sink, cancel
        )

    async def search(self, kind: ItemKind, query: str, limit: int) -> Sequence[SearchHit]:
        """Search the catalog."""
        return await search.search(self._tidal_stack().catalog, kind, query, limit)

    async def history(self, limit: int | None = None) -> Sequence[DownloadRecord]:
        """Return downloads, newest first."""
        return await asyncio.to_thread(history.list_history, self._history_ledger(), limit)

    async def forget(self, track_ids: Collection[str]) -> int:
        """Remove tracks from the history; returns how many were removed."""
        return await asyncio.to_thread(history.forget, self._history_ledger(), track_ids)

    async def failures(self) -> Sequence[FailureRecord]:
        """Return recorded failures, newest first."""
        return await asyncio.to_thread(history.list_failures, self._history_ledger())

    async def clear_failures(self, refs: Collection[ItemRef] | None = None) -> int:
        """Remove the given failures, or all; returns how many were removed."""
        return await asyncio.to_thread(history.clear_failures, self._history_ledger(), refs)

    async def start_login(self) -> DeviceLogin:
        """Start a device-code login."""
        return await auth.start_login(self._tidal_stack().auth)

    async def wait_for_login(self, login: DeviceLogin, cancel: CancelToken) -> TidalSession:
        """Wait until the user approves the login and store the session."""
        return await auth.wait_for_login(
            self._tidal_stack().auth, login, self.store, self.clock, cancel
        )

    async def import_desktop(self) -> TidalSession:
        """Import and store the session of the Tidal Desktop app."""
        return await auth.import_desktop(
            lambda: import_desktop_session(now=self.clock.now),
            self._tidal_stack().auth.complete_session,
            self.store,
        )

    async def auth_status(self) -> AuthStatus:
        """Describe the stored session."""
        return await asyncio.to_thread(auth.status, self.store, self.clock)

    async def logout(self) -> bool:
        """Remove the stored session; returns whether there was one."""
        return await asyncio.to_thread(auth.logout, self.store)

    def _shared_client(self) -> httpx.AsyncClient:
        if self._client is None:
            downloads = self.settings.downloads
            self._client = build_client(
                connect_timeout=downloads.connect_timeout, read_timeout=downloads.read_timeout
            )
            self._stack.push_async_callback(self._client.aclose)
        return self._client

    def _retry(self) -> RetryPolicy:
        return RetryPolicy(max_retries=self.settings.downloads.max_retries, now=self.clock.now)

    def _tidal_stack(self) -> _Tidal:
        if self._tidal is None:
            settings = self.settings
            http = TidalHttp(
                self._shared_client(),
                retry=self._retry(),
                limiter=TokenBucket(settings.downloads.requests_per_minute),
            )
            credentials = settings.tidal
            tidal_auth = TidalAuth(
                http,
                client_id=credentials.client_id.get_secret_value()
                if credentials.client_id
                else None,
                client_secret=(
                    credentials.client_secret.get_secret_value()
                    if credentials.client_secret
                    else None
                ),
                now=self.clock.now,
            )
            sessions = TidalSessionManager(
                self.store,
                tidal_auth,
                self.store.lock,
                now=self.clock.now,
            )
            api = TidalApi(http, sessions, country_code=credentials.country_code)
            self._tidal = _Tidal(tidal_auth, TidalCatalog(api), TidalStreams(api))
        return self._tidal

    def _history_ledger(self) -> Ledger:
        if self._ledger is None:
            if self.settings.database.enabled:
                ledger = SqliteLedger(self.settings.database.resolved_path)
                self._stack.callback(ledger.close)
                self._ledger = ledger
            else:
                self._ledger = NullLedger()
        return self._ledger

    def _ports(self, *, use_db: bool) -> DownloadPorts:
        tidal = self._tidal_stack()
        client = self._shared_client()
        return DownloadPorts(
            catalog=tidal.catalog,
            streams=tidal.streams,
            fetcher=HttpAudioFetcher(client, retry=self._retry()),
            artwork=TidalArtwork(client, retry=self._retry()),
            tagger=MutagenTagger(),
            ledger=self._history_ledger() if use_db else NullLedger(),
            transcoder=FfmpegTranscoder(self.settings.conversion.ffmpeg_path),
            clock=self.clock,
            write_lrc=write_lrc,
            save_cover=save_cover,
        )


def build_runtime(
    settings: Settings,
    *,
    client: httpx.AsyncClient | None = None,
    clock: Clock | None = None,
) -> Runtime:
    """Create a runtime for the settings; use it as an async context manager."""
    return Runtime(settings, client=client, clock=clock)
