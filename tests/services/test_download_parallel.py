import asyncio
import os
import threading
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import replace
from pathlib import Path

import pytest

from tests.services.fakes import Harness, make_album, make_track
from uyerip.adapters import library_store
from uyerip.services.download import download
from uyerip.services.jobs import (
    Codec,
    ConversionMode,
    ConversionOptions,
    DownloadOptions,
    DownloadRequest,
)
from uyerip.services.models import (
    AlbumType,
    ItemKind,
    ItemRef,
    Lyrics,
    OutcomeStatus,
    Quality,
    RunReport,
)
from uyerip.services.naming import LayoutOptions
from uyerip.services.numbering import FileIdentity

ALBUM = ItemRef(ItemKind.ALBUM, "10")
TRACKS = tuple(ItemRef(ItemKind.TRACK, str(number)) for number in range(1, 13))
MP3_COPY = ConversionOptions(codec=Codec.MP3, mode=ConversionMode.COPY)
SHARED_NAME = LayoutOptions(enabled=True, track="Music/Same")


@pytest.fixture
def harness() -> Harness:
    harness = Harness()
    album = make_album()
    harness.catalog.add_album(
        album, [make_track(str(number), album, number) for number in range(1, 13)]
    )
    return harness


@pytest.fixture
def options(tmp_path: Path) -> DownloadOptions:
    return DownloadOptions(output_dir=tmp_path)


async def run(harness: Harness, options: DownloadOptions, *refs: ItemRef) -> RunReport:
    request = DownloadRequest("parallel", refs, options)
    return await download(request, harness.ports, harness.sink, harness.cancel)


@asynccontextmanager
async def running(
    harness: Harness, options: DownloadOptions, *refs: ItemRef
) -> AsyncIterator[asyncio.Task[RunReport]]:
    """Start a run with a closed fetch gate, and open the gate when the block ends."""
    gate = harness.fetcher.gate = asyncio.Event()
    task = asyncio.create_task(run(harness, options, *refs))
    try:
        async with asyncio.timeout(5):
            yield task
    finally:
        gate.set()
        harness.fetcher.gate = None
        await asyncio.wait({task})


def audio(root: Path) -> dict[str, bytes]:
    return {
        path.name: path.read_bytes()
        for path in root.rglob("*")
        if path.is_file() and path.suffix != ".jpg" and not path.name.startswith(".uyerip")
    }


def temporary(root: Path) -> list[Path]:
    return [*root.rglob(".uyerip-part-*"), *root.rglob(".uyerip-probe-*")]


async def test_album_reaches_the_concurrency_limit(
    harness: Harness, options: DownloadOptions, tmp_path: Path
) -> None:
    harness.fetcher.overlap = 6

    async with running(harness, replace(options, max_concurrent=6), ALBUM) as task:
        await harness.fetcher.overlapping.wait()

    assert task.result().downloaded == 12
    assert harness.fetcher.max_in_flight == 6
    assert len(audio(tmp_path)) == 12
    assert not temporary(tmp_path)


async def test_track_from_two_references_is_fetched_once_and_waits_without_a_slot(
    harness: Harness, options: DownloadOptions
) -> None:
    options = replace(
        options, max_concurrent=2, layout=LayoutOptions(enabled=True, track="Music/{title}")
    )

    async with running(harness, options, TRACKS[0], ALBUM) as task:
        await harness.fetcher.overlapping.wait()

    report = task.result()
    assert (report.downloaded, report.skipped) == (12, 1)
    assert report.outcomes[1].status is OutcomeStatus.SKIPPED
    assert report.outcomes[1].path == report.outcomes[0].path
    assert harness.fetcher.fetched.count("1") == 1
    assert harness.streams.calls.count(("1", Quality.LOSSLESS)) == 1


@pytest.mark.parametrize("force", [False, True])
async def test_two_runs_publish_colliding_names_without_overwriting(
    harness: Harness, options: DownloadOptions, tmp_path: Path, force: bool
) -> None:
    options = replace(options, layout=SHARED_NAME, force=force)

    async with (
        running(harness, options, TRACKS[0]) as first,
        running(harness, options, TRACKS[1]) as second,
    ):
        await harness.fetcher.overlapping.wait()

    assert (first.result().downloaded, second.result().downloaded) == (1, 1)
    assert audio(tmp_path).keys() == {"Same.flac", "Same (2).flac"}
    assert set(audio(tmp_path).values()) == {b"https://cdn.test/1", b"https://cdn.test/2"}
    assert not temporary(tmp_path)

    repeated = await run(harness, replace(options, force=False), TRACKS[0], TRACKS[1])

    assert repeated.skipped == 2


