import asyncio
import os
import signal
from types import TracebackType

import pytest
from typer.testing import CliRunner

from tests.cli.conftest import FakeRuntime
from uyerip.cli.app import app

runner = CliRunner()


async def interrupt_and_wait(*_args: object, **_kwargs: object) -> None:
    os.kill(os.getpid(), signal.SIGINT)

    # Bounded: a command that ignores the signal finishes and fails the test.
    await asyncio.sleep(2)


@pytest.mark.parametrize(
    ("args", "operation"),
    [
        (["search", "track", "query"], "search"),
        (["history", "list"], "history"),
        (["auth", "login"], "wait_for_login"),
    ],
)
def test_first_ctrl_c_stops_the_command_at_once(
    fake: FakeRuntime, monkeypatch: pytest.MonkeyPatch, args: list[str], operation: str
) -> None:
    closed: list[type[BaseException] | None] = []

    async def close(
        _runtime: FakeRuntime,
        exc_type: type[BaseException] | None,
        _exc: BaseException | None,
        _traceback: TracebackType | None,
    ) -> None:
        closed.append(exc_type)

    monkeypatch.setattr(fake, operation, interrupt_and_wait)
    monkeypatch.setattr(FakeRuntime, "__aexit__", close)

    result = runner.invoke(app, args)

    assert result.exit_code == 130
    assert "Error: Cancelled" in result.stderr
    assert result.stdout == ""
    assert closed == [asyncio.CancelledError]
