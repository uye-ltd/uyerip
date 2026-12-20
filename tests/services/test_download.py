import asyncio
from dataclasses import replace
from pathlib import Path

import pytest

from tests.services.fakes import (
    NOW,
    PLAYLIST_ID,
    Harness,
    make_album,
    make_track,
)
from uyerip.services.download import (
    PROGRESS_STEP_BYTES,
    conversion_target,
    download,
    part_path,
    require_complete,
)
from uyerip.services.errors import (
    AssetNotReadyError,
    AuthRequiredError,
    DownloadIncompleteError,
    NotFoundError,
    PlaybackDeniedError,
    RunCancelledError,
    StorageError,
    TidalApiError,
    ToolMissingError,
)
from uyerip.services.jobs import (
    ArtworkOptions,
    Codec,
    ConversionMode,
    ConversionOptions,
    DownloadOptions,
    DownloadRequest,
    ItemResolved,
    MetadataOptions,
    RunFinished,
    TrackFinished,
    TrackProgress,
    TrackStarted,
)
from uyerip.services.models import (
    AlbumType,
    DownloadRecord,
    ItemKind,
    ItemRef,
    Lyrics,
    OutcomeStatus,
    Playlist,
    PlaylistLayout,
    Quality,
    RunReport,
)

ALBUM_REF = ItemRef(ItemKind.ALBUM, "10")
PLAYLIST_REF = ItemRef(ItemKind.PLAYLIST, PLAYLIST_ID)
ALBUM_DIR = "Artist - 2020 - Album"
LYRICS = Lyrics(plain="la", synced="[00:01.00]la")
MP3_COPY = ConversionOptions(codec=Codec.MP3, mode=ConversionMode.COPY)
MP3_REPLACE = ConversionOptions(codec=Codec.MP3, mode=ConversionMode.REPLACE)


@pytest.fixture
def harness() -> Harness:
    harness = Harness()
    album = make_album()
    harness.catalog.add_album(album, [make_track("1", album, 1), make_track("2", album, 2)])
    return harness


@pytest.fixture
def options(tmp_path: Path) -> DownloadOptions:
    return DownloadOptions(output_dir=tmp_path)


async def run(harness: Harness, options: DownloadOptions, *refs: ItemRef) -> RunReport:
    request = DownloadRequest("req-1", refs or (ALBUM_REF,), options)
    return await download(request, harness.ports, harness.sink, harness.cancel)


def files(root: Path) -> list[str]:
    return sorted(str(path.relative_to(root)) for path in root.rglob("*") if path.is_file())


def parts(root: Path) -> list[Path]:
    return list(root.rglob("*.part.*"))


def by_ref(report: RunReport) -> dict[str, OutcomeStatus]:
    return {str(outcome.ref): outcome.status for outcome in report.outcomes}


async def test_album_happy_path(harness: Harness, options: DownloadOptions, tmp_path: Path) -> None:
    harness.catalog.lyrics["1"] = LYRICS

    report = await run(harness, options)

    album_dir = tmp_path / ALBUM_DIR
    assert files(tmp_path) == [
        f"{ALBUM_DIR}/01. Artist - Song 1.flac",
        f"{ALBUM_DIR}/01. Artist - Song 1.lrc",
        f"{ALBUM_DIR}/02. Artist - Song 2.flac",
        f"{ALBUM_DIR}/cover.jpg",
    ]
    assert require_complete(report) is report
    assert (report.downloaded, report.started_at, report.finished_at) == (2, NOW, NOW)
    first = report.outcomes[0]
    assert first.path == album_dir / "01. Artist - Song 1.flac"
    assert (first.quality, first.source, first.warnings) == (Quality.LOSSLESS, ALBUM_REF, ())
    tags = harness.tagger.written["01. Artist - Song 1.part.flac"]
    assert (tags.cover, tags.lyrics, tags.replaygain) == (b"jpeg:cover-10:1280", LYRICS, True)
    assert harness.tagger.written["02. Artist - Song 2.part.flac"].lyrics is None
    assert harness.covers_saved == [album_dir / "cover.jpg"]
    record = harness.ledger.downloads["1"]
    assert record == DownloadRecord(
        "1", first.path, Quality.LOSSLESS, NOW, 16, 44100, "ISRC1", "10", ()
    )
    assert [type(event) for event in harness.sink.events[:1]] == [ItemResolved]
    assert harness.sink.of(ItemResolved)[0].track_count == 2
    assert len(harness.sink.of(TrackStarted)) == len(harness.sink.of(TrackFinished)) == 2
    assert harness.sink.of(RunFinished) == [RunFinished(report)]


