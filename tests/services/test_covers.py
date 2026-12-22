import asyncio
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path

import pytest

from tests.services.fakes import PLAYLIST_ID, Harness, make_album, make_track
from uyerip.services.covers import COVER_CACHE_SIZE, CoverPorts, Covers, cover_directory
from uyerip.services.jobs import ArtworkOptions, DownloadOptions
from uyerip.services.models import (
    AlbumType,
    ItemKind,
    ItemRef,
    Playlist,
    PlaylistContext,
    PlaylistLayout,
    Quality,
    TrackJob,
)
from uyerip.services.naming import LayoutOptions, NamingOptions

COVER = b"jpeg:cover-10:1280"


@pytest.fixture
def harness() -> Harness:
    return Harness()


@pytest.fixture
def options(tmp_path: Path) -> DownloadOptions:
    return DownloadOptions(output_dir=tmp_path)


def make_covers(harness: Harness, options: DownloadOptions) -> Covers:
    ports = harness.ports

    async def publish(part: Path, path: Path) -> None:
        await ports.library.publish(part, path, None)

    assert options.output_dir is not None
    cover_ports = CoverPorts(
        ports.artwork, ports.library, ports.run_blocking, ports.save_cover, publish
    )
    return Covers(cover_ports, options, options.output_dir)


def make_job(directory: Path) -> TrackJob:
    album = make_album()
    track = make_track("1", album)
    return TrackJob(
        ref=track.ref,
        track=track,
        album=album,
        directory=directory,
        stem="01. Song",
        quality=Quality.LOSSLESS,
        cover_id=album.cover_id,
    )


def make_audio(directory: Path) -> Path:
    directory.mkdir(parents=True, exist_ok=True)
    return directory / "01. Song.flac"


def temporary_files(root: Path) -> list[Path]:
    return list(root.rglob(".uyerip-part-*"))


def playlist_context(layout: PlaylistLayout) -> PlaylistContext:
    ref = ItemRef(ItemKind.PLAYLIST, PLAYLIST_ID)
    return PlaylistContext(Playlist(PLAYLIST_ID, "Mix"), ref, position=1, layout=layout)


async def test_embedded_cover_is_fetched_once(
    harness: Harness, options: DownloadOptions, tmp_path: Path
) -> None:
    covers = make_covers(harness, options)
    job = make_job(tmp_path)

    assert await covers.embedded(job) == (COVER, ())
    assert await covers.embedded(job) == (COVER, ())
    assert harness.artwork.calls == [("cover-10", 1280)]


async def test_embedded_cover_can_be_absent(
    harness: Harness, options: DownloadOptions, tmp_path: Path
) -> None:
    disabled = make_covers(harness, replace(options, artwork=ArtworkOptions(embed=False)))
    covers = make_covers(harness, options)

    assert await disabled.embedded(make_job(tmp_path)) == (None, ())
    assert await covers.embedded(replace(make_job(tmp_path), cover_id=None)) == (None, ())
    assert harness.artwork.calls == []


async def test_embedded_cover_failure_is_a_warning(
    harness: Harness, options: DownloadOptions, tmp_path: Path
) -> None:
    harness.artwork.error = OSError("offline")

    cover, warnings = await make_covers(harness, options).embedded(make_job(tmp_path))

    assert cover is None
    assert warnings == ("Cover not embedded: offline",)


async def test_cache_drops_the_least_recently_used_cover(
    harness: Harness, options: DownloadOptions, tmp_path: Path
) -> None:
    covers = make_covers(harness, options)
    jobs = [
        replace(make_job(tmp_path), cover_id=str(number)) for number in range(COVER_CACHE_SIZE + 1)
    ]

    for job in [*jobs, jobs[-1], jobs[0]]:
        await covers.embedded(job)

    assert [cover_id for cover_id, _ in harness.artwork.calls] == [
        *(str(number) for number in range(COVER_CACHE_SIZE + 1)),
        "0",
    ]


async def test_concurrent_saves_publish_one_cover(
    harness: Harness, options: DownloadOptions, tmp_path: Path
) -> None:
    covers = make_covers(harness, options)
    audio = make_audio(tmp_path / "Album")
    job = make_job(audio.parent)

    results = await asyncio.gather(covers.save(job, audio), covers.save(job, audio))

    assert list(results) == [None, None]
    assert await covers.save(job, audio) is None

    assert (audio.parent / "cover.jpg").read_bytes() == COVER
    assert len(harness.covers_saved) == 1
    assert temporary_files(tmp_path) == []


