import ctypes
import errno
import json
import os
from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace
from typing import cast

import pytest

from uyerip.adapters import library_store
from uyerip.adapters.library_store import (
    apply_renames,
    clear_numbering,
    ensure_publish_supported,
    file_identity,
    mark_numbering,
    numbering_pending,
    publish,
    recover,
    recovery_pending,
)
from uyerip.services.errors import StorageError
from uyerip.services.numbering import FileIdentity


def test_recover_interrupted_publish_preserves_occupied_target(tmp_path: Path) -> None:
    old = tmp_path / "01. Song.flac"
    staged = tmp_path / ".uyerip-move-song"
    new = tmp_path / "02. Song.flac"
    journal = tmp_path / ".uyerip-renumber.json"
    staged.write_text("original")
    new.write_text("unmanaged")
    journal.write_text(
        json.dumps(
            {"phase": "publish", "moves": [[old.name, staged.name, new.name, staged.stat().st_ino]]}
        ),
    )

    with pytest.raises(StorageError, match="target is occupied"):
        recover(tmp_path)

    assert new.read_text() == "unmanaged"
    assert staged.read_text() == "original"
    new.unlink()
    recover(tmp_path)

    assert new.read_text() == "original"
    assert not staged.exists()
    assert not journal.exists()


@pytest.mark.parametrize("collision", ["unmanaged", "duplicate"])
def test_apply_renames_checks_all_destinations_before_moving(
    tmp_path: Path, collision: str
) -> None:
    first = tmp_path / "01. First.flac"
    second = tmp_path / "02. Second.flac"
    occupied = tmp_path / "03. Unmanaged.flac"
    for path in (first, second, occupied):
        path.write_text(path.name)
    if collision == "unmanaged":
        moves = {first: occupied.with_name(occupied.name.upper())}
    else:
        moves = {first: tmp_path / "shared.flac", second: tmp_path / "SHARED.FLAC"}

    with pytest.raises(StorageError, match="target"):
        apply_renames(tmp_path, moves)

    assert sorted(tmp_path.iterdir()) == [first, second, occupied]
    assert all(path.read_text() == path.name for path in (first, second, occupied))


@pytest.mark.parametrize(
    "state",
    [
        {"phase": "move", "moves": []},
        {"phase": "stage", "moves": [["../outside", ".uyerip-move-staged", "new", 1]]},
    ],
)
def test_recover_rejects_malformed_journal(tmp_path: Path, state: dict[str, object]) -> None:
    journal = tmp_path / ".uyerip-renumber.json"
    journal.write_text(json.dumps(state))

    with pytest.raises(StorageError, match="Cannot recover renumbering"):
        recover(tmp_path)

    assert json.loads(journal.read_text()) == state


def test_publish_preserves_occupied_target_and_numbering_checks_publication(tmp_path: Path) -> None:
    part = tmp_path / ".part.flac"
    target = tmp_path / "01. Song.flac"
    part.write_text("staged")
    mark_numbering(target, part)
    target.write_text("unknown")

    with pytest.raises(StorageError, match="Cannot publish"):
        publish(part, target)

    assert target.read_text() == "unknown"
    assert part.read_text() == "staged"
    assert not numbering_pending(tmp_path)

    target.unlink()
    publish(part, target)

    assert target.read_text() == "staged"
    assert not part.exists()
    assert recovery_pending(tmp_path)
    clear_numbering(tmp_path)
    assert not recovery_pending(tmp_path)