async def test_one_failing_track_does_not_stop_the_album(
    harness: Harness, options: DownloadOptions
) -> None:
    harness.streams.errors["2"] = TidalApiError("server error")

    report = await run(harness, options)

    assert by_ref(report) == {"track:1": OutcomeStatus.DOWNLOADED, "track:2": OutcomeStatus.FAILED}
    assert report.outcomes[1].reason == "server error"
    assert harness.ledger.failures[ItemRef(ItemKind.TRACK, "2")].reason == "server error"
    with pytest.raises(DownloadIncompleteError, match="1 of 2 items failed"):
        require_complete(report)


async def test_unexpected_error_fails_only_its_track(
    harness: Harness, options: DownloadOptions, tmp_path: Path
) -> None:
    harness.tagger.errors["1"] = RuntimeError()

    report = await run(harness, options)

    assert by_ref(report)["track:1"] is OutcomeStatus.FAILED
    assert report.outcomes[0].reason == "RuntimeError"
    assert not parts(tmp_path)


async def test_quality_falls_back(harness: Harness, options: DownloadOptions) -> None:
    harness.streams.allowed["1"] = {Quality.HIGH, Quality.LOW}

    report = await run(harness, options)

    assert report.outcomes[0].quality is Quality.HIGH
    assert report.outcomes[0].path is not None
    assert report.outcomes[0].path.suffix == ".m4a"
    assert [call for call in harness.streams.calls if call[0] == "1"] == [
        ("1", Quality.LOSSLESS),
        ("1", Quality.HIGH),
    ]


async def test_required_flac_fails_only_the_track(
    harness: Harness, options: DownloadOptions
) -> None:
    harness.streams.allowed["1"] = {Quality.HIGH}

    report = await run(harness, replace(options, require_flac=True, conversion=MP3_COPY))

    assert report.outcomes[0].status is OutcomeStatus.FAILED
    assert report.outcomes[0].reason == "FLAC unavailable: LOSSLESS unavailable for 1"
    assert harness.streams.calls.count(("1", Quality.LOSSLESS)) == 1
    assert ("1", Quality.HIGH) not in harness.streams.calls
    assert report.outcomes[1].status is OutcomeStatus.DOWNLOADED
    assert report.outcomes[1].path is not None
    assert report.outcomes[1].path.suffix == ".flac"
    assert report.outcomes[1].extra_paths[0].suffix == ".mp3"


async def test_no_stream_at_any_quality_fails(harness: Harness, options: DownloadOptions) -> None:
    harness.streams.allowed["1"] = set()

    report = await run(harness, options)

    assert report.outcomes[0].status is OutcomeStatus.FAILED
    assert report.outcomes[0].reason == "LOW unavailable for 1"
    assert len([call for call in harness.streams.calls if call[0] == "1"]) == 3


async def test_asset_not_ready_everywhere_denies_playback_once(
    harness: Harness, options: DownloadOptions
) -> None:
    for track_id in ("1", "2"):
        harness.streams.errors[track_id] = AssetNotReadyError("Asset is not ready for playback")

    with pytest.raises(PlaybackDeniedError, match="import-desktop"):
        await run(harness, options)

    assert harness.ledger.failures == {}


async def test_asset_not_ready_on_a_non_streamable_track_fails_only_it(
    harness: Harness, options: DownloadOptions
) -> None:
    harness.catalog.tracks["2"] = replace(harness.catalog.tracks["2"], streamable=False)
    harness.catalog.album_tracks["10"][1] = harness.catalog.tracks["2"]
    harness.streams.errors["2"] = AssetNotReadyError("Asset is not ready for playback")

    report = await run(harness, options)

    assert by_ref(report) == {"track:1": OutcomeStatus.DOWNLOADED, "track:2": OutcomeStatus.FAILED}
    assert report.outcomes[1].reason == "Asset is not ready for playback"


async def test_asset_not_ready_on_lossless_falls_back_to_high(
    harness: Harness, options: DownloadOptions
) -> None:
    harness.streams.not_ready = {Quality.LOSSLESS}

    report = await run(harness, options)

    assert by_ref(report) == {
        "track:1": OutcomeStatus.DOWNLOADED,
        "track:2": OutcomeStatus.DOWNLOADED,
    }
    assert report.outcomes[0].quality is Quality.HIGH