@pytest.mark.parametrize("force", [False, True])
async def test_two_runs_of_one_track_keep_the_first_file(
    harness: Harness, options: DownloadOptions, tmp_path: Path, force: bool
) -> None:
    options = replace(options, force=force)

    async with (
        running(harness, options, TRACKS[0]) as first,
        running(harness, options, TRACKS[0]) as second,
    ):
        await harness.fetcher.overlapping.wait()

    reports = first.result(), second.result()
    assert sorted((report.downloaded, report.skipped) for report in reports) == [(0, 1), (1, 0)]
    assert reports[0].outcomes[0].path == reports[1].outcomes[0].path
    assert len(audio(tmp_path)) == 1
    assert not temporary(tmp_path)


async def test_second_run_finds_the_same_track_under_a_name_that_became_free(
    harness: Harness, options: DownloadOptions, tmp_path: Path
) -> None:
    options = replace(options, layout=SHARED_NAME)
    path = tmp_path / "Music" / "Same.flac"

    async with running(harness, options, TRACKS[0]) as first:
        await harness.fetcher.started.wait()
        first_gate = harness.fetcher.gate
        assert first_gate is not None
        path.write_bytes(b"unmanaged")
        async with running(harness, options, TRACKS[0]) as second:
            await harness.fetcher.overlapping.wait()
            path.unlink()
            first_gate.set()
            await first

    assert (first.result().downloaded, second.result().skipped) == (1, 1)
    assert second.result().outcomes[0].path == path
    assert audio(tmp_path) == {path.name: b"https://cdn.test/1"}


async def test_name_taken_by_an_unmanaged_file_during_the_fetch(
    harness: Harness, options: DownloadOptions, tmp_path: Path
) -> None:
    options = replace(options, layout=SHARED_NAME)

    async with running(harness, options, TRACKS[0]) as task:
        await harness.fetcher.started.wait()
        (tmp_path / "Music" / "Same.flac").write_bytes(b"unmanaged")

    path = tmp_path / "Music" / "Same (2).flac"
    assert task.result().outcomes[0].path == path
    assert audio(tmp_path) == {"Same.flac": b"unmanaged", path.name: b"https://cdn.test/1"}
    assert (await run(harness, options, TRACKS[0])).skipped == 1


async def test_conversion_source_changed_while_converting(
    harness: Harness, options: DownloadOptions, tmp_path: Path
) -> None:
    source = (await run(harness, options, TRACKS[0])).outcomes[0].path
    assert source is not None
    gate = harness.transcoder.gate = asyncio.Event()

    task = asyncio.create_task(run(harness, replace(options, conversion=MP3_COPY), TRACKS[0]))
    async with asyncio.timeout(5):
        await harness.transcoder.converting.wait()
    source.write_bytes(b"changed by another program")
    gate.set()
    report = await task

    assert report.failed == 1
    assert report.outcomes[0].reason == f"Local conversion source changed: {source}"
    assert audio(tmp_path) == {source.name: b"changed by another program"}
    assert not temporary(tmp_path)


async def test_cancelled_fetches_leave_no_temporary_files(
    harness: Harness, options: DownloadOptions, tmp_path: Path
) -> None:
    async with running(harness, options, ALBUM) as task:
        await harness.fetcher.overlapping.wait()
        assert len(temporary(tmp_path)) >= 2
        harness.cancel.cancel()
        report = await task

    assert report.cancelled
    assert not audio(tmp_path)
    assert not temporary(tmp_path)


async def test_cancelled_conversion_leaves_no_temporary_files(
    harness: Harness, options: DownloadOptions, tmp_path: Path
) -> None:
    harness.transcoder.gate = asyncio.Event()
    conversion = replace(MP3_COPY, mode=ConversionMode.REPLACE)

    task = asyncio.create_task(run(harness, replace(options, conversion=conversion), TRACKS[0]))
    async with asyncio.timeout(5):
        await harness.transcoder.converting.wait()
        assert len(temporary(tmp_path)) == 2
        harness.cancel.cancel()
        report = await task

    assert report.cancelled
    assert not temporary(tmp_path)


