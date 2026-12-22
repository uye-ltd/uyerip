import asyncio
from collections.abc import Callable, Sequence
from contextlib import AsyncExitStack
from dataclasses import dataclass, replace
from pathlib import Path
from types import TracebackType
from typing import Self

import httpx
from pydantic import SecretStr

from uyerip.adapters.artwork import TidalArtwork, save_cover
from uyerip.adapters.fetch import HttpAudioFetcher
from uyerip.adapters.ffmpeg import FfmpegTranscoder
from uyerip.adapters.files import run_file_mutation
from uyerip.adapters.library_store import FileLibraryStore
from uyerip.adapters.session_store import SPOTIFY_SESSIONS, TIDAL_SESSIONS, JsonSessionStore
from uyerip.adapters.spotify.auth import AppTokens, SpotifyAuth
from uyerip.adapters.spotify.catalog import SpotifyWebCatalog
from uyerip.adapters.spotify.embed import SpotifyEmbed
from uyerip.adapters.spotify.http import SpotifyApi, SpotifyHttp
from uyerip.adapters.spotify.login import LoopbackListener
from uyerip.adapters.spotify.session import SpotifySessionManager
from uyerip.adapters.tagging import MutagenTagger, read_identity
from uyerip.adapters.tidal.auth import TidalAuth
from uyerip.adapters.tidal.catalog import TidalCatalog
from uyerip.adapters.tidal.desktop import import_desktop_session
from uyerip.adapters.tidal.http import OPEN_API_URL, TidalApi, TidalHttp, build_client
from uyerip.adapters.tidal.limiter import TokenBucket
from uyerip.adapters.tidal.session import REFRESH_MARGIN, TidalSessionManager
from uyerip.adapters.tidal.streams import TidalStreams
from uyerip.adapters.transfer import RetryPolicy
from uyerip.config import Settings
from uyerip.runtime.control import SystemClock, new_request_id
from uyerip.runtime.journal import load_attempt, record_attempt
from uyerip.runtime.options import OptionOverrides, default_options, resolve_options
from uyerip.services import auth, download, history, search
from uyerip.services.auth import AuthStatus, SpotifyAuthStatus
from uyerip.services.download import DownloadPorts
from uyerip.services.errors import SPOTIFY_SETUP_HINT, SpotifyAuthRequiredError
from uyerip.services.history import HistoryEntry
from uyerip.services.jobs import DownloadOptions, DownloadRequest
from uyerip.services.models import (
    DeviceLogin,
    ItemKind,
    ItemRef,
    RunReport,
    SearchHit,
    SpotifySession,
    TidalSession,
)
from uyerip.services.ports import CancelToken, Clock, ProgressSink


@dataclass(frozen=True, slots=True)
class _Tidal:
    """Tidal adapters that share one HTTP client and session."""

    auth: TidalAuth
    catalog: TidalCatalog
    streams: TidalStreams


@dataclass(frozen=True, slots=True)
class _Spotify:
    """Spotify adapters of one client ID."""

    auth: SpotifyAuth
    catalog: SpotifyWebCatalog


def _secret(value: SecretStr | None) -> str | None:
    return value.get_secret_value() if value else None