async def test_skips_tracks_in_the_ledger_unless_forced(
    harness: Harness, options: DownloadOptions
) -> None:
    await run(harness, options)
    harness.fetcher.fetched.clear()

    skipped = await run(harness, options)
    forced = await run(harness, replace(options, force=True))

    assert skipped.skipped == 2
    assert skipped.outcomes[0].reason == "already downloaded"
    assert skipped.outcomes[0].path == forced.outcomes[0].path
    assert forced.downloaded == 2
    assert sorted(harness.fetcher.fetched) == ["1", "2"]


async def test_without_database_skips_existing_files_only(
    harness: Harness, options: DownloadOptions, tmp_path: Path
) -> None:
    options = replace(options, use_db=False, conversion=MP3_REPLACE)
    existing = tmp_path / ALBUM_DIR / "01. Artist - Song 1.mp3"
    existing.parent.mkdir()
    existing.write_bytes(b"x")

    report = await run(harness, options)

    assert by_ref(report) == {"track:1": OutcomeStatus.SKIPPED, "track:2": OutcomeStatus.DOWNLOADED}
    assert report.outcomes[0].path == existing
    assert harness.ledger.calls == {}


async def test_without_database_failures_are_not_recorded(
    harness: Harness, options: DownloadOptions
) -> None:
    harness.streams.errors["1"] = NotFoundError("gone")

    await run(harness, replace(options, use_db=False))

    assert harness.ledger.calls == {}


@pytest.mark.parametrize(
    ("conversion", "names"),
    [
        (None, ("01. Artist - Song 1.flac",)),
        (MP3_REPLACE, ("01. Artist - Song 1.mp3",)),
        (MP3_COPY, ("01. Artist - Song 1.flac", "01. Artist - Song 1.mp3")),
    ],
)
async def test_dry_run_plans_paths_without_io(
    harness: Harness,
    options: DownloadOptions,
    tmp_path: Path,
    conversion: ConversionOptions | None,
    names: tuple[str, ...],
) -> None:
    report = await run(harness, replace(options, dry_run=True, conversion=conversion))

    outcome = report.outcomes[0]
    assert (report.planned, outcome.status, outcome.quality) == (
        2,
        OutcomeStatus.PLANNED,
        Quality.LOSSLESS,
    )
    assert (outcome.path, *outcome.extra_paths) == tuple(tmp_path / ALBUM_DIR / n for n in names)
    assert files(tmp_path) == []
    assert harness.streams.calls == []
    assert "record_download" not in harness.ledger.calls


async def test_dry_run_does_not_record_failures(harness: Harness, options: DownloadOptions) -> None:
    harness.catalog.errors["get_album:10"] = NotFoundError("missing")

    report = await run(harness, replace(options, dry_run=True))

    assert report.failed == 1
    assert "record_failure" not in harness.ledger.calls


async def test_lyrics_absent_or_failing(
    harness: Harness, options: DownloadOptions, tmp_path: Path
) -> None:
    harness.catalog.errors["get_lyrics:2"] = TidalApiError("lyrics service")

    report = await run(harness, options)

    assert report.downloaded == 2
    assert harness.lrc_written == []
    assert all(tags.lyrics is None for tags in harness.tagger.written.values())


async def test_lyrics_and_credits_turned_off(harness: Harness, options: DownloadOptions) -> None:
    metadata = MetadataOptions(embed_lyrics=False, write_lrc=False, credits=False)

    await run(harness, replace(options, metadata=metadata))

    assert not any(
        key.startswith(("get_lyrics", "get_album_credits")) for key in harness.catalog.calls
    )


async def test_lrc_failure_is_a_warning(harness: Harness, options: DownloadOptions) -> None:
    harness.catalog.lyrics["1"] = LYRICS
    harness.lrc_error = OSError("disk full")

    report = await run(harness, options)

    assert report.outcomes[0].status is OutcomeStatus.DOWNLOADED
    assert report.outcomes[0].warnings == ("Lyrics file not written: disk full",)


async def test_cover_failure_is_not_fatal(harness: Harness, options: DownloadOptions) -> None:
    harness.artwork.error = TidalApiError("cdn down")

    report = await run(harness, options)

    assert report.downloaded == 2
    warnings = {warning for outcome in report.outcomes for warning in outcome.warnings}
    assert warnings == {"Cover not embedded: cdn down", "Cover not saved: cdn down"}
    assert harness.tagger.written["01. Artist - Song 1.part.flac"].cover is None