async def test_cancelled_tagging_finishes_before_the_file_is_removed(
    harness: Harness, options: DownloadOptions, tmp_path: Path
) -> None:
    tagging = asyncio.Event()
    release = threading.Event()
    loop = asyncio.get_running_loop()

    def block() -> None:
        loop.call_soon_threadsafe(tagging.set)
        assert release.wait(5)

    harness.tagger.before_write = block
    task = asyncio.create_task(run(harness, options, TRACKS[0]))
    async with asyncio.timeout(5):
        await tagging.wait()
        harness.cancel.cancel()
        done, _ = await asyncio.wait({task}, timeout=0.1)
        assert not done
        assert len(temporary(tmp_path)) == 1
        release.set()
        report = await task

    assert report.cancelled
    assert harness.tagger.written
    assert not temporary(tmp_path)


async def test_cancelled_wait_for_publication_leaves_no_temporary_files(
    harness: Harness, options: DownloadOptions, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    verified = asyncio.Event()
    verify = harness.transcoder.verify

    async def signal(path: Path, expected_duration: float | None = None) -> None:
        await verify(path, expected_duration)
        verified.set()

    monkeypatch.setattr(harness.transcoder, "verify", signal)
    store = harness.ports.library
    async with running(harness, options, TRACKS[0]) as task:
        await harness.fetcher.started.wait()
        [part] = temporary(tmp_path)
        async with store.lock_folder(part.parent, tmp_path):
            assert harness.fetcher.gate is not None
            harness.fetcher.gate.set()
            await verified.wait()
            harness.cancel.cancel()
            report = await task

    assert report.cancelled
    assert not audio(tmp_path)
    assert not temporary(tmp_path)


async def test_numbered_target_holds_the_folder_lock_until_published(
    harness: Harness, options: DownloadOptions, monkeypatch: pytest.MonkeyPatch
) -> None:
    single = replace(make_album("20"), type=AlbumType.SINGLE)
    harness.catalog.add_album(single, [make_track("21", single)])
    recovered = 0
    recover = library_store.recover

    def count(directory: Path) -> None:
        nonlocal recovered
        recovered += 1
        recover(directory)

    monkeypatch.setattr(library_store, "recover", count)

    report = await run(harness, replace(options, layout=LayoutOptions(enabled=True)), single.ref)

    assert report.downloaded == 1
    assert recovered == 1


async def test_granted_quality_on_disk_needs_no_cover_or_lyrics(
    harness: Harness, options: DownloadOptions
) -> None:
    harness.streams.allowed["1"] = {Quality.HIGH}
    harness.catalog.lyrics["1"] = Lyrics(plain="la")
    first = await run(harness, options, TRACKS[0])
    harness.artwork.calls.clear()
    harness.catalog.calls.clear()

    report = await run(harness, options, TRACKS[0])

    assert first.downloaded == report.skipped == 1
    assert report.outcomes[0].path == first.outcomes[0].path
    assert report.outcomes[0].quality is Quality.HIGH
    assert not harness.artwork.calls
    assert not harness.catalog.calls["get_lyrics:1"]


async def test_missing_conversion_still_gets_cover_and_lyrics(
    harness: Harness, options: DownloadOptions
) -> None:
    harness.catalog.lyrics["1"] = Lyrics(plain="la")
    await run(harness, options, TRACKS[0])
    harness.artwork.calls.clear()

    report = await run(harness, replace(options, conversion=MP3_COPY), TRACKS[0])

    assert report.downloaded == 1
    tags = harness.tagger.written["1", ".mp3"]
    assert tags.cover is not None
    assert tags.lyrics == Lyrics(plain="la")


async def test_download_removes_only_abandoned_temporary_files(
    harness: Harness, options: DownloadOptions, tmp_path: Path
) -> None:
    folder = tmp_path / "Music"
    folder.mkdir()
    old, fresh = folder / ".uyerip-part-old.flac", folder / ".uyerip-part-fresh.flac"
    for path in (old, fresh):
        path.write_bytes(b"staged")
    os.utime(old, (0, 0))

    report = await run(harness, replace(options, layout=SHARED_NAME), TRACKS[0])

    assert report.downloaded == 1
    assert temporary(tmp_path) == [fresh]


async def test_failed_check_of_the_target_removes_the_staged_file(
    harness: Harness, options: DownloadOptions, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def fail(part: Path, target: Path, expected: FileIdentity | None = None) -> None:
        raise OSError("disk error")

    monkeypatch.setattr(library_store, "publish", fail)

    report = await run(harness, options, TRACKS[0])

    assert report.outcomes[0].reason == "disk error"
    assert not temporary(tmp_path)
