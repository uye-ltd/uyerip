import asyncio
import gc
import json
import os
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from threading import get_ident
from typing import Any

import httpx
import pytest

from uyerip.config import Settings
from uyerip.runtime import EventCancelToken, OptionOverrides, Runtime, build_runtime
from uyerip.runtime.journal import journal_dir, load_attempt, record_attempt
from uyerip.services.errors import AuthRequiredError, InvalidInputError, JournalError, StorageError
from uyerip.services.jobs import DownloadRequest, ProgressEvent, TrackFinished
from uyerip.services.models import (
    AlbumType,
    ItemKind,
    ItemRef,
    MediaIdentity,
    MediaRole,
    OutcomeStatus,
    Quality,
    TidalSession,
    TrackOutcome,
)
from uyerip.utils.log import setup_logging

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures" / "tidal"
NOW = datetime(2026, 12, 18, 12, 0, tzinfo=UTC)
SESSION = TidalSession(
    access_token="fake-access",
    refresh_token="fake-refresh",
    expires_at=datetime(2030, 1, 1, tzinfo=UTC),
    user_id="1001",
    country_code="US",
)

type Handler = Callable[[httpx.Request], httpx.Response]


class FixedClock:
    def now(self) -> datetime:
        return NOW


class Events:
    def __init__(self) -> None:
        self.events: list[ProgressEvent] = []

    def emit(self, event: ProgressEvent) -> None:
        self.events.append(event)


