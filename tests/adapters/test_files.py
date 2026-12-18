from pathlib import Path

import pytest

from uyerip.adapters.files import atomic_write_bytes, remove_file
from uyerip.adapters.lyrics import write_lrc
from uyerip.services.models import Lyrics


def test_atomic_write_creates_parents_and_replaces(tmp_path: Path) -> None:
    target = tmp_path / "a" / "b.bin"

    atomic_write_bytes(target, b"one")
    atomic_write_bytes(target, b"two")

    assert target.read_bytes() == b"two"
    assert [path.name for path in target.parent.iterdir()] == ["b.bin"]


def test_atomic_write_failure_keeps_old_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    target = tmp_path / "b.bin"
    target.write_bytes(b"old")

    def broken(source: str, destination: Path) -> None:
        raise OSError("disk full")

    monkeypatch.setattr("os.replace", broken)

    with pytest.raises(OSError, match="disk full"):
        atomic_write_bytes(target, b"new")

    assert target.read_bytes() == b"old"
    assert [path.name for path in tmp_path.iterdir()] == ["b.bin"]


def test_remove_file_ignores_missing(tmp_path: Path) -> None:
    present = tmp_path / "x"
    present.write_bytes(b"1")

    remove_file(present)
    remove_file(present)

    assert not present.exists()


def test_write_lrc(tmp_path: Path) -> None:
    path = tmp_path / "song.lrc"

    assert write_lrc(path, Lyrics(plain="plain", synced="[00:01.00] hi\n\n"))
    assert path.read_text(encoding="utf-8") == "[00:01.00] hi\n"


@pytest.mark.parametrize("lyrics", [None, Lyrics(plain="only plain"), Lyrics(synced="  \n")])
def test_write_lrc_without_synced_lyrics(tmp_path: Path, lyrics: Lyrics | None) -> None:
    path = tmp_path / "song.lrc"

    assert not write_lrc(path, lyrics)
    assert not path.exists()
