import re
from collections.abc import Callable, Iterator
from dataclasses import replace
from pathlib import Path, PurePath

import pytest

from tests.services.fakes import NOW, PLAYLIST_ID, Harness, make_album, make_track, write_file
from uyerip.services.download import download
from uyerip.services.errors import MediaError
from uyerip.services.jobs import DownloadOptions, DownloadRequest
from uyerip.services.local import LocalLibrary, Target
from uyerip.services.models import (
    AlbumType,
    ItemKind,
    ItemRef,
    MediaIdentity,
    MediaRole,
    OutcomeStatus,
    Playlist,
    Quality,
    RunReport,
    TrackJob,
)
from uyerip.services.naming import LayoutOptions
from uyerip.services.resolve import Resolver

TRICKY_NAMES = (
    "A.flac",
    "a (2).FLAC",
    "A (2) (3).flac",
    "A (10).flac",
    "A (x).flac",
    "A (2) .flac",
    "A(2).flac",
    "A.mp3",
    "A.b.flac",
    "A.b (2).flac",
    "B (2).flac",
    " (2).flac",
    "Straße.flac",
    "STRASSE.flac",
    "STRAẞE (2).flac",
    "İ.flac",
    "i (2).flac",
    "\u0131 (3).flac",
    "\u017f.flac",
    "S (4).flac",
    "Σ.flac",
    "ς (2).flac",
)


@pytest.fixture
def harness() -> Harness:
    return Harness()


@pytest.fixture
def root(tmp_path: Path) -> Path:
    return tmp_path.resolve()


def identity(path: Path, track_id: str = "1") -> MediaIdentity:
    return MediaIdentity(
        track_id,
        "10",
        AlbumType.ALBUM,
        None,
        "album",
        NOW,
        Quality.LOSSLESS,
        MediaRole.ORIGINAL,
        numbered=False,
        codec="flac",
        placement=path.name,
    )


def job(directory: Path) -> TrackJob:
    album = make_album()
    return TrackJob(
        ItemRef(ItemKind.TRACK, "1"),
        make_track("1", album),
        album,
        directory,
        "A",
        Quality.LOSSLESS,
    )


def target(path: Path) -> Target:
    return Target(path, path.name, "flac", MediaRole.ORIGINAL, numbered=False)


async def library(harness: Harness, root: Path) -> LocalLibrary:
    ports = harness.ports
    options = DownloadOptions(output_dir=root)
    return LocalLibrary(ports.library, ports.transcoder, options, root)


async def found(local: LocalLibrary, path: Path) -> list[str]:
    return [item.name for item, _ in await local.candidates(target(path), job(path.parent))]


async def test_candidates_of_tricky_names_match_the_placement_pattern(
    harness: Harness, root: Path
) -> None:
    for name in ("A.flac", "B (2).flac", "A (10).flac"):
        write_file(root / name, b"audio")
    local = await library(harness, root)
    await local.entries(root)
    for name in TRICKY_NAMES:
        local.plan(root / name, identity(root / name))

    entries = await local.entries(root)
    by_name = {path.name.casefold(): path for path in entries}
    assert list((await local.folder_entries(root)).items()) == list(by_name.items())

    stems = [Path(name).stem for name in TRICKY_NAMES] + ["a", "b", "I", "strasse", "straße"]
    for stem in stems:
        for suffix in (".flac", ".FLAC", ".mp3"):
            pattern = re.compile(
                rf"{re.escape(stem)}(?: \([0-9]+\))?{re.escape(suffix)}", re.IGNORECASE
            )
            expected = [path.name for path in by_name.values() if pattern.fullmatch(path.name)]
            assert await found(local, root / f"{stem}{suffix}") == expected, (stem, suffix)


async def test_index_follows_planned_files_and_invalidation(harness: Harness, root: Path) -> None:
    local = await library(harness, root)
    assert await found(local, root / "A.flac") == []

    local.plan(root / "A.flac", identity(root / "A.flac"))
    assert await found(local, root / "A.flac") == ["A.flac"]

    external = root / "A (2).flac"
    write_file(external, b"audio")
    harness.tagger.identities[harness.tagger.file_key(external)] = identity(external)
    assert await found(local, root / "A.flac") == ["A.flac"]

    local.invalidate(root)
    assert await found(local, root / "A.flac") == ["A (2).flac", "A.flac"]


