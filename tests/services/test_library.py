import errno
import json
import os
from datetime import date
from pathlib import Path

import pytest

from tests.services.fakes import NOW
from uyerip.services.errors import StorageError
from uyerip.services.library import (
    apply_renames,
    clear_numbering,
    ensure_publish_supported,
    file_identity,
    mark_numbering,
    numbering_pending,
    publish,
    recover,
    recovery_pending,
    renames,
)
from uyerip.services.models import AlbumType, MediaIdentity, MediaRole, Quality


def test_chronological_renumber_preserves_formats_and_unmanaged_names(tmp_path: Path) -> None:
    unmanaged = tmp_path / "01. unmanaged.flac"
    later = tmp_path / "02. Later.flac"
    earlier = tmp_path / "03. Earlier.flac"
    earlier_mp3 = earlier.with_suffix(".mp3")
    paths = (unmanaged, later, earlier, earlier_mp3)
    for path in paths:
        path.write_text(path.name)
    later_identity = MediaIdentity(
        "2",
        "12",
        AlbumType.SINGLE,
        date(2020, 1, 1),
        "track",
        NOW,
        Quality.LOSSLESS,
        MediaRole.ORIGINAL,
        numbered=True,
    )
    earlier_identity = MediaIdentity(
        "1",
        "11",
        AlbumType.SINGLE,
        date(2019, 1, 1),
        "track",
        NOW,
        Quality.LOSSLESS,
        MediaRole.ORIGINAL,
        numbered=True,
    )
    identities = {later: later_identity, earlier: earlier_identity, earlier_mp3: earlier_identity}

    moves = renames(tmp_path, identities.get)
    apply_renames(tmp_path, moves)

    assert set(moves) == {later, earlier, earlier_mp3}
    assert sorted(p.name for p in tmp_path.iterdir()) == [
        "01. unmanaged.flac",
        "02. Earlier.flac",
        "02. Earlier.mp3",
        "03. Later.flac",
    ]
    assert unmanaged.read_text() == unmanaged.name
    assert all(target.read_text() == source.name for source, target in moves.items())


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
