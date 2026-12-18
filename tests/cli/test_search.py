import json

import pytest
from rich.text import Text
from typer.testing import CliRunner

from tests.cli.conftest import FakeRuntime
from uyerip.cli.app import app
from uyerip.services.errors import InvalidInputError
from uyerip.services.models import ItemKind, ItemRef, Quality, SearchHit

runner = CliRunner()

HITS = (
    SearchHit(
        ItemRef(ItemKind.ALBUM, "11"), "Dark [Side]", "Band", 1973, Quality.LOSSLESS, explicit=True
    ),
    SearchHit(ItemRef(ItemKind.ALBUM, "12"), "Other", "Band"),
)


def test_search_prints_a_table(fake: FakeRuntime) -> None:
    fake.hits = HITS

    result = runner.invoke(app, ["search", "album", "dark side", "--limit", "5"])

    assert result.exit_code == 0
    text = Text.from_ansi(result.stdout).plain
    assert "Dark [Side]" in text
    assert "1973 LOSSLESS" in text
    assert "https://tidal.com/browse/album/11" in text
    assert fake.calls == [("search", (ItemKind.ALBUM, "dark side", 5))]


def test_search_default_limit_is_ten(fake: FakeRuntime) -> None:
    runner.invoke(app, ["search", "track", "x"])

    assert fake.calls == [("search", (ItemKind.TRACK, "x", 10))]


def test_search_json_lists_hits(fake: FakeRuntime) -> None:
    fake.hits = HITS

    result = runner.invoke(app, ["-f", "json", "search", "album", "dark"])

    assert result.exit_code == 0
    data = json.loads(result.stdout)
    assert data[0] == {
        "ref": "album:11",
        "kind": "album",
        "id": "11",
        "title": "Dark [Side]",
        "subtitle": "Band",
        "year": 1973,
        "quality": "LOSSLESS",
        "explicit": True,
        "url": "https://tidal.com/browse/album/11",
    }
    assert data[1]["quality"] is None


def test_search_refs_prints_one_reference_per_line(fake: FakeRuntime) -> None:
    fake.hits = HITS

    result = runner.invoke(app, ["search", "album", "dark", "--refs"])

    assert result.exit_code == 0
    assert result.stdout == "album:11\nalbum:12\n"


def test_search_refs_conflicts_with_json(fake: FakeRuntime) -> None:
    result = runner.invoke(app, ["-f", "json", "search", "album", "dark", "--refs"])

    assert result.exit_code == 2
    assert "--refs cannot be combined" in result.stderr
    assert fake.calls == []


def test_search_service_error_sets_exit_code(fake: FakeRuntime) -> None:
    fake.error = InvalidInputError("Search query is empty")

    result = runner.invoke(app, ["search", "track", " "])

    assert result.exit_code == 2
    assert "Search query is empty" in result.stderr


@pytest.mark.parametrize("args", [["mix", "x"], ["track"]])
def test_search_rejects_bad_usage(fake: FakeRuntime, args: list[str]) -> None:
    assert runner.invoke(app, ["search", *args]).exit_code == 2