async def test_listing_invalidated_while_read_is_read_again(
    harness: Harness, root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ports = harness.ports
    local = LocalLibrary(ports.library, ports.transcoder, DownloadOptions(output_dir=root), root)
    read = ports.library.entries

    async def read_then_publish(directory: Path) -> tuple[Path, ...]:
        entries = await read(directory)
        monkeypatch.setattr(ports.library, "entries", read)
        write_file(root / "new.flac", b"audio")
        local.invalidate(root)
        return entries

    monkeypatch.setattr(ports.library, "entries", read_then_publish)

    assert await local.entries(root) == ()
    write_file(root / "other.flac", b"audio")
    assert await local.entries(root) == (root / "new.flac", root / "other.flac")


async def test_symlinked_folder_keeps_requested_paths(harness: Harness, root: Path) -> None:
    (root / "real").mkdir()
    write_file(root / "real" / "A.flac", b"audio")
    link = root / "link"
    link.symlink_to(root / "real", target_is_directory=True)
    local = await library(harness, root)
    local.plan(link / "B.flac", identity(link / "B.flac"))

    assert await local.entries(link) == (link / "A.flac", link / "B.flac")
    assert await local.entries(root / "real") == (root / "real" / "A.flac",)


def count_path_reads(monkeypatch: pytest.MonkeyPatch) -> Iterator[int]:
    """Count reads of path names and strings, which every scan of entries needs."""
    reads = [0]
    name: Callable[[PurePath], str] = PurePath.name.__get__
    text = PurePath.__str__

    def counted_name(path: PurePath) -> str:
        reads[0] += 1
        return name(path)

    def counted_text(path: PurePath) -> str:
        reads[0] += 1
        return text(path)

    monkeypatch.setattr(PurePath, "name", property(counted_name))
    monkeypatch.setattr(PurePath, "__str__", counted_text)
    while True:
        yield reads[0]


def playlist(harness: Harness, size: int) -> ItemRef:
    album = replace(make_album(), tracktotal=size)
    tracks = [make_track(str(number), album, number) for number in range(1, size + 1)]
    harness.catalog.add_album(album, tracks)
    harness.catalog.playlists[PLAYLIST_ID] = (Playlist(PLAYLIST_ID, "Mine"), tracks)
    return ItemRef(ItemKind.PLAYLIST, PLAYLIST_ID)


async def run(harness: Harness, options: DownloadOptions, ref: ItemRef) -> RunReport:
    request = DownloadRequest("index", (ref,), options)
    return await download(request, harness.ports, harness.sink, harness.cancel)


@pytest.mark.parametrize("existing", [False, True], ids=["dry-run", "repeat-run"])
async def test_work_per_track_does_not_grow_with_the_folder(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, existing: bool
) -> None:
    reads = []
    for size in (30, 60):
        harness = Harness()
        ref = playlist(harness, size)

        # Concurrent first lookups would read the listing a varying number of times.
        options = DownloadOptions(
            output_dir=tmp_path / str(size), dry_run=not existing, max_concurrent=1
        )

        if existing:
            await run(harness, options, ref)

        with monkeypatch.context() as patch:
            counter = count_path_reads(patch)
            start = next(counter)
            report = await run(harness, options, ref)
            reads.append(next(counter) - start)

        status = OutcomeStatus.SKIPPED if existing else OutcomeStatus.PLANNED
        assert [outcome.status for outcome in report.outcomes] == [status] * size

    assert reads[1] < reads[0] * 2.5


async def test_claiming_names_does_not_scan_earlier_claims(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    reads = []
    for size in (30, 60):
        harness = Harness()
        ref = playlist(harness, size)
        resolver = Resolver(harness.catalog, DownloadOptions(output_dir=tmp_path))

        with monkeypatch.context() as patch:
            counter = count_path_reads(patch)
            start = next(counter)
            jobs = [job async for item in resolver.resolve(ref) for job in item.jobs]
            reads.append(next(counter) - start)

        assert len(jobs) == size

    assert reads[1] < reads[0] * 2.5


def place(harness: Harness, path: Path, **changes: object) -> MediaIdentity:
    """Write a file with an ownership tag of a direct track download."""
    path.write_bytes(b"audio")
    owned = replace(identity(path), **{"source": "track", **changes})  # type: ignore[arg-type]
    harness.tagger.identities[harness.tagger.file_key(path)] = owned
    return owned


async def direct(harness: Harness, root: Path, layout: LayoutOptions) -> tuple[Path, ...]:
    ports = harness.ports
    options = DownloadOptions(output_dir=root, layout=layout)
    local = LocalLibrary(ports.library, ports.transcoder, options, root)
    return await local.local_direct("1", "track")


FLAT = LayoutOptions(enabled=True)


@pytest.mark.parametrize(
    ("layout", "changes", "matches"),
    [
        (FLAT, {}, True),
        (FLAT, {"placement": None}, False),
        (FLAT, {"placement": "Other.flac"}, False),
        (LayoutOptions(enabled=True, track="{track_id}"), {}, False),
        (LayoutOptions(enabled=True, track="1"), {"source": "favorites:tracks"}, False),
        (LayoutOptions(enabled=True, track="{bit_depth:02d}"), {}, False),
    ],
    ids=["flat", "no-placement", "renamed", "other-name", "other-source", "bad-template"],
)
async def test_offline_placement_without_a_recorded_folder(
    harness: Harness,
    root: Path,
    layout: LayoutOptions,
    changes: dict[str, object],
    matches: bool,
) -> None:
    place(harness, root / "A.flac", **changes)

    assert await direct(harness, root, layout) == ((root / "A.flac",) if matches else ())


async def test_offline_match_is_skipped_under_a_symlinked_root(
    harness: Harness, root: Path
) -> None:
    (root / "real").mkdir()
    place(harness, root / "real" / "A.flac")
    (root / "link").symlink_to(root / "real", target_is_directory=True)

    assert await direct(harness, root / "link", FLAT) == ()


async def test_walk_snapshot_drops_a_folder_replaced_by_a_link(
    harness: Harness, root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    folder, moved = root / "folder", root / "moved"
    folder.mkdir()
    ports = harness.ports
    options = DownloadOptions(output_dir=root)
    local = LocalLibrary(ports.library, ports.transcoder, options, root)
    place(
        harness,
        folder / "A.flac",
        relative_placement="folder/A.flac",
        layout_key=local.layout_key,
    )
    assert await local.local_direct("1", "track") == (folder / "A.flac",)

    folder.rename(moved)
    folder.symlink_to(moved, target_is_directory=True)
    local.invalidate(folder)
    local.invalidate(root.parent)
    read = ports.library.entries

    async def fail(directory: Path) -> tuple[Path, ...]:
        raise OSError("unreadable")

    local.invalidate(root)
    monkeypatch.setattr(ports.library, "entries", fail)
    with pytest.raises(OSError, match="unreadable"):
        await local.local_direct("1", "track")

    monkeypatch.setattr(ports.library, "entries", read)
    assert await local.local_direct("1", "track") == ()


async def test_files_that_change_or_disappear_are_not_trusted(
    harness: Harness, root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    local = await library(harness, root)
    path = root / "A.flac"
    assert await local.identity(path) is None
    with pytest.raises(MediaError, match="Cannot verify file"):
        await local.verify(path)

    write_file(path, b"audio")
    ports = harness.ports
    changing = LocalLibrary(ports.library, ports.transcoder, DownloadOptions(), root)

    async def replace_and_read(file: Path) -> None:
        write_file(file, b"replaced audio")

    async def replace_and_verify(file: Path, expected_duration: float | None = None) -> None:
        write_file(file, b"verified, then replaced")

    monkeypatch.setattr(ports.library, "read_identity", replace_and_read)
    monkeypatch.setattr(ports.transcoder, "verify", replace_and_verify)
    assert await changing.identity(path) is None
    with pytest.raises(MediaError, match="File changed during verification"):
        await changing.verify(path)


async def test_ready_skips_a_candidate_of_another_quality(harness: Harness, root: Path) -> None:
    place(harness, root / "A.flac", quality=Quality.HIGH, codec="aac")
    local = await library(harness, root)

    ready = await local.ready(job(root), (target(root / "A.flac"),), Quality.LOSSLESS, ())

    assert ready == (None,)