async def test_cover_save_failure_and_existing_cover(
    harness: Harness, options: DownloadOptions, tmp_path: Path
) -> None:
    harness.cover_save_error = OSError("read-only")

    failed = await run(harness, options)
    harness.cover_save_error = None
    harness.ledger.downloads.clear()
    (tmp_path / ALBUM_DIR / "cover.jpg").write_bytes(b"old")
    await run(harness, options)

    warnings = [warning for outcome in failed.outcomes for warning in outcome.warnings]
    assert warnings == ["Cover not saved: read-only"]
    assert harness.covers_saved == []


async def test_no_cover_for_playlist_folders_singles_and_disabled(
    harness: Harness, options: DownloadOptions
) -> None:
    single = replace(make_album("20", "Single"), type=AlbumType.SINGLE, cover_id=None)
    harness.catalog.add_album(single, [make_track("21", single)])
    harness.catalog.add_album(
        replace(make_album("30", "Other"), type=AlbumType.SINGLE),
        [make_track("31", make_album("30", "Other"))],
    )
    artwork = ArtworkOptions(embed=False)

    await run(
        harness,
        replace(options, artwork=artwork),
        ItemRef(ItemKind.ALBUM, "20"),
        ItemRef(ItemKind.ALBUM, "30"),
    )
    await run(harness, replace(options, artwork=ArtworkOptions(save=False), force=True))

    assert harness.covers_saved == []
    assert harness.artwork.calls == [("cover-10", 1280)]


async def test_disc_subfolders_save_cover_in_album_folder(
    harness: Harness, options: DownloadOptions, tmp_path: Path
) -> None:
    album = replace(make_album("40", "Double"), disctotal=2)
    harness.catalog.add_album(
        album, [make_track("41", album), replace(make_track("42", album), discnumber=2)]
    )

    await run(harness, options, ItemRef(ItemKind.ALBUM, "40"))

    folder = "Artist - 2020 - Double"
    assert files(tmp_path) == [
        f"{folder}/Disc 1/01. Artist - Song 41.flac",
        f"{folder}/Disc 2/01. Artist - Song 42.flac",
        f"{folder}/cover.jpg",
    ]


async def test_conversion_copy_keeps_both(
    harness: Harness, options: DownloadOptions, tmp_path: Path
) -> None:
    report = await run(harness, replace(options, conversion=MP3_COPY))

    album_dir = tmp_path / ALBUM_DIR
    outcome = report.outcomes[0]
    assert outcome.path == album_dir / "01. Artist - Song 1.flac"
    assert outcome.extra_paths == (album_dir / "01. Artist - Song 1.mp3",)
    assert harness.ledger.downloads["1"].extra_paths == outcome.extra_paths
    assert "01. Artist - Song 1.part.mp3" in harness.tagger.written
    assert all(path.exists() for path in (outcome.path, *outcome.extra_paths))


async def test_conversion_replace_removes_original(
    harness: Harness, options: DownloadOptions, tmp_path: Path
) -> None:
    report = await run(harness, replace(options, conversion=MP3_REPLACE))

    assert files(tmp_path) == [
        f"{ALBUM_DIR}/01. Artist - Song 1.mp3",
        f"{ALBUM_DIR}/02. Artist - Song 2.mp3",
        f"{ALBUM_DIR}/cover.jpg",
    ]
    assert report.outcomes[0].extra_paths == ()
    assert harness.ledger.downloads["1"].path == tmp_path / ALBUM_DIR / "01. Artist - Song 1.mp3"


async def test_same_codec_replace_overwrites_and_copy_gets_suffix(tmp_path: Path) -> None:
    source = tmp_path / "a.flac"
    flac_copy = ConversionOptions(codec=Codec.FLAC)

    assert (
        conversion_target(source, ConversionOptions(codec=Codec.FLAC, mode=ConversionMode.REPLACE))
        == source
    )
    assert conversion_target(source, flac_copy) == tmp_path / "a (FLAC).flac"
    assert (
        conversion_target(source, replace(flac_copy, copy_suffix=".16")) == tmp_path / "a.16.flac"
    )
    assert part_path(source) == tmp_path / "a.part.flac"