def test_publish_uses_exclusive_rename_without_hardlinks(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def fail_link(*args: object, **kwargs: object) -> None:
        raise OSError(errno.ENOTSUP, "hardlinks unsupported")

    monkeypatch.setattr(os, "link", fail_link)
    part = tmp_path / ".part.flac"
    target = tmp_path / "01. Song.flac"
    part.write_text("first")

    ensure_publish_supported(tmp_path)
    publish(part, target)

    assert target.read_text() == "first"
    assert not part.exists()

    expected = file_identity(target)
    assert expected is not None
    part.write_text("second")
    ensure_publish_supported(tmp_path, replacement=True)
    publish(part, target, expected)

    assert target.read_text() == "second"
    assert not part.exists()
    assert not recovery_pending(tmp_path)


def test_recover_replacement_restores_unverified_backup(tmp_path: Path) -> None:
    target = tmp_path / "01. Song.flac"
    part = tmp_path / ".part.flac"
    backup = tmp_path / ".uyerip-backup-song"
    journal = tmp_path / ".uyerip-replace.json"
    target.write_text("original")
    part.write_text("staged")
    backup.write_text("external replacement")
    journal.write_text(
        json.dumps(
            {
                "target": target.name,
                "backup": backup.name,
                "old": file_identity(target),
                "new": file_identity(part),
            }
        )
    )

    with pytest.raises(StorageError, match="Replacement conflict"):
        recover(tmp_path)

    assert target.read_text() == "original"
    assert backup.read_text() == "external replacement"
    assert journal.exists()

    target.unlink()
    recover(tmp_path)

    assert target.read_text() == "external replacement"
    assert not backup.exists()
    assert not journal.exists()


@pytest.mark.parametrize(
    "contents", ["[]", '{"target":"../outside"}', '{"target":"song","file":[true,0,0,0,0]}']
)
def test_numbering_rejects_invalid_journals(tmp_path: Path, contents: str) -> None:
    journal = tmp_path / ".uyerip-number-invalid.json"
    journal.write_text(contents)

    with pytest.raises(StorageError, match="Cannot read pending numbering"):
        numbering_pending(tmp_path)

    assert journal.read_text() == contents


def test_numbering_refuses_nonregular_source_and_journal(tmp_path: Path) -> None:
    part = tmp_path / ".part"
    part.symlink_to(tmp_path / "missing")
    with pytest.raises(StorageError, match="Numbering source is not a regular file"):
        mark_numbering(tmp_path / "track.flac", part)

    journal = tmp_path / ".uyerip-number-fifo.json"
    os.mkfifo(journal)
    with pytest.raises(StorageError, match="expected a regular journal file"):
        numbering_pending(tmp_path)


def test_publish_rejects_changed_source(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    part = tmp_path / ".part"
    other = tmp_path / "other"
    target = tmp_path / "track.flac"
    part.write_text("staged")
    other.write_text("substitute")
    real_open = os.open

    def substitute(path: Path, flags: int, mode: int = 0o777) -> int:
        if path == part:
            return real_open(other, flags, mode)
        return real_open(path, flags, mode)

    monkeypatch.setattr(os, "open", substitute)
    with pytest.raises(StorageError, match="Publication source changed"):
        publish(part, target)

    assert part.read_text() == "staged"
    assert not target.exists()


def test_publish_rejects_missing_source(tmp_path: Path) -> None:
    with pytest.raises(StorageError, match="Publication source is not a regular file"):
        publish(tmp_path / ".missing", tmp_path / "track.flac")


@pytest.mark.parametrize("occupied_staging", [False, True])
def test_recover_preserves_changed_rename_source(tmp_path: Path, occupied_staging: bool) -> None:
    original = tmp_path / "01. Song.flac"
    staged = tmp_path / ".uyerip-move-song"
    renamed = tmp_path / "02. Song.flac"
    real_source = tmp_path / "saved"
    real_source.write_text("original")
    original.write_text("different file")
    inode = real_source.stat().st_ino
    if occupied_staging:
        os.link(real_source, staged)
    journal = tmp_path / ".uyerip-renumber.json"
    journal.write_text(
        json.dumps({"phase": "stage", "moves": [[original.name, staged.name, renamed.name, inode]]})
    )

    with pytest.raises(StorageError, match="Renumbering source changed"):
        recover(tmp_path)

    assert original.read_text() == "different file"
    assert not renamed.exists()
    assert journal.exists()


def test_recover_rejects_invalid_replacement_names(tmp_path: Path) -> None:
    journal = tmp_path / ".uyerip-replace.json"
    journal.write_text(json.dumps({"target": "track.flac", "backup": "unmanaged.flac"}))

    with pytest.raises(StorageError, match="invalid replacement filenames"):
        recover(tmp_path)

    assert journal.exists()


def test_apply_renames_refuses_missing_source(tmp_path: Path) -> None:
    with pytest.raises(StorageError, match="Renumbering source changed"):
        apply_renames(tmp_path, {tmp_path / "source": tmp_path / "target"})


async def test_publication_probe_is_cached_per_instance_and_operation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[tuple[Path, bool]] = []

    def probe(directory: Path, *, replacement: bool = False) -> None:
        calls.append((directory, replacement))

    monkeypatch.setattr(library_store, "ensure_publish_supported", probe)
    store = library_store.FileLibraryStore(lambda path: None)
    other_directory = tmp_path / "other"
    async with store.lock_folder(tmp_path, tmp_path):
        await store.ensure_publish_supported(tmp_path)
        await store.ensure_publish_supported(tmp_path)
        await store.ensure_publish_supported(tmp_path, replacement=True)
    async with store.lock_folder(other_directory, tmp_path):
        await store.ensure_publish_supported(other_directory)
    other_store = library_store.FileLibraryStore(lambda path: None)
    async with other_store.lock_folder(tmp_path, tmp_path):
        await other_store.ensure_publish_supported(tmp_path)

    assert calls == [
        (tmp_path, False),
        (tmp_path, True),
        (other_directory, False),
        (tmp_path, False),
    ]


def test_mark_numbering_maps_write_errors(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    part = tmp_path / ".part"
    part.touch()

    def fail(source: Path, target: Path) -> None:
        raise OSError("disk full")

    monkeypatch.setattr(os, "replace", fail)
    with pytest.raises(StorageError, match=r"Cannot record numbering.*disk full"):
        mark_numbering(tmp_path / "track.flac", part)

    assert tuple(tmp_path.iterdir()) == (part,)


def test_clear_numbering_maps_unlink_errors(tmp_path: Path) -> None:
    journal = tmp_path / ".uyerip-number-invalid.json"
    journal.mkdir()

    with pytest.raises(StorageError, match="Cannot clear pending numbering"):
        clear_numbering(tmp_path)

    assert journal.is_dir()


async def test_walk_files_hides_internal_names(tmp_path: Path) -> None:
    for name in (".uyerip-part-a.flac", ".uyerip-backup-a.flac", ".uyerip.lock", "a.flac"):
        (tmp_path / name).touch()
    store = library_store.FileLibraryStore(lambda path: None)

    assert await store.walk_files(tmp_path) == (tmp_path / "a.flac",)


async def test_recover_removes_abandoned_temporary_files_once(tmp_path: Path) -> None:
    now = 1_000_000.0
    day = 24 * 60 * 60

    def leave(name: str, age: float) -> Path:
        path = tmp_path / name
        path.touch()
        os.utime(path, (now - age, now - age))
        return path

    abandoned = [leave(".uyerip-part-old.flac", day + 1), leave(".uyerip-probe-old", day + 1)]
    kept = [
        leave(".uyerip-part-fresh.flac", day - 1),
        leave(".uyerip-probe-fresh", day - 1),
        leave(".uyerip-backup-old", day * 9),
        leave(".uyerip-move-old", day * 9),
        leave("part.flac", day * 9),
    ]
    link = tmp_path / ".uyerip-part-link.flac"
    link.symlink_to(kept[-1])
    os.utime(link, (0, 0), follow_symlinks=False)
    folder = tmp_path / ".uyerip-part-folder"
    folder.mkdir()
    os.utime(folder, (0, 0))
    store = library_store.FileLibraryStore(lambda path: None, now=lambda: now)

    await store.recover(tmp_path)

    assert not any(path.exists() for path in abandoned)
    assert set(os.listdir(tmp_path)) == {path.name for path in (*kept, link, folder)}

    late = leave(".uyerip-part-late.flac", day + 1)
    await store.recover(tmp_path)
    assert late.exists()

    await library_store.FileLibraryStore(lambda path: None, now=lambda: now).recover(tmp_path)
    assert not late.exists()


async def test_recover_ignores_failures_to_remove_temporary_files(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    names = ("denied", "gone", "removable")
    denied, gone, removable = (tmp_path / f".uyerip-part-{name}.flac" for name in names)
    for path in (denied, gone, removable):
        path.touch()
        os.utime(path, (0, 0))
    unlink = Path.unlink

    def fail(path: Path, missing_ok: bool = False) -> None:
        if path == denied:
            raise PermissionError("denied")
        unlink(path, missing_ok)
        if path == gone:
            raise FileNotFoundError("removed by another process")

    monkeypatch.setattr(Path, "unlink", fail)

    await library_store.FileLibraryStore(lambda path: None).recover(tmp_path)

    assert os.listdir(tmp_path) == [denied.name]


async def test_recover_ignores_a_folder_that_cannot_be_listed(tmp_path: Path) -> None:
    await library_store.FileLibraryStore(lambda path: None).recover(tmp_path / "missing")


def _fake_platform(
    monkeypatch: pytest.MonkeyPatch, platform: str, **functions: Callable[..., int]
) -> None:
    monkeypatch.setattr(library_store, "sys", SimpleNamespace(platform=platform))
    monkeypatch.setattr(library_store, "_libc", SimpleNamespace(**functions))


def _replaceable(tmp_path: Path) -> tuple[Path, Path, FileIdentity]:
    part = tmp_path / ".part.flac"
    target = tmp_path / "01. Song.flac"
    part.write_text("new")
    target.write_text("original")
    expected = file_identity(target)
    assert expected is not None
    return part, target, expected


@pytest.mark.parametrize(
    ("platform", "function"), [("linux", "renameat2"), ("darwin", "renamex_np")]
)
def test_publish_replaces_through_platform_exclusive_rename(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, platform: str, function: str
) -> None:
    flags: list[int] = []

    def rename(*args: object) -> int:
        source, target = (Path(os.fsdecode(arg)) for arg in args if isinstance(arg, bytes))
        flags.append(cast(int, args[-1]))
        if target.exists():
            ctypes.set_errno(errno.EEXIST)
            return -1
        os.rename(source, target)
        return 0

    part, target, expected = _replaceable(tmp_path)
    _fake_platform(monkeypatch, platform, **{function: rename})

    publish(part, target, expected)

    assert target.read_text() == "new"
    assert list(tmp_path.iterdir()) == [target]
    assert flags == [1 if platform == "linux" else 4]


@pytest.mark.parametrize(
    ("platform", "functions", "code"),
    [
        ("linux", {"renameat2": errno.EINVAL}, errno.EINVAL),
        ("darwin", {"renamex_np": errno.EACCES}, errno.EACCES),
        ("linux", {}, errno.ENOTSUP),
        ("win32", {}, errno.ENOTSUP),
    ],
)
def test_publish_keeps_both_files_when_exclusive_rename_fails(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    platform: str,
    functions: dict[str, int],
    code: int,
) -> None:
    def failing(result: int) -> Callable[..., int]:
        def rename(*args: object) -> int:
            ctypes.set_errno(result)
            return -1

        return rename

    part, target, expected = _replaceable(tmp_path)
    _fake_platform(
        monkeypatch, platform, **{name: failing(result) for name, result in functions.items()}
    )

    with pytest.raises(StorageError, match="Cannot publish") as raised:
        publish(part, target, expected)

    assert isinstance(raised.value.__cause__, OSError)
    assert raised.value.__cause__.errno == code
    assert target.read_text() == "original"
    assert part.read_text() == "new"
    assert sorted(tmp_path.iterdir()) == [part, target]


def test_failed_publication_probe_leaves_only_user_files(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    song = tmp_path / "01. Song.flac"
    song.write_text("original")
    _fake_platform(monkeypatch, "linux")

    with pytest.raises(StorageError, match="Cannot publish files in"):
        ensure_publish_supported(tmp_path, replacement=True)

    assert list(tmp_path.iterdir()) == [song]
    assert song.read_text() == "original"


@pytest.mark.parametrize("contents", ["original", None])
def test_recover_drops_replacement_journal_without_backup(
    tmp_path: Path, contents: str | None
) -> None:
    target = tmp_path / "01. Song.flac"
    if contents is not None:
        target.write_text(contents)
    identity = [0, 0, 0, 0, 0]
    journal = tmp_path / ".uyerip-replace.json"
    journal.write_text(
        json.dumps(
            {
                "target": target.name,
                "backup": ".uyerip-backup-gone",
                "old": identity,
                "new": identity,
            }
        )
    )

    recover(tmp_path)

    assert not journal.exists()
    assert list(tmp_path.iterdir()) == ([] if contents is None else [target])
    assert contents is None or target.read_text() == contents


def test_publish_restores_target_changed_during_replacement(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    part, target, expected = _replaceable(tmp_path)
    real_rename = library_store._exclusive_rename

    def rename_after_edit(source: Path, destination: Path) -> None:
        # Another process edits the target after it was checked.
        if source == target:
            target.write_text("edited by someone else")
        real_rename(source, destination)

    monkeypatch.setattr(library_store, "_exclusive_rename", rename_after_edit)

    with pytest.raises(StorageError, match="Replacement target changed"):
        publish(part, target, expected)

    assert target.read_text() == "edited by someone else"
    assert part.read_text() == "new"
    assert sorted(tmp_path.iterdir()) == [part, target]


def test_recover_finishes_a_move_whose_source_is_already_removed(tmp_path: Path) -> None:
    new = tmp_path / "02. Song.flac"
    new.write_text("original")
    journal = tmp_path / ".uyerip-renumber.json"
    move = ["01. Song.flac", ".uyerip-move-song", new.name, new.stat().st_ino]
    journal.write_text(json.dumps({"phase": "publish", "moves": [move]}))

    recover(tmp_path)

    assert new.read_text() == "original"
    assert list(tmp_path.iterdir()) == [new]


async def test_lock_folder_refuses_a_directory_that_escapes_the_root(tmp_path: Path) -> None:
    root, outside = tmp_path / "root", tmp_path / "outside"
    root.mkdir()
    outside.mkdir()
    (root / "link").symlink_to(outside, target_is_directory=True)
    store = library_store.FileLibraryStore(lambda path: None)

    with pytest.raises(StorageError, match="escapes download root"):
        async with store.lock_folder(root / "link" / "Album", root):
            pass

    assert list(outside.iterdir()) == []