async def test_multidisc_cover_goes_to_the_album_folder(
    harness: Harness, options: DownloadOptions, tmp_path: Path
) -> None:
    audio = make_audio(tmp_path / "Album" / "Disc 2")
    job = make_job(audio.parent)
    job = replace(job, album=replace(job.album, disctotal=2))

    assert await make_covers(harness, options).save(job, audio) is None

    assert (tmp_path / "Album" / "cover.jpg").read_bytes() == COVER
    assert not (audio.parent / "cover.jpg").exists()


@pytest.mark.parametrize(
    "change",
    [
        lambda base: replace(base, artwork=ArtworkOptions(save=False)),
        lambda base: replace(base, layout=LayoutOptions(enabled=True, track="Music/{title}")),
        lambda base: replace(base, naming=NamingOptions(album_folder="{album}")),
    ],
)
async def test_no_cover_file_outside_built_in_release_folders(
    harness: Harness,
    options: DownloadOptions,
    tmp_path: Path,
    change: Callable[[DownloadOptions], DownloadOptions],
) -> None:
    audio = make_audio(tmp_path / "Album")
    covers = make_covers(harness, change(options))

    assert await covers.save(make_job(audio.parent), audio) is None

    assert harness.artwork.calls == []
    assert harness.covers_saved == []


async def test_no_cover_file_for_direct_tracks_singles_and_playlist_folders(
    harness: Harness, options: DownloadOptions, tmp_path: Path
) -> None:
    covers = make_covers(harness, options)
    audio = make_audio(tmp_path / "Album")
    job = make_job(audio.parent)
    jobs = [
        replace(job, source=job.ref),
        replace(job, album=replace(job.album, type=AlbumType.SINGLE)),
        replace(job, playlist=playlist_context(PlaylistLayout.FOLDER)),
        replace(job, cover_id=None),
    ]

    for item in jobs:
        assert await covers.save(item, audio) is None

    assert harness.covers_saved == []


def test_cover_directory(tmp_path: Path) -> None:
    job = make_job(tmp_path / "Album")
    single = replace(job, album=replace(job.album, type=AlbumType.SINGLE))
    library = replace(job, playlist=playlist_context(PlaylistLayout.LIBRARY))

    assert cover_directory(library, NamingOptions()) == job.directory
    assert cover_directory(single, NamingOptions(singles_in_album_folder=False)) is None


async def test_existing_cover_is_kept_and_reported_once_when_forced(
    harness: Harness, options: DownloadOptions, tmp_path: Path
) -> None:
    audio = make_audio(tmp_path / "Album")
    cover = audio.parent / "cover.jpg"
    cover.write_bytes(b"old")
    job = make_job(audio.parent)
    forced = make_covers(harness, replace(options, force=True))

    assert await make_covers(harness, options).save(job, audio) is None
    assert await forced.save(job, audio) == f"Cover not saved: {cover} already exists"
    assert await forced.save(job, audio) is None

    assert cover.read_bytes() == b"old"
    assert harness.artwork.calls == []


async def test_failed_save_cleans_up_and_can_be_retried(
    harness: Harness, options: DownloadOptions, tmp_path: Path
) -> None:
    covers = make_covers(harness, options)
    audio = make_audio(tmp_path / "Album")
    job = make_job(audio.parent)
    harness.artwork.next_error = OSError("offline")

    assert await covers.save(job, audio) == "Cover not saved: offline"
    assert list(audio.parent.iterdir()) == []
    assert await covers.save(job, audio) is None

    assert (audio.parent / "cover.jpg").read_bytes() == COVER


async def test_cover_name_must_be_a_jpeg(
    harness: Harness, options: DownloadOptions, tmp_path: Path
) -> None:
    audio = make_audio(tmp_path / "Album")
    covers = make_covers(harness, replace(options, artwork=ArtworkOptions(file_name="a.flac")))

    warning = await covers.save(make_job(audio.parent), audio)

    assert warning == "Cover not saved: the cover name must have a JPEG extension"
    assert harness.artwork.calls == []


async def test_cover_folder_must_stay_in_the_download_root(
    harness: Harness, options: DownloadOptions, tmp_path: Path
) -> None:
    root, outside = tmp_path / "root", tmp_path / "outside"
    root.mkdir()
    outside.mkdir()
    (root / "Album").symlink_to(outside, target_is_directory=True)
    covers = make_covers(harness, replace(options, output_dir=root))

    warning = await covers.save(make_job(root / "Album"), root / "Album" / "01. Song.flac")

    assert warning == "Cover not saved: the cover directory escapes the download root"
    assert list(outside.iterdir()) == []


async def test_close_cancels_running_fetches(
    harness: Harness, options: DownloadOptions, tmp_path: Path
) -> None:
    covers = make_covers(harness, options)
    fetch = asyncio.create_task(covers.embedded(make_job(tmp_path)))
    await asyncio.sleep(0)

    covers.close()

    with pytest.raises(asyncio.CancelledError):
        await fetch