async def test_same_codec_replace_keeps_one_file(
    harness: Harness, options: DownloadOptions, tmp_path: Path
) -> None:
    conversion = ConversionOptions(codec=Codec.FLAC, mode=ConversionMode.REPLACE, bit_depth=16)

    report = await run(harness, replace(options, conversion=conversion))

    assert report.downloaded == 2
    assert (
        (tmp_path / ALBUM_DIR / "01. Artist - Song 1.flac").read_bytes().startswith(b"converted:")
    )


@pytest.mark.parametrize("result", ["fail", "empty"])
async def test_failed_conversion_keeps_original(
    harness: Harness, options: DownloadOptions, tmp_path: Path, result: str
) -> None:
    harness.transcoder.result = result

    report = await run(harness, replace(options, conversion=MP3_REPLACE))

    outcome = report.outcomes[0]
    assert outcome.status is OutcomeStatus.FAILED
    assert outcome.reason is not None
    assert outcome.reason.startswith("Conversion failed")
    assert outcome.path == tmp_path / ALBUM_DIR / "01. Artist - Song 1.flac"
    assert files(tmp_path) == [
        f"{ALBUM_DIR}/01. Artist - Song 1.flac",
        f"{ALBUM_DIR}/02. Artist - Song 2.flac",
        f"{ALBUM_DIR}/cover.jpg",
    ]
    assert harness.ledger.downloads == {}
    assert ItemRef(ItemKind.TRACK, "1") in harness.ledger.failures


async def test_missing_transcoder_aborts_before_downloads(
    harness: Harness, options: DownloadOptions
) -> None:
    harness.transcoder.present = False

    with pytest.raises(ToolMissingError, match="ffmpeg"):
        await run(harness, replace(options, conversion=MP3_COPY))

    assert harness.catalog.calls == {}
    assert harness.fetcher.fetched == []


async def test_transcoder_lost_mid_run_aborts(
    harness: Harness, options: DownloadOptions, tmp_path: Path
) -> None:
    harness.transcoder.result = ToolMissingError("ffmpeg vanished")

    with pytest.raises(ToolMissingError, match="vanished"):
        await run(harness, replace(options, conversion=MP3_COPY))

    assert not parts(tmp_path)


async def test_auth_error_mid_run_aborts_and_cleans_parts(
    harness: Harness, options: DownloadOptions, tmp_path: Path
) -> None:
    harness.fetcher.gate = asyncio.Event()
    harness.streams.hold = harness.fetcher.started
    harness.streams.errors["2"] = AuthRequiredError("log in")

    with pytest.raises(AuthRequiredError, match="log in"):
        await run(harness, options)

    assert harness.fetcher.started.is_set()
    assert parts(tmp_path) == []
    assert harness.sink.of(RunFinished) == []


async def test_auth_error_while_resolving_propagates(
    harness: Harness, options: DownloadOptions
) -> None:
    harness.catalog.errors["get_album:10"] = AuthRequiredError("expired")

    with pytest.raises(AuthRequiredError, match="expired"):
        await run(harness, options)


async def test_cancel_stops_run_and_cleans_parts(
    harness: Harness, options: DownloadOptions, tmp_path: Path
) -> None:
    harness.fetcher.gate = asyncio.Event()

    async def cancel_when_fetching() -> None:
        await harness.fetcher.started.wait()
        harness.cancel.cancel()

    canceller = asyncio.create_task(cancel_when_fetching())
    report = await run(harness, options)
    await canceller

    assert report.cancelled
    assert report.outcomes == ()
    assert not parts(tmp_path)
    assert harness.sink.of(RunFinished) == [RunFinished(report)]
    with pytest.raises(RunCancelledError) as caught:
        require_complete(report)
    assert caught.value.exit_code == 130


async def test_cancelled_before_start(harness: Harness, options: DownloadOptions) -> None:
    harness.cancel.cancel()

    report = await run(harness, options)

    assert report.cancelled
    assert harness.catalog.calls == {}


async def test_task_cancellation_propagates_and_cleans_parts(
    harness: Harness, options: DownloadOptions, tmp_path: Path
) -> None:
    harness.fetcher.gate = asyncio.Event()

    task = asyncio.create_task(run(harness, options))
    await harness.fetcher.started.wait()
    task.cancel()

    with pytest.raises(asyncio.CancelledError):
        await task
    assert not parts(tmp_path)


