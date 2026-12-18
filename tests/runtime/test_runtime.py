import json
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx
import pytest

from uyerip.config import Settings
from uyerip.runtime import EventCancelToken, OptionOverrides, Runtime, build_runtime
from uyerip.services.errors import AuthRequiredError, InvalidInputError
from uyerip.services.jobs import ProgressEvent
from uyerip.services.models import ItemKind, ItemRef, OutcomeStatus, Quality, TidalSession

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


def fixture(name: str) -> dict[str, Any]:
    data: dict[str, Any] = json.loads((FIXTURES / f"{name}.json").read_text(encoding="utf-8"))
    return data


def settings_in(tmp_path: Path, **sections: dict[str, Any]) -> Settings:
    defaults: dict[str, dict[str, Any]] = {
        "tidal": {"session_file": tmp_path / "session.json"},
        "database": {"path": tmp_path / "history.db"},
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


async def test_login_flow_stores_the_session(tmp_path: Path) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("device_authorization"):
            return httpx.Response(200, json=fixture("device_authorization"))
        assert request.url.path.endswith("/token")
        return httpx.Response(200, json=fixture("token"))

    async with runtime_with(settings_in(tmp_path), handler) as runtime:
        login = await runtime.start_login()
        session = await runtime.wait_for_login(login, EventCancelToken())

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
    monkeypatch.setattr("uyerip.runtime.runtime.import_desktop_session", lambda **_: incomplete)

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path.endswith("/sessions")
        assert request.headers["Authorization"] == "Bearer desktop-access"
        return httpx.Response(200, json=fixture("session"))

    async with runtime_with(settings_in(tmp_path), handler) as runtime:
        session = await runtime.import_desktop()

        assert session.country_code == "US"
        assert runtime.store.load() == session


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


async def test_execute_records_a_failure_and_history_commands_see_it(tmp_path: Path) -> None:
    sink = Events()
    async with runtime_with(settings_in(tmp_path), not_found) as runtime:
        runtime.store.save(SESSION)
        ref = ItemRef(ItemKind.TRACK, "42")
        request = runtime.new_request([ref], runtime.options())

        report = await runtime.execute(request, sink, EventCancelToken())

        assert [outcome.status for outcome in report.outcomes] == [OutcomeStatus.FAILED]
        assert sink.events
        assert [failure.ref for failure in await runtime.failures()] == [ref]
        assert await runtime.history() == []

        assert await runtime.clear_failures([ref]) == 1
        assert await runtime.failures() == []
        assert await runtime.forget(["42"]) == 0


async def test_execute_without_db_leaves_the_database_alone(tmp_path: Path) -> None:
    settings = settings_in(tmp_path)
    async with runtime_with(settings, not_found) as runtime:
        runtime.store.save(SESSION)
        options = runtime.options(OptionOverrides(use_db=False))
        request = runtime.new_request([ItemRef(ItemKind.TRACK, "42")], options)

        report = await runtime.execute(request, Events(), EventCancelToken())

    assert report.failed == 1
    assert not settings.database.resolved_path.exists()


async def test_retry_failed_downloads_the_recorded_references_again(tmp_path: Path) -> None:
    async with runtime_with(settings_in(tmp_path), not_found) as runtime:
        runtime.store.save(SESSION)
        ref = ItemRef(ItemKind.TRACK, "42")
        first = runtime.new_request([ref])
        await runtime.execute(first, Events(), EventCancelToken())

        report = await runtime.retry_failed(
            runtime.options(), Events(), EventCancelToken(), "retry-1"
        )

        assert report.request_id == "retry-1"
        assert [outcome.ref for outcome in report.outcomes] == [ref]
        assert [failure.attempts for failure in await runtime.failures()] == [2]

        await runtime.clear_failures()
        empty = await runtime.retry_failed(runtime.options(), Events(), EventCancelToken())

        assert empty.request_id != "retry-1"
        assert empty.outcomes == ()


async def test_disabled_database_gives_empty_history(tmp_path: Path) -> None:
    settings = settings_in(tmp_path, database={"enabled": False, "path": tmp_path / "x.db"})
    async with runtime_with(settings, refuse) as runtime:
        assert await runtime.history(5) == []
        assert await runtime.failures() == []
        assert await runtime.clear_failures() == 0
    assert not (tmp_path / "x.db").exists()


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