@pytest.fixture(autouse=True)
def require_no_ffmpeg_binary(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("uyerip.runtime.runtime.FfmpegTranscoder.available", lambda self: True)


def fixture(name: str) -> dict[str, Any]:
    data: dict[str, Any] = json.loads((FIXTURES / f"{name}.json").read_text(encoding="utf-8"))
    return data


def settings_in(tmp_path: Path, **sections: dict[str, Any]) -> Settings:
    defaults: dict[str, dict[str, Any]] = {
        "tidal": {"session_file": tmp_path / "session.json"},
        "log": {"dir": tmp_path / "logs"},
        "downloads": {"folder": tmp_path / "music", "max_retries": 0},
    }
    merged = {name: defaults.get(name, {}) | sections.get(name, {}) for name in defaults | sections}
    return Settings.model_validate(merged)


def runtime_with(settings: Settings, handler: Handler) -> Runtime:
    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    return build_runtime(settings, client=client, clock=FixedClock())


def refuse(request: httpx.Request) -> httpx.Response:
    raise AssertionError(f"unexpected request {request.url}")


def not_found(request: httpx.Request) -> httpx.Response:
    return httpx.Response(404, json={"status": 404, "userMessage": "Not found"})


async def test_auth_status_and_logout_need_no_network(tmp_path: Path) -> None:
    settings = settings_in(tmp_path)
    async with runtime_with(settings, refuse) as runtime:
        assert (await runtime.auth_status()).logged_in is False
        assert await runtime.logout() is False

        runtime.store.save(SESSION)
        status = await runtime.auth_status()
        assert (status.logged_in, status.user_id, status.expired) == (True, "1001", False)

        assert await runtime.logout() is True
        assert (await runtime.auth_status()).logged_in is False


async def test_logout_removes_corrupt_session(tmp_path: Path) -> None:
    settings = settings_in(tmp_path)
    path = tmp_path / "session.json"
    path.write_text("invalid", encoding="utf-8")
    async with runtime_with(settings, refuse) as runtime:
        assert await runtime.logout() is True
        assert not path.exists()


def watch_session_write(runtime: Runtime, monkeypatch: pytest.MonkeyPatch) -> list[str]:
    events: list[str] = []
    loop_thread = get_ident()
    save_session = runtime.store.save

    @asynccontextmanager
    async def lock() -> AsyncIterator[None]:
        events.append("acquire")
        try:
            yield
        finally:
            events.append("release")

    def save(session: TidalSession) -> None:
        assert get_ident() != loop_thread
        events.append("save")
        save_session(session)

    monkeypatch.setattr(runtime.store, "lock", lock)
    monkeypatch.setattr(runtime.store, "save", save)
    return events


async def test_login_flow_stores_the_session(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("device_authorization"):
            return httpx.Response(200, json=fixture("device_authorization"))
        assert request.url.path.endswith("/token")
        return httpx.Response(200, json=fixture("token"))

    async with runtime_with(settings_in(tmp_path), handler) as runtime:
        events = watch_session_write(runtime, monkeypatch)
        login = await runtime.start_login()
        session = await runtime.wait_for_login(login, EventCancelToken())

        assert events == ["acquire", "save", "release"]
        assert login.user_code == "ABCDE"
        assert session.user_id == "1001"
        assert session.expires_at == NOW + timedelta(seconds=604800)
        assert runtime.store.load() == session


async def test_import_desktop_completes_and_stores_the_session(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    incomplete = TidalSession(
        access_token="desktop-access",
        refresh_token=None,
        expires_at=datetime(2030, 1, 1, tzinfo=UTC),
        user_id="1001",
        country_code="XX",
    )
    loop_thread = get_ident()

    def load(*, now: Callable[[], datetime]) -> TidalSession:
        assert get_ident() != loop_thread
        assert now() == NOW
        return incomplete

    monkeypatch.setattr("uyerip.runtime.runtime.import_desktop_session", load)

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path.endswith("/sessions")
        assert request.headers["Authorization"] == "Bearer desktop-access"
        return httpx.Response(200, json=fixture("session"))

    async with runtime_with(settings_in(tmp_path), handler) as runtime:
        events = watch_session_write(runtime, monkeypatch)
        session = await runtime.import_desktop()

        assert events == ["acquire", "save", "release"]

        assert session.country_code == "US"
        assert runtime.store.load() == session


def load_expired_desktop_session(*, now: Callable[[], datetime]) -> TidalSession:
    return TidalSession(
        access_token="expired-access",
        refresh_token="desktop-refresh",
        expires_at=now() - timedelta(hours=1),
        user_id="1001",
        country_code="XX",
        client_id="desktop-client",
    )


async def test_import_desktop_refreshes_an_expired_session_first(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        "uyerip.runtime.runtime.import_desktop_session", load_expired_desktop_session
    )
    paths: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        paths.append(request.url.path)
        if request.url.path.endswith("/token"):
            return httpx.Response(200, json=fixture("token"))
        if request.headers["Authorization"] == "Bearer expired-access":
            return httpx.Response(401)
        return httpx.Response(200, json=fixture("session"))

    async with runtime_with(settings_in(tmp_path), handler) as runtime:
        session = await runtime.import_desktop()

        assert [path.rsplit("/", 1)[-1] for path in paths] == ["token", "sessions"]
        assert session.access_token == fixture("token")["access_token"]
        assert session.client_id == "desktop-client"
        assert runtime.store.load() == session


async def test_import_desktop_keeps_the_stored_session_when_refresh_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        "uyerip.runtime.runtime.import_desktop_session", load_expired_desktop_session
    )

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path.endswith("/token")
        return httpx.Response(400, json={"status": 400})

    async with runtime_with(settings_in(tmp_path), handler) as runtime:
        runtime.store.save(SESSION)

        with pytest.raises(AuthRequiredError, match="refused the refresh token"):
            await runtime.import_desktop()

        assert runtime.store.load() == SESSION


async def test_search_uses_the_stored_session(tmp_path: Path) -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        body = {"limit": 1, "offset": 0, "totalNumberOfItems": 1, "items": [fixture("album")]}
        return httpx.Response(200, json=body)

    async with runtime_with(settings_in(tmp_path), handler) as runtime:
        runtime.store.save(SESSION)

        hits = await runtime.search(ItemKind.ALBUM, "example", 1)

    assert [str(hit.ref) for hit in hits] == ["album:80000001"]
    assert seen[0].url.path.endswith("search/albums")
    assert seen[0].headers["Authorization"] == "Bearer fake-access"
    assert seen[0].url.params["countryCode"] == "US"


async def test_search_validates_input(tmp_path: Path) -> None:
    async with runtime_with(settings_in(tmp_path), refuse) as runtime:
        with pytest.raises(InvalidInputError, match="query is empty"):
            await runtime.search(ItemKind.TRACK, " ", 5)


async def test_execute_without_session_raises(tmp_path: Path) -> None:
    async with runtime_with(settings_in(tmp_path), refuse) as runtime:
        request = runtime.new_request([ItemRef(ItemKind.ALBUM, "1")])

        with pytest.raises(AuthRequiredError):
            await runtime.execute(request, Events(), EventCancelToken())


async def test_server_errors_print_no_token_or_traceback(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(500, json={"status": 500, "userMessage": "Server error"})

    settings = settings_in(tmp_path)
    setup_logging(settings.log)
    async with runtime_with(settings, handler) as runtime:
        runtime.store.save(SESSION)
        refs = [ItemRef(ItemKind.ALBUM, str(number)) for number in range(1, 7)]
        report = await runtime.execute(runtime.new_request(refs), Events(), EventCancelToken())
        await asyncio.sleep(0.05)
        gc.collect()

    assert report.failed == len(refs)
    err = capsys.readouterr().err
    assert SESSION.access_token not in err
    assert "Traceback" not in err


async def test_execute_records_request_before_network_and_redacts_messages(tmp_path: Path) -> None:
    journal = tmp_path / "logs" / "downloads" / "request.jsonl"

    def handler(request: httpx.Request) -> httpx.Response:
        header = json.loads(journal.read_text().splitlines()[0])
        assert header["request"]["refs"] == ["track:42"]
        return httpx.Response(404, json={"status": 404, "userMessage": "private-signed-url"})

    sink = Events()
    async with runtime_with(settings_in(tmp_path), handler) as runtime:
        runtime.store.save(SESSION)
        request = runtime.request_from_dict(
            {"schema_version": 1, "request_id": "request", "refs": ["track:42"]}
        )
        report = await runtime.execute(request, sink, EventCancelToken())

        assert [outcome.status for outcome in report.outcomes] == [OutcomeStatus.FAILED]
        assert sink.events
        assert await runtime.history() == []

    contents = journal.read_text()
    assert "private-signed-url" not in contents
    records = [json.loads(line) for line in contents.splitlines()]
    assert records[1]["error_kind"] == "NotFoundError"
    assert records[1]["reason"] == "Tidal item was not found"
    assert [record["type"] for record in records] == [
        "request",
        "track_finished",
        "run_finished",
    ]


def test_journal_sanitizes_unrecognized_error_categories(tmp_path: Path) -> None:
    ref = ItemRef(ItemKind.TRACK, "42")
    request = DownloadRequest("request", (ref,))
    secret = "https://example.test/stream?token=private"
    outcome = TrackOutcome(ref, "Track", OutcomeStatus.FAILED, reason=secret, error_kind=secret)
    event = TrackFinished(request.request_id, outcome)
    sink = Events()

    with record_attempt(settings_in(tmp_path).log, request, NOW, sink) as journal:
        journal.emit(event)

    contents = (tmp_path / "logs" / "downloads" / "request.jsonl").read_text()
    record = json.loads(contents.splitlines()[1])
    assert secret not in contents
    assert record["error_kind"] == "UnknownError"
    assert record["reason"] == "Track download failed"
    assert sink.events == [event]


def test_journal_preserves_reason_for_already_downloaded_track(tmp_path: Path) -> None:
    settings = settings_in(tmp_path).log
    ref = ItemRef(ItemKind.TRACK, "42")
    request = DownloadRequest("request", (ref,))
    outcome = TrackOutcome(ref, "Track", OutcomeStatus.SKIPPED, reason="already downloaded")

    with record_attempt(settings, request, NOW, Events()) as journal:
        journal.emit(TrackFinished(request.request_id, outcome))

    lines = (journal_dir(settings) / "request.jsonl").read_text(encoding="utf-8").splitlines()
    assert json.loads(lines[1])["reason"] == "already downloaded"


async def test_dry_run_never_creates_a_journal(tmp_path: Path) -> None:
    settings = settings_in(tmp_path)
    async with runtime_with(settings, not_found) as runtime:
        runtime.store.save(SESSION)
        options = runtime.options(OptionOverrides(dry_run=True))
        request = runtime.new_request([ItemRef(ItemKind.TRACK, "42")], options)

        report = await runtime.execute(request, Events(), EventCancelToken())

    assert report.failed == 1
    assert not settings.log.resolved_dir.exists()


async def test_retry_uses_retained_request_after_an_interrupted_record(tmp_path: Path) -> None:
    settings = settings_in(tmp_path, tidal={"quality": "HIGH"})
    async with runtime_with(settings, not_found) as runtime:
        runtime.store.save(SESSION)
        first = runtime.new_request([ItemRef(ItemKind.TRACK, "42")])
        await runtime.execute(first, Events(), EventCancelToken())

    path = settings.log.resolved_dir / "downloads" / f"{first.request_id}.jsonl"
    with path.open("ab") as file:
        file.write(b'{"type": "track_finished", "partial": "\xf0')

    updated = settings_in(tmp_path)
    async with runtime_with(updated, refuse) as runtime:
        retry = await runtime.retry_request(
            first.request_id, output_dir=tmp_path / "other", force=True, dry_run=True
        )

    assert retry.request_id != first.request_id
    assert retry.refs == first.refs
    assert retry.options.quality is Quality.HIGH
    assert retry.options.output_dir == tmp_path / "other"
    assert retry.options.force
    assert retry.options.dry_run


async def test_expired_journal_is_removed_when_starting_an_attempt(tmp_path: Path) -> None:
    settings = settings_in(tmp_path, log={"download_retention_days": 1})
    expired = settings.log.resolved_dir / "downloads" / "old.jsonl"
    expired.parent.mkdir(parents=True)
    expired.write_text("{}\n")
    oldest = (NOW - timedelta(days=2)).timestamp()
    os.utime(expired, (oldest, oldest))

    async with runtime_with(settings, not_found) as runtime:
        with pytest.raises(InvalidInputError, match="No retained"):
            await runtime.retry_request("old")
        with pytest.raises(InvalidInputError, match="Invalid download request ID"):
            await runtime.retry_request("../old")

        runtime.store.save(SESSION)
        request = runtime.new_request([ItemRef(ItemKind.TRACK, "42")])
        await runtime.execute(request, Events(), EventCancelToken())

    assert not expired.exists()


async def test_journal_start_failure_prevents_network_work(tmp_path: Path) -> None:
    settings = settings_in(tmp_path)
    settings.log.resolved_dir.write_text("not a directory")
    async with runtime_with(settings, refuse) as runtime:
        request = runtime.new_request([ItemRef(ItemKind.TRACK, "42")])
        with pytest.raises(JournalError, match="Cannot access download journal"):
            await runtime.execute(request, Events(), EventCancelToken())


async def test_history_returns_one_entry_per_tagged_file_in_selected_root(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = tmp_path / "custom"
    root.mkdir()
    original = root / "song.flac"
    derived = root / "song.mp3"
    for path in (original, derived, root / "untagged.flac"):
        path.touch()
    identities = {
        original: MediaIdentity(
            "1",
            "2",
            AlbumType.ALBUM,
            None,
            "album:2",
            NOW,
            Quality.LOSSLESS,
            MediaRole.ORIGINAL,
            numbered=True,
        ),
        derived: MediaIdentity(
            "1",
            "2",
            AlbumType.ALBUM,
            None,
            "album:2",
            NOW,
            Quality.LOSSLESS,
            MediaRole.CONVERTED,
            numbered=True,
        ),
    }
    monkeypatch.setattr("uyerip.runtime.runtime.read_identity", identities.get)

    async with runtime_with(settings_in(tmp_path), refuse) as runtime:
        assert await runtime.history() == []
        entries = await runtime.history(output_dir=root)
        limited = await runtime.history(1, output_dir=root)

    assert {entry.path: entry.identity for entry in entries} == identities
    assert limited == entries[:1]


async def test_journal_append_failure_cancels_pending_network_work(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fsync = os.fsync
    calls = 0
    cancelled = asyncio.Event()

    def fail_append(descriptor: int) -> None:
        nonlocal calls
        calls += 1
        if calls > 1:
            raise OSError("Disk full")
        fsync(descriptor)

    async def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/42"):
            return not_found(request)
        try:
            await asyncio.Future[None]()
        finally:
            cancelled.set()
        raise AssertionError("The second lookup should be cancelled")

    async with (
        httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client,
        build_runtime(settings_in(tmp_path), client=client, clock=FixedClock()) as runtime,
    ):
        runtime.store.save(SESSION)
        monkeypatch.setattr("uyerip.runtime.journal.os.fsync", fail_append)
        request = runtime.new_request(
            [ItemRef(ItemKind.TRACK, "42"), ItemRef(ItemKind.TRACK, "43")]
        )
        with pytest.raises(JournalError, match="Cannot write download journal"):
            await runtime.execute(request, Events(), EventCancelToken())

        assert cancelled.is_set()
        assert (await runtime.retry_request(request.request_id)).refs == request.refs


async def test_request_from_dict_fills_options_from_settings(tmp_path: Path) -> None:
    settings = settings_in(tmp_path, tidal={"quality": "HIGH"})
    async with build_runtime(settings) as runtime:
        request = runtime.request_from_dict(
            {
                "schema_version": 1,
                "request_id": "r1",
                "refs": ["album:5"],
                "options": {"force": True},
            }
        )

        assert request.request_id == "r1"
        assert request.options.quality is Quality.HIGH
        assert request.options.force is True
        assert request.options.output_dir == tmp_path / "music"
        assert runtime.default_options().quality is Quality.HIGH


async def test_owned_client_is_created_lazily_and_closed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    built: list[httpx.AsyncClient] = []

    def build(*, connect_timeout: float, read_timeout: float) -> httpx.AsyncClient:
        assert (connect_timeout, read_timeout) == (3.0, 7.0)
        client = httpx.AsyncClient(transport=httpx.MockTransport(refuse))
        built.append(client)
        return client

    monkeypatch.setattr("uyerip.runtime.runtime.build_client", build)
    settings = settings_in(tmp_path, downloads={"connect_timeout": 3.0, "read_timeout": 7.0})

    async with build_runtime(settings) as runtime:
        await runtime.auth_status()
        assert built == []

        runtime.store.save(SESSION)
        await runtime.logout()
        assert built == []

    async with build_runtime(settings) as runtime:
        with pytest.raises(AssertionError):
            await runtime.start_login()
        assert len(built) == 1

    assert built[0].is_closed


async def test_injected_client_is_not_closed(tmp_path: Path) -> None:
    client = httpx.AsyncClient(transport=httpx.MockTransport(refuse))

    async with build_runtime(settings_in(tmp_path), client=client):
        pass

    assert not client.is_closed
    await client.aclose()


async def test_repeated_request_id_retains_each_attempt_and_retries_latest(tmp_path: Path) -> None:
    settings = settings_in(tmp_path)
    async with runtime_with(settings, not_found) as runtime:
        runtime.store.save(SESSION)
        for ref in ("album:1", "album:2"):
            request = runtime.request_from_dict(
                {
                    "schema_version": 1,
                    "request_id": "request",
                    "refs": [ref],
                    "options": {"force": True},
                }
            )
            await runtime.execute(request, Events(), EventCancelToken())

        journals = sorted((settings.log.resolved_dir / "downloads").glob("request*.jsonl"))
        assert len(journals) == 2

        # A concurrent writer may have created a file before finishing its first record.
        (journals[0].parent / "request.incomplete.jsonl").write_text('{"type": "request"')
        retry = await runtime.retry_request("request")

    assert retry.refs == (ItemRef(ItemKind.ALBUM, "2"),)
    assert retry.options.force is False


@pytest.mark.parametrize(
    ("record_type", "terminator", "header_id"),
    [
        ("run_finished", "\n", "request"),
        ("request", "", "request"),
        ("request", "\n", "different"),
    ],
)
def test_retry_rejects_invalid_journal_header(
    tmp_path: Path, record_type: str, terminator: str, header_id: str
) -> None:
    settings = settings_in(tmp_path).log
    directory = journal_dir(settings)
    directory.mkdir(parents=True)
    request = DownloadRequest(header_id, (ItemRef(ItemKind.TRACK, "42"),))
    record = {"type": record_type, "request": request.to_dict()}
    (directory / "request.jsonl").write_text(json.dumps(record) + terminator, encoding="utf-8")
    (directory / "request.corrupt.jsonl").write_text("invalid json\n", encoding="utf-8")

    with pytest.raises(StorageError, match="Invalid or unreadable download journal for request"):
        load_attempt(settings, "request", NOW)


@pytest.mark.parametrize("symlink", [False, True])
def test_retry_requires_retained_journal(tmp_path: Path, symlink: bool) -> None:
    settings = settings_in(tmp_path).log
    if symlink:
        directory = journal_dir(settings)
        directory.mkdir(parents=True)
        request = DownloadRequest("request", (ItemRef(ItemKind.TRACK, "42"),))
        target = tmp_path / "external.jsonl"
        target.write_text(
            json.dumps({"type": "request", "request": request.to_dict()}) + "\n",
            encoding="utf-8",
        )
        (directory / "request.jsonl").symlink_to(target)

    with pytest.raises(InvalidInputError, match="No retained download request request"):
        load_attempt(settings, "request", NOW)


def test_journal_cleanup_tolerates_a_file_disappearing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    settings = settings_in(tmp_path).log
    directory = journal_dir(settings)
    directory.mkdir(parents=True)
    previous = directory / "previous.jsonl"
    previous.touch()
    original_is_file = Path.is_file

    def remove_after_file_check(path: Path) -> bool:
        is_file = original_is_file(path)
        if path == previous:
            path.unlink()
        return is_file

    monkeypatch.setattr(Path, "is_file", remove_after_file_check)
    request = DownloadRequest("request", (ItemRef(ItemKind.TRACK, "42"),))

    with record_attempt(settings, request, NOW, Events()):
        assert (directory / "request.jsonl").exists()

    assert not previous.exists()


def test_retry_reports_unreadable_journal_directory(tmp_path: Path) -> None:
    settings = settings_in(tmp_path).log
    directory = journal_dir(settings)
    directory.parent.mkdir(parents=True)
    directory.touch()

    with pytest.raises(StorageError, match="Cannot read download journals in"):
        load_attempt(settings, "request", NOW)