async def test_concurrency_limit(harness: Harness, options: DownloadOptions) -> None:
    album = replace(make_album("50", "Big"), tracktotal=6)
    harness.catalog.add_album(album, [make_track(str(n), album, n - 50) for n in range(51, 57)])
    harness.fetcher.delay = 0.01

    report = await run(harness, replace(options, max_concurrent=2), ItemRef(ItemKind.ALBUM, "50"))

    assert report.downloaded == 6
    assert harness.fetcher.max_in_flight == 2


async def test_progress_is_throttled(harness: Harness, options: DownloadOptions) -> None:
    harness.fetcher.chunks = 8

    await run(harness, options, ItemRef(ItemKind.TRACK, "1"))

    received = [event.received for event in harness.sink.of(TrackProgress)]
    step = 256 * 1024
    assert 2 * step == PROGRESS_STEP_BYTES
    assert received == [step, 3 * step, 5 * step, 7 * step, 8 * step]


async def test_failed_ref_does_not_stop_the_next(
    harness: Harness, options: DownloadOptions
) -> None:
    missing = ItemRef(ItemKind.ALBUM, "99")

    report = await run(harness, options, missing, ALBUM_REF)

    assert by_ref(report) == {
        "album:99": OutcomeStatus.FAILED,
        "track:1": OutcomeStatus.DOWNLOADED,
        "track:2": OutcomeStatus.DOWNLOADED,
    }
    assert report.outcomes[0].source == missing
    assert harness.ledger.failures[missing].reason == "Album 99 not found"


async def test_ledger_failure_while_recording_failure_is_ignored(
    harness: Harness, options: DownloadOptions
) -> None:
    harness.streams.errors["1"] = NotFoundError("gone")
    harness.ledger.failure_error = StorageError("locked")

    report = await run(harness, options)

    assert report.failed == 1


def _playlist_setup(harness: Harness) -> None:
    other = make_album("60", "Other")
    harness.catalog.add_album(other, [make_track("61", other, 1)])
    album_tracks = harness.catalog.album_tracks["10"]
    playlist = Playlist(PLAYLIST_ID, "Mix Tape", owner="me", tracks_count=99)
    tracks = [harness.catalog.tracks["61"], album_tracks[1], album_tracks[0]]
    harness.catalog.playlists[PLAYLIST_ID] = (playlist, tracks)


async def test_playlist_folder_layout_and_m3u8(
    harness: Harness, options: DownloadOptions, tmp_path: Path
) -> None:
    _playlist_setup(harness)
    harness.streams.allowed["1"] = set()

    report = await run(harness, options, PLAYLIST_REF)

    assert report.failed == 1
    assert files(tmp_path) == [
        "Mix Tape/01. Artist - Song 61.flac",
        "Mix Tape/02. Artist - Song 2.flac",
        "Mix Tape/Mix Tape.m3u8",
    ]
    assert (tmp_path / "Mix Tape" / "Mix Tape.m3u8").read_text(encoding="utf-8") == (
        "#EXTM3U\n"
        "#EXTINF:180,Artist - Song 61\n01. Artist - Song 61.flac\n"
        "#EXTINF:180,Artist - Song 2\n02. Artist - Song 2.flac\n"
    )
    tags = harness.tagger.written["02. Artist - Song 2.part.flac"].job
    assert (tags.tag_album, tags.tag_tracknumber, tags.tag_tracktotal) == ("Mix Tape", 2, 3)


async def test_playlist_library_layout_and_m3u8(
    harness: Harness, options: DownloadOptions, tmp_path: Path
) -> None:
    _playlist_setup(harness)
    options = replace(options, playlist_layout=PlaylistLayout.LIBRARY)

    report = await run(harness, options, ALBUM_REF, PLAYLIST_REF)

    assert report.downloaded == 3
    assert files(tmp_path) == [
        f"{ALBUM_DIR}/01. Artist - Song 1.flac",
        f"{ALBUM_DIR}/02. Artist - Song 2.flac",
        f"{ALBUM_DIR}/cover.jpg",
        "Artist - 2020 - Other/01. Artist - Song 61.flac",
        "Artist - 2020 - Other/cover.jpg",
        "Mix Tape.m3u8",
    ]
    lines = (tmp_path / "Mix Tape.m3u8").read_text(encoding="utf-8").splitlines()
    assert lines[2::2] == [
        "Artist - 2020 - Other/01. Artist - Song 61.flac",
        f"{ALBUM_DIR}/02. Artist - Song 2.flac",
        f"{ALBUM_DIR}/01. Artist - Song 1.flac",
    ]
    assert harness.catalog.calls["get_album:10"] == 1
    assert sorted(harness.fetcher.fetched) == ["1", "2", "61"]