class Runtime:
    """Settings wired into adapters and use cases; an async context manager.

    The HTTP client is created on first use and released on exit.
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
        self.store = JsonSessionStore(settings.tidal.resolved_session_file, TIDAL_SESSIONS)
        self.spotify_store = JsonSessionStore(
            settings.spotify.resolved_session_file, SPOTIFY_SESSIONS
        )
        self._client = client
        self._tidal: _Tidal | None = None
        self._spotify: _Spotify | None = None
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
        if request.options.dry_run:
            return await download.download(request, self._ports(), sink, cancel)
        root = request.options.output_dir or Path()
        request = replace(request, options=replace(request.options, output_dir=root.absolute()))
        with record_attempt(self.settings.log, request, self.clock.now(), sink) as journal:
            return await download.download(request, self._ports(), journal, cancel)

    async def retry_request(
        self,
        request_id: str,
        *,
        output_dir: Path | None = None,
        force: bool = False,
        dry_run: bool = False,
    ) -> DownloadRequest:
        """Rebuild a retained request with a fresh ID and per-attempt overrides."""
        saved = await asyncio.to_thread(
            load_attempt, self.settings.log, request_id, self.clock.now()
        )
        options = replace(
            saved.options,
            output_dir=output_dir if output_dir is not None else saved.options.output_dir,
            force=force,
            dry_run=dry_run,
        )
        return self.new_request(saved.refs, options)

    async def search(self, kind: ItemKind, query: str, limit: int) -> Sequence[SearchHit]:
        """Search the catalog."""
        return await search.search(self._tidal_stack().catalog, kind, query, limit)

    async def history(
        self, limit: int | None = None, *, output_dir: Path | None = None
    ) -> Sequence[HistoryEntry]:
        """Return tagged audio files from the chosen download root, newest first."""
        root = output_dir if output_dir is not None else self.settings.downloads.folder
        return await history.scan(FileLibraryStore(read_identity), root, limit)

    async def start_login(self) -> DeviceLogin:
        """Start a device-code login."""
        return await auth.start_login(self._tidal_stack().auth)

    async def wait_for_login(self, login: DeviceLogin, cancel: CancelToken) -> TidalSession:
        """Wait until the user approves the login and store the session."""
        return await auth.wait_for_login(
            self._tidal_stack().auth, login, self.store.save_locked, self.clock, cancel
        )

    async def import_desktop(self) -> TidalSession:
        """Import and store the session of the Tidal Desktop app."""
        return await auth.import_desktop(
            lambda: asyncio.to_thread(import_desktop_session, now=self.clock.now),
            self._tidal_stack().auth,
            self.store.save_locked,
            self.clock,
            margin=REFRESH_MARGIN,
        )

    async def auth_status(self) -> AuthStatus:
        """Describe the stored session."""
        return await asyncio.to_thread(auth.status, self.store, self.clock)

    async def logout(self) -> bool:
        """Remove the stored session; returns whether there was one."""
        return await auth.logout(self.store.clear_locked)

    async def spotify_login(
        self, show: Callable[[str], None], cancel: CancelToken
    ) -> SpotifySession:
        """Log in to Spotify and store the session; `show` receives the authorization URL."""
        spotify = self._spotify_stack()
        if spotify is None:
            raise SpotifyAuthRequiredError(f"Spotify is not configured: {SPOTIFY_SETUP_HINT}")
        listener = LoopbackListener(self.settings.spotify.callback_port)
        return await auth.spotify_login(
            spotify.auth, listener, show, self.spotify_store.save_locked, cancel
        )

    async def spotify_status(self) -> SpotifyAuthStatus:
        """Describe the stored Spotify session."""
        return await asyncio.to_thread(auth.spotify_status, self.spotify_store, self.clock)

    async def spotify_logout(self) -> bool:
        """Remove the stored Spotify session; returns whether there was one."""
        return await auth.logout(self.spotify_store.clear_locked)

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
                client_id=_secret(credentials.client_id),
                client_secret=_secret(credentials.client_secret),
                now=self.clock.now,
            )
            sessions = TidalSessionManager(
                self.store,
                tidal_auth,
                self.store.lock,
                now=self.clock.now,
            )
            api = TidalApi(http, sessions, country_code=credentials.country_code)
            open_api = TidalApi(
                http,
                sessions,
                country_code=credentials.country_code,
                base_url=OPEN_API_URL,
            )
            catalog = TidalCatalog(api, open_api)
            self._tidal = _Tidal(tidal_auth, catalog, TidalStreams(api))
        return self._tidal

    def _spotify_stack(self) -> _Spotify | None:
        """Build the Spotify adapters; None without a client ID."""
        credentials = self.settings.spotify
        client_id = _secret(credentials.client_id)
        if self._spotify is None and client_id is not None:
            client_secret = _secret(credentials.client_secret)
            http = SpotifyHttp(
                self._shared_client(),
                retry=self._retry(),
                limiter=TokenBucket(self.settings.downloads.requests_per_minute),
            )
            spotify_auth = SpotifyAuth(
                http, client_id=client_id, client_secret=client_secret, now=self.clock.now
            )
            sessions = SpotifySessionManager(
                self.spotify_store, spotify_auth, self.spotify_store.lock, now=self.clock.now
            )
            app = (
                SpotifyApi(http, AppTokens(spotify_auth.app_token, now=self.clock.now))
                if client_secret is not None
                else None
            )
            catalog = SpotifyWebCatalog(SpotifyApi(http, sessions), app, SpotifyEmbed(http))
            self._spotify = _Spotify(spotify_auth, catalog)
        return self._spotify

    def _ports(self) -> DownloadPorts:
        tidal = self._tidal_stack()
        spotify = self._spotify_stack()
        client = self._shared_client()
        return DownloadPorts(
            catalog=tidal.catalog,
            streams=tidal.streams,
            fetcher=HttpAudioFetcher(client, retry=self._retry()),
            artwork=TidalArtwork(client, retry=self._retry()),
            tagger=MutagenTagger(),
            transcoder=FfmpegTranscoder(self.settings.conversion.ffmpeg_path),
            clock=self.clock,
            library=FileLibraryStore(read_identity),
            save_cover=save_cover,
            spotify=None if spotify is None else spotify.catalog,
            run_blocking=run_file_mutation,
        )


def build_runtime(
    settings: Settings,
    *,
    client: httpx.AsyncClient | None = None,
    clock: Clock | None = None,
) -> Runtime:
    """Create a runtime for the settings; use it as an async context manager."""
    return Runtime(settings, client=client, clock=clock)