async def test_m3u8_skipped_in_dry_run_and_failure_is_reported(
    harness: Harness, options: DownloadOptions, tmp_path: Path
) -> None:
    _playlist_setup(harness)
    await run(harness, replace(options, dry_run=True), PLAYLIST_REF)
    assert files(tmp_path) == []
    (tmp_path / "Mix Tape" / "Mix Tape.m3u8").mkdir(parents=True)

    report = await run(harness, options, PLAYLIST_REF)

    assert by_ref(report)[str(PLAYLIST_REF)] is OutcomeStatus.FAILED
    assert not parts(tmp_path)


async def test_m3u8_leaves_out_missing_files(
    harness: Harness, options: DownloadOptions, tmp_path: Path
) -> None:
    _playlist_setup(harness)
    harness.ledger.check_files = False
    gone = tmp_path / "gone.flac"
    harness.ledger.downloads["1"] = DownloadRecord("1", gone, Quality.LOSSLESS, NOW)

    report = await run(harness, options, PLAYLIST_REF)

    assert by_ref(report)["track:1"] is OutcomeStatus.SKIPPED
    text = (tmp_path / "Mix Tape" / "Mix Tape.m3u8").read_text(encoding="utf-8")
    assert "gone" not in text
    assert text.count("#EXTINF") == 2


async def test_playlist_track_failure_is_recorded_under_the_playlist(
    harness: Harness, options: DownloadOptions
) -> None:
    _playlist_setup(harness)
    harness.streams.errors["61"] = TidalApiError("server error")

    await run(harness, options, PLAYLIST_REF)

    assert PLAYLIST_REF in harness.ledger.failures
    assert ItemRef(ItemKind.TRACK, "61") not in harness.ledger.failures


async def test_album_track_failure_is_recorded_under_the_track(
    harness: Harness, options: DownloadOptions
) -> None:
    harness.streams.errors["2"] = TidalApiError("server error")

    await run(harness, options, ALBUM_REF)

    assert list(harness.ledger.failures) == [ItemRef(ItemKind.TRACK, "2")]


async def test_dry_run_uses_the_planned_quality(
    harness: Harness, options: DownloadOptions, tmp_path: Path
) -> None:
    harness.catalog.tracks["1"] = replace(harness.catalog.tracks["1"], quality=Quality.HIGH)
    harness.catalog.album_tracks["10"][0] = harness.catalog.tracks["1"]

    report = await run(harness, replace(options, dry_run=True))

    first = report.outcomes[0]
    assert (first.quality, first.path) == (
        Quality.HIGH,
        tmp_path / ALBUM_DIR / "01. Artist - Song 1.m4a",
    )


async def test_dry_run_plans_flac_and_mp3_when_flac_is_required(
    harness: Harness, options: DownloadOptions
) -> None:
    harness.catalog.tracks["1"] = replace(harness.catalog.tracks["1"], quality=Quality.HIGH)
    harness.catalog.album_tracks["10"][0] = harness.catalog.tracks["1"]

    report = await run(
        harness, replace(options, dry_run=True, require_flac=True, conversion=MP3_COPY)
    )

    assert harness.streams.calls == []
    outcome = report.outcomes[0]
    assert outcome.quality is Quality.LOSSLESS
    assert outcome.path is not None
    assert outcome.path.suffix == ".flac"
    assert outcome.extra_paths == (outcome.path.with_suffix(".mp3"),)


async def test_item_resolved_counts_failed_tracks(
    harness: Harness, options: DownloadOptions
) -> None:
    _playlist_setup(harness)
    harness.catalog.errors["get_album:60"] = NotFoundError("gone")

    await run(harness, options, PLAYLIST_REF)

    [resolved] = [e for e in harness.sink.events if isinstance(e, ItemResolved)]
    assert resolved.track_count == 3


async def test_m3u8_failure_emits_no_track_event(
    harness: Harness, options: DownloadOptions, tmp_path: Path
) -> None:
    _playlist_setup(harness)
    (tmp_path / "Mix Tape" / "Mix Tape.m3u8").mkdir(parents=True)

    await run(harness, options, PLAYLIST_REF)

    finished = [e for e in harness.sink.events if isinstance(e, TrackFinished)]
    assert len(finished) == 3
