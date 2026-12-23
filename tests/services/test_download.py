import asyncio
import json
from dataclasses import replace
from datetime import date
from pathlib import Path

import pytest

from tests.services.fakes import (
    NOW,
    PLAYLIST_ID,
    CountingLibraryStore,
    Harness,
    ListSink,
    make_album,
    make_track,
)
from uyerip.adapters import library_store
from uyerip.services import download as download_module
from uyerip.services.download import (
    PROGRESS_STEP_BYTES,
    conversion_target,
    download,
    require_complete,
)
from uyerip.services.errors import (
    AssetNotReadyError,
    AuthRequiredError,
    DownloadIncompleteError,
    JournalError,
    MediaError,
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
    ProgressEvent,
    RunFinished,
    TrackFinished,
    TrackProgress,
    TrackStarted,
)
from uyerip.services.local import LocalLibrary
from uyerip.services.models import (
    Album,
    AlbumType,
    Credits,
    ItemKind,
    ItemRef,
    Lyrics,
    OutcomeStatus,
    Playlist,
    PlaylistLayout,
    Quality,
    RunReport,
    StreamInfo,
)
from uyerip.services.naming import LayoutOptions, LayoutRule, NamingOptions, SinglesNumbering
from uyerip.services.numbering import FileIdentity
from uyerip.utils import log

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
    return sorted(
        str(path.relative_to(root))
        for path in root.rglob("*")
        if path.is_file() and not path.name.startswith(".")
    )


def parts(root: Path) -> list[Path]:
    return list(root.rglob(".uyerip-part-*"))


def by_ref(report: RunReport) -> dict[str, OutcomeStatus]:
    return {str(outcome.ref): outcome.status for outcome in report.outcomes}


async def test_album_happy_path(harness: Harness, options: DownloadOptions, tmp_path: Path) -> None:
    harness.catalog.lyrics["1"] = LYRICS

    report = await run(harness, options)

    album_dir = tmp_path / ALBUM_DIR
    assert files(tmp_path) == [
        f"{ALBUM_DIR}/01. Artist - Song 1.flac",
        f"{ALBUM_DIR}/02. Artist - Song 2.flac",
        f"{ALBUM_DIR}/cover.jpg",
    ]
    assert require_complete(report) is report
    assert (report.downloaded, report.started_at, report.finished_at) == (2, NOW, NOW)
    first = report.outcomes[0]
    assert first.path == album_dir / "01. Artist - Song 1.flac"
    assert (first.quality, first.source, first.warnings) == (Quality.LOSSLESS, ALBUM_REF, ())
    tags = harness.tagger.written["1", ".flac"]
    assert (tags.cover, tags.lyrics, tags.replaygain) == (b"jpeg:cover-10:1280", LYRICS, True)
    assert harness.tagger.written["2", ".flac"].lyrics is None
    assert len(harness.covers_saved) == 1
    assert (album_dir / "cover.jpg").read_bytes() == b"jpeg:cover-10:1280"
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


def _deny(harness: Harness, *track_ids: str) -> None:
    for track_id in track_ids:
        harness.streams.errors[track_id] = AssetNotReadyError("Asset is not ready for playback")


def _many_tracks(harness: Harness, count: int) -> None:
    album = make_album()
    tracks = [make_track(str(number), album, number) for number in range(1, count + 1)]
    harness.catalog.add_album(album, tracks)


async def test_one_denied_track_does_not_stop_the_run(
    harness: Harness, options: DownloadOptions
) -> None:
    _many_tracks(harness, 4)
    _deny(harness, "3")

    report = await run(harness, options)

    assert by_ref(report) == {
        "track:1": OutcomeStatus.DOWNLOADED,
        "track:2": OutcomeStatus.DOWNLOADED,
        "track:3": OutcomeStatus.FAILED,
        "track:4": OutcomeStatus.DOWNLOADED,
    }
    assert report.outcomes[2].error_kind == "AssetNotReadyError"
    assert "401 subStatus 4005" in (report.outcomes[2].reason or "")


async def test_denied_first_track_with_the_rest_on_disk_returns_a_report(
    harness: Harness, options: DownloadOptions
) -> None:
    harness.streams.allowed["1"] = set()
    await run(harness, options)
    del harness.streams.allowed["1"]
    _deny(harness, "1")

    report = await run(harness, replace(options, max_concurrent=1))

    assert by_ref(report) == {"track:1": OutcomeStatus.FAILED, "track:2": OutcomeStatus.SKIPPED}


async def test_local_conversion_proves_playback(harness: Harness, options: DownloadOptions) -> None:
    harness.streams.allowed["1"] = set()
    await run(harness, options)
    del harness.streams.allowed["1"]
    _deny(harness, "1")

    report = await run(harness, replace(options, conversion=MP3_COPY))

    assert by_ref(report) == {"track:1": OutcomeStatus.FAILED, "track:2": OutcomeStatus.DOWNLOADED}


async def test_unproven_playback_stops_after_ten_denied_tracks(
    harness: Harness, options: DownloadOptions
) -> None:
    _many_tracks(harness, 15)
    _deny(harness, *(str(number) for number in range(1, 16)))

    with pytest.raises(PlaybackDeniedError, match="import-desktop"):
        await run(harness, replace(options, max_concurrent=1))

    assert {track_id for track_id, _ in harness.streams.calls} == {
        str(number) for number in range(1, 11)
    }


async def test_proven_playback_never_stops_the_run_for_denials(
    harness: Harness, options: DownloadOptions
) -> None:
    _many_tracks(harness, 12)
    _deny(harness, *(str(number) for number in range(2, 13)))

    report = await run(harness, replace(options, max_concurrent=1))

    assert (report.downloaded, report.failed) == (1, 11)


async def test_cancelled_run_with_a_denied_track_returns_a_report(
    harness: Harness, options: DownloadOptions
) -> None:
    _deny(harness, "1")
    harness.fetcher.gate = asyncio.Event()

    async def cancel_when_fetching() -> None:
        await harness.fetcher.started.wait()
        harness.cancel.cancel()

    canceller = asyncio.create_task(cancel_when_fetching())
    report = await run(harness, replace(options, max_concurrent=1))
    await canceller

    assert report.cancelled
    assert by_ref(report) == {"track:1": OutcomeStatus.FAILED}


async def test_unexpected_track_error_is_logged_to_the_file_only(
    harness: Harness, options: DownloadOptions, caplog: pytest.LogCaptureFixture
) -> None:
    harness.tagger.errors["1"] = KeyError("oops")

    await run(harness, options)

    [record] = [item for item in caplog.records if item.name == "uyerip.services.download"]
    assert record.exc_info
    assert record.exc_info[0] is KeyError
    assert getattr(record, "console", True) is False


async def test_expected_track_error_is_not_logged(
    harness: Harness, options: DownloadOptions, caplog: pytest.LogCaptureFixture
) -> None:
    harness.tagger.errors["1"] = NotFoundError("gone")

    report = await run(harness, options)

    assert by_ref(report)["track:1"] is OutcomeStatus.FAILED
    assert not [item for item in caplog.records if item.name == "uyerip.services.download"]


def test_file_only_marker_matches_the_logging_setup() -> None:
    assert download_module.FILE_ONLY == log.FILE_ONLY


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


async def test_skips_verified_tracks_unless_forced(
    harness: Harness, options: DownloadOptions
) -> None:
    await run(harness, options)
    harness.fetcher.fetched.clear()

    skipped = await run(harness, options)
    forced = await run(harness, replace(options, force=True))

    assert skipped.skipped == 2
    assert skipped.outcomes[0].path == forced.outcomes[0].path
    assert forced.downloaded == 2
    assert sorted(harness.fetcher.fetched) == ["1", "2"]


@pytest.mark.parametrize("verify_existing", [True, False])
async def test_repeat_album_verification(
    harness: Harness,
    options: DownloadOptions,
    monkeypatch: pytest.MonkeyPatch,
    verify_existing: bool,
) -> None:
    verified: list[Path] = []
    verify = harness.transcoder.verify

    async def count(path: Path, expected_duration: float | None = None) -> None:
        verified.append(path)
        await verify(path, expected_duration)

    monkeypatch.setattr(harness.transcoder, "verify", count)
    if not verify_existing:
        options = replace(options, verify_existing=False)

    assert (await run(harness, options)).downloaded == 2
    assert len(verified) >= 2
    verified.clear()

    assert (await run(harness, options)).skipped == 2
    assert len(verified) == (2 if verify_existing else 0)


def test_request_preserves_verify_existing() -> None:
    defaults = DownloadOptions(verify_existing=False)
    request = DownloadRequest("req-1", (ALBUM_REF,), defaults)
    data = request.to_dict()

    assert DownloadRequest.from_dict(data) == request
    del data["options"]["verify_existing"]
    assert DownloadRequest.from_dict(data).options.verify_existing is True
    assert DownloadRequest.from_dict(data, defaults) == request


async def test_unmanaged_file_is_preserved(
    harness: Harness, options: DownloadOptions, tmp_path: Path
) -> None:
    options = replace(options, conversion=MP3_REPLACE)
    existing = tmp_path / ALBUM_DIR / "01. Artist - Song 1.mp3"
    existing.parent.mkdir()
    existing.write_bytes(b"x")

    report = await run(harness, options)

    assert by_ref(report) == {
        "track:1": OutcomeStatus.DOWNLOADED,
        "track:2": OutcomeStatus.DOWNLOADED,
    }
    assert report.outcomes[0].path != existing
    assert existing.read_bytes() == b"x"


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


async def test_dry_run_reports_resolution_failures(
    harness: Harness, options: DownloadOptions
) -> None:
    harness.catalog.errors["get_album:10"] = NotFoundError("missing")

    report = await run(harness, replace(options, dry_run=True))

    assert report.failed == 1


async def test_lyrics_absent_or_failing(harness: Harness, options: DownloadOptions) -> None:
    harness.catalog.errors["get_lyrics:2"] = TidalApiError("lyrics service")

    report = await run(harness, options)

    assert report.downloaded == 2
    assert all(tags.lyrics is None for tags in harness.tagger.written.values())


async def test_lyrics_and_credits_turned_off(harness: Harness, options: DownloadOptions) -> None:
    metadata = MetadataOptions(embed_lyrics=False, credits=False)

    await run(harness, replace(options, metadata=metadata))

    assert not any(
        key.startswith(("get_lyrics", "get_album_credits")) for key in harness.catalog.calls
    )


def credits_calls(harness: Harness) -> int:
    return harness.catalog.calls["get_album_credits:10"]


async def test_credits_are_embedded_with_one_request_per_album(
    harness: Harness, options: DownloadOptions
) -> None:
    by_track = {"1": Credits(composers=("Bach",)), "2": Credits(composers=("Anon",))}
    harness.catalog.credits["10"] = by_track

    await run(harness, options)

    assert credits_calls(harness) == 1
    for track_id, expected in by_track.items():
        assert harness.tagger.written[track_id, ".flac"].credits == expected


@pytest.mark.parametrize("dry_run", [False, True])
async def test_downloaded_tracks_need_no_credits(
    harness: Harness, options: DownloadOptions, dry_run: bool
) -> None:
    await run(harness, options)
    harness.catalog.calls.clear()

    report = await run(harness, replace(options, dry_run=dry_run))

    assert report.skipped == 2
    assert not credits_calls(harness)


async def test_dry_run_needs_no_credits(harness: Harness, options: DownloadOptions) -> None:
    await run(harness, replace(options, dry_run=True))

    assert not credits_calls(harness)


@pytest.mark.parametrize("layout", [False, True], ids=["name", "layout"])
async def test_composer_paths_use_one_request(
    harness: Harness, options: DownloadOptions, tmp_path: Path, layout: bool
) -> None:
    harness.catalog.credits["10"] = {
        "1": Credits(composers=("Bach",)),
        "2": Credits(composers=("Anon",)),
    }
    template = "{composer} - {title}"
    if layout:
        options = replace(options, layout=LayoutOptions(enabled=True, track=template))
    else:
        options = replace(options, naming=NamingOptions(track_file=template))
    directory = tmp_path if layout else tmp_path / ALBUM_DIR
    expected = [directory / "Bach - Song 1.flac", directory / "Anon - Song 2.flac"]

    planned = await run(harness, replace(options, dry_run=True))

    assert [outcome.path for outcome in planned.outcomes] == expected
    assert credits_calls(harness) == 1
    harness.catalog.calls.clear()

    report = await run(harness, options)

    assert [outcome.path for outcome in report.outcomes] == expected
    assert credits_calls(harness) == 1
    assert harness.tagger.written["1", ".flac"].credits == Credits(composers=("Bach",))


@pytest.mark.parametrize("track_file", ["{title}", "{composer} {title}"], ids=["lazy", "eager"])
@pytest.mark.parametrize(
    ("error", "warnings"),
    [
        (TidalApiError("credits service"), ("Credits not embedded: credits service",)),
        (NotFoundError("no credits"), ()),
    ],
    ids=["api", "not-found"],
)
async def test_credits_failure_does_not_fail_the_track(
    harness: Harness,
    options: DownloadOptions,
    track_file: str,
    error: Exception,
    warnings: tuple[str, ...],
) -> None:
    harness.catalog.errors["get_album_credits:10"] = error

    report = await run(harness, replace(options, naming=NamingOptions(track_file=track_file)))

    assert report.downloaded == 2
    assert [outcome.warnings for outcome in report.outcomes] == [warnings, warnings]
    assert credits_calls(harness) == 1


async def test_credits_auth_error_aborts_the_run(
    harness: Harness, options: DownloadOptions
) -> None:
    harness.catalog.errors["get_album_credits:10"] = AuthRequiredError("log in")

    with pytest.raises(AuthRequiredError):
        await run(harness, options)


async def test_cover_failure_is_not_fatal(harness: Harness, options: DownloadOptions) -> None:
    harness.artwork.error = TidalApiError("cdn down")

    report = await run(harness, options)

    assert report.downloaded == 2
    warnings = {warning for outcome in report.outcomes for warning in outcome.warnings}
    assert warnings == {"Cover not embedded: cdn down", "Cover not saved: cdn down"}
    assert harness.tagger.written["1", ".flac"].cover is None


async def test_cover_save_failure_and_existing_cover(
    harness: Harness, options: DownloadOptions, tmp_path: Path
) -> None:
    harness.cover_save_error = OSError("read-only")

    failed = await run(harness, options)
    harness.cover_save_error = None
    cover = tmp_path / ALBUM_DIR / "cover.jpg"
    cover.write_bytes(b"old")
    with_existing_cover = await run(harness, replace(options, quality=Quality.HIGH))

    assert with_existing_cover.downloaded == 2
    assert cover.read_bytes() == b"old"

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
    assert ("1", ".mp3") in harness.tagger.written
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


@pytest.mark.parametrize("result", ["fail", "empty"])
async def test_failed_mp3_only_conversion_leaves_no_audio(
    harness: Harness, options: DownloadOptions, tmp_path: Path, result: str
) -> None:
    harness.transcoder.result = result

    report = await run(harness, replace(options, conversion=MP3_REPLACE))

    outcome = report.outcomes[0]
    assert outcome.status is OutcomeStatus.FAILED
    assert outcome.reason is not None
    assert outcome.path is None
    assert files(tmp_path) == []
    assert not parts(tmp_path)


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
    refs = []
    for number in range(50, 56):
        album_id = str(number)
        album = make_album(album_id, album_id)
        harness.catalog.add_album(album, [make_track(album_id, album)])
        refs.append(ItemRef(ItemKind.ALBUM, album_id))
    harness.fetcher.delay = 0.01

    report = await run(harness, replace(options, max_concurrent=2), *refs)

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


def _add_other_album(harness: Harness) -> None:
    other = replace(make_album("20", "Other"), albumartist="Other")
    harness.catalog.add_album(other, [make_track("3", other)])


@pytest.mark.parametrize("kind", ["album", "track", "playlist"])
async def test_unrenderable_track_fails_only_itself(
    harness: Harness, options: DownloadOptions, tmp_path: Path, kind: str
) -> None:
    lossy = replace(harness.catalog.tracks["2"], quality=Quality.HIGH)
    harness.catalog.add_album(harness.catalog.albums["10"], [harness.catalog.tracks["1"], lossy])
    _add_other_album(harness)
    harness.catalog.playlists[PLAYLIST_ID] = (
        Playlist(PLAYLIST_ID, "Mix"),
        [harness.catalog.tracks["1"], lossy],
    )
    refs = {
        "album": (ALBUM_REF,),
        "track": (ItemRef(ItemKind.TRACK, "2"), ItemRef(ItemKind.TRACK, "1")),
        "playlist": (PLAYLIST_REF,),
    }[kind]
    layout = LayoutOptions(enabled=True, track="{albumartist}/{bit_depth:02d} {title}")

    report = await run(
        harness, replace(options, layout=layout), *refs, ItemRef(ItemKind.ALBUM, "20")
    )

    assert by_ref(report) == {
        "track:1": OutcomeStatus.DOWNLOADED,
        "track:2": OutcomeStatus.FAILED,
        "track:3": OutcomeStatus.DOWNLOADED,
    }
    [failed] = [outcome for outcome in report.outcomes if outcome.status is OutcomeStatus.FAILED]
    assert failed.error_kind == "InvalidInputError"
    assert "Cannot render" in (failed.reason or "")
    assert files(tmp_path / "Other") == ["16 Song 3.flac"]


@pytest.mark.parametrize("dry_run", [False, True])
@pytest.mark.parametrize("album_type", [AlbumType.ALBUM, AlbumType.SINGLE])
async def test_symlinked_artist_folder_fails_only_its_tracks(
    harness: Harness, tmp_path: Path, dry_run: bool, album_type: AlbumType
) -> None:
    root, outside = tmp_path / "library", tmp_path / "outside"
    root.mkdir()
    outside.mkdir()
    (root / "Artist").symlink_to(outside, target_is_directory=True)
    album = replace(harness.catalog.albums["10"], type=album_type)
    harness.catalog.add_album(album, harness.catalog.album_tracks["10"])
    _add_other_album(harness)
    options = DownloadOptions(output_dir=root, layout=LayoutOptions(enabled=True), dry_run=dry_run)

    report = await run(harness, options, ALBUM_REF, ItemRef(ItemKind.ALBUM, "20"))

    completed = OutcomeStatus.PLANNED if dry_run else OutcomeStatus.DOWNLOADED
    assert by_ref(report) == {
        "track:1": OutcomeStatus.FAILED,
        "track:2": OutcomeStatus.FAILED,
        "track:3": completed,
    }
    for outcome in report.outcomes[:2]:
        assert outcome.error_kind == "InvalidInputError"
        assert (outcome.reason or "").startswith("Output directory escapes download root: ")
    assert list(outside.iterdir()) == []


def _playlist_setup(harness: Harness) -> None:
    other = make_album("60", "Other")
    harness.catalog.add_album(other, [make_track("61", other, 1)])
    album_tracks = harness.catalog.album_tracks["10"]
    playlist = Playlist(PLAYLIST_ID, "Mix Tape", owner="me", tracks_count=99)
    tracks = [harness.catalog.tracks["61"], album_tracks[1], album_tracks[0]]
    harness.catalog.playlists[PLAYLIST_ID] = (playlist, tracks)


def _large_playlist(harness: Harness) -> None:
    first = harness.catalog.albums["10"]
    second = make_album("60", "Other")
    tracks = [make_track(str(i), second if 51 <= i <= 100 else first, i) for i in range(1, 121)]
    harness.catalog.add_album(first, tracks[:50] + tracks[100:])
    harness.catalog.add_album(second, tracks[50:100])
    harness.catalog.playlists[PLAYLIST_ID] = (Playlist(PLAYLIST_ID, "Large"), tracks)


async def test_large_playlist_starts_before_next_chunk(
    harness: Harness, options: DownloadOptions, monkeypatch: pytest.MonkeyPatch
) -> None:
    _large_playlist(harness)
    entered, release, started = asyncio.Event(), asyncio.Event(), asyncio.Event()
    get_album = harness.catalog.get_album
    emit = harness.sink.emit

    async def gated_album(album_id: str) -> Album:
        if album_id == "60":
            entered.set()
            await release.wait()
        return await get_album(album_id)

    def signal_start(event: ProgressEvent) -> None:
        emit(event)
        if isinstance(event, TrackStarted):
            started.set()

    monkeypatch.setattr(harness.catalog, "get_album", gated_album)
    monkeypatch.setattr(harness.sink, "emit", signal_start)
    task = asyncio.create_task(run(harness, options, PLAYLIST_REF, PLAYLIST_REF))
    try:
        await asyncio.wait_for(entered.wait(), 5)
        await asyncio.wait_for(started.wait(), 5)
    finally:
        release.set()
        report = await task

    assert report.downloaded == 120
    assert [event.track_count for event in harness.sink.of(ItemResolved)] == [50, 50, 20, 0, 0, 0]
    assert harness.catalog.calls["get_album:10"] == 1
    assert harness.catalog.calls["get_album_credits:10"] == 1


@pytest.mark.parametrize("renumber", [False, True])
async def test_large_playlist_paths_and_positions(
    harness: Harness, options: DownloadOptions, tmp_path: Path, renumber: bool
) -> None:
    _large_playlist(harness)
    harness.streams.allowed["50"] = set()

    report = await run(harness, replace(options, renumber=renumber), PLAYLIST_REF)

    assert report.failed == 1
    for i in range(1, 121):
        if i == 50:
            continue
        assert report.outcomes[i - 1].path == tmp_path / "Large" / f"{i:02}. Artist - Song {i}.flac"
        job = harness.tagger.written[str(i), ".flac"].job
        assert (job.tag_tracknumber, job.tag_tracktotal) == (i, 120 if renumber else 2)
        assert job.playlist is not None
        assert (job.playlist.position, job.playlist.playlist.tracks_count) == (i, 120)


async def test_large_playlist_album_failure_is_local(
    harness: Harness, options: DownloadOptions
) -> None:
    _large_playlist(harness)
    harness.catalog.errors["get_album:60"] = NotFoundError("gone")

    report = await run(harness, replace(options, dry_run=True), PLAYLIST_REF)

    assert {
        outcome.ref.id for outcome in report.outcomes if outcome.status is OutcomeStatus.FAILED
    } == {str(i) for i in range(51, 101)}
    assert [event.track_count for event in harness.sink.of(ItemResolved)] == [50, 50, 20]


async def test_playlist_folder_layout(
    harness: Harness, options: DownloadOptions, tmp_path: Path
) -> None:
    _playlist_setup(harness)
    harness.streams.allowed["1"] = set()

    report = await run(harness, options, PLAYLIST_REF)

    assert report.failed == 1
    assert files(tmp_path) == [
        "Mix Tape/01. Artist - Song 61.flac",
        "Mix Tape/02. Artist - Song 2.flac",
    ]
    tags = harness.tagger.written["2", ".flac"].job
    assert (tags.tag_album, tags.tag_tracknumber, tags.tag_tracktotal) == ("Mix Tape", 2, 3)


async def test_playlist_library_layout(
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
    ]
    assert harness.catalog.calls["get_album:10"] == 1
    assert sorted(harness.fetcher.fetched) == ["1", "2", "61"]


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


@pytest.mark.parametrize("dry_run", [False, True])
async def test_skipped_track_reports_the_quality_on_disk(
    harness: Harness, options: DownloadOptions, dry_run: bool
) -> None:
    track = ItemRef(ItemKind.TRACK, "1")
    await run(harness, replace(options, quality=Quality.LOW), track)

    report = await run(harness, replace(options, quality=Quality.HIGH, dry_run=dry_run), track)

    [result] = report.outcomes
    assert (result.status, result.quality) == (OutcomeStatus.SKIPPED, Quality.LOW)


async def test_locally_matched_track_reports_the_quality_on_disk(
    harness: Harness, options: DownloadOptions
) -> None:
    options = replace(options, layout=LayoutOptions(enabled=True))
    track = ItemRef(ItemKind.TRACK, "1")
    await run(harness, replace(options, quality=Quality.LOW), track)
    harness.catalog.errors["get_track:1"] = NotFoundError("gone")

    report = await run(harness, replace(options, quality=Quality.HIGH), track)

    [result] = report.outcomes
    assert (result.status, result.quality) == (OutcomeStatus.SKIPPED, Quality.LOW)


async def test_file_appearing_before_the_write_reports_its_quality(
    harness: Harness, options: DownloadOptions, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    track = ItemRef(ItemKind.TRACK, "1")
    first = await run(harness, replace(options, quality=Quality.LOW), track)
    path = first.outcomes[0].path
    assert path is not None
    aside = path.rename(tmp_path / "aside")

    async def restore(_track_id: str) -> None:
        aside.rename(path)

    monkeypatch.setattr(harness.catalog, "get_lyrics", restore)

    report = await run(harness, replace(options, quality=Quality.HIGH), track)

    [result] = report.outcomes
    assert (result.status, result.quality) == (OutcomeStatus.SKIPPED, Quality.LOW)


async def test_item_resolved_counts_failed_tracks(
    harness: Harness, options: DownloadOptions
) -> None:
    _playlist_setup(harness)
    harness.catalog.errors["get_album:60"] = NotFoundError("gone")

    await run(harness, options, PLAYLIST_REF)

    [resolved] = [e for e in harness.sink.events if isinstance(e, ItemResolved)]
    assert resolved.track_count == 3


async def test_strict_quality_does_not_fall_back(
    harness: Harness, options: DownloadOptions
) -> None:
    harness.streams.allowed["1"] = {Quality.HIGH}

    report = await run(harness, replace(options, strict_quality=True))

    assert report.outcomes[0].status is OutcomeStatus.FAILED
    assert [quality for track_id, quality in harness.streams.calls if track_id == "1"] == [
        Quality.LOSSLESS
    ]


async def test_verification_failure_retries_with_a_fresh_stream(
    harness: Harness, options: DownloadOptions, tmp_path: Path
) -> None:
    harness.transcoder.verify_failures = 1
    track = ItemRef(ItemKind.TRACK, "1")

    report = await run(harness, options, track)

    assert report.downloaded == 1
    assert harness.fetcher.fetched == ["1", "1"]
    assert harness.streams.calls == [("1", Quality.LOSSLESS), ("1", Quality.LOSSLESS)]
    assert not parts(tmp_path)


async def test_failed_forced_replacement_preserves_verified_original(
    harness: Harness, options: DownloadOptions, tmp_path: Path
) -> None:
    track = ItemRef(ItemKind.TRACK, "1")
    original = await run(harness, options, track)
    path = original.outcomes[0].path
    assert path is not None
    inode = path.stat().st_ino
    harness.transcoder.verify_failures = 1

    report = await run(harness, replace(options, force=True, verification_retries=0), track)

    assert report.failed == 1
    assert path.stat().st_ino == inode
    assert not parts(tmp_path)


async def test_both_formats_keep_verified_flac_on_conversion_failure(
    harness: Harness, options: DownloadOptions, tmp_path: Path
) -> None:
    track = ItemRef(ItemKind.TRACK, "1")
    harness.transcoder.result = "fail"

    report = await run(harness, replace(options, conversion=MP3_COPY), track)

    assert report.failed == 1
    path = report.outcomes[0].path
    assert path is not None
    assert path.suffix == ".flac"
    assert path.is_file()
    assert all(not name.endswith(".mp3") for name in files(tmp_path))
    assert not parts(tmp_path)

    harness.transcoder.result = "ok"
    retried = await run(harness, replace(options, conversion=MP3_COPY), track)

    assert retried.downloaded == 1
    assert retried.outcomes[0].path == path
    assert len(retried.outcomes[0].extra_paths) == 1
    assert harness.fetcher.fetched == ["1"]


@pytest.mark.parametrize("conversion", [None, MP3_COPY, MP3_REPLACE])
async def test_resolved_direct_track_is_reused_when_catalog_no_longer_has_it(
    harness: Harness, options: DownloadOptions, conversion: ConversionOptions | None
) -> None:
    options = replace(options, layout=LayoutOptions(enabled=True), conversion=conversion)
    track = ItemRef(ItemKind.TRACK, "1")
    original = await run(harness, options, track)
    harness.catalog.errors["get_track:1"] = NotFoundError("gone")

    reused = await run(harness, options, track)
    planned = await run(harness, replace(options, dry_run=True), track)
    forced = await run(harness, replace(options, force=True), track)

    assert reused.skipped == planned.skipped == 1
    assert reused.outcomes[0].path == original.outcomes[0].path
    assert reused.outcomes[0].extra_paths == original.outcomes[0].extra_paths
    assert forced.failed == 1


async def test_unavailable_direct_track_requires_compatible_verified_outputs(
    harness: Harness, options: DownloadOptions
) -> None:
    options = replace(options, layout=LayoutOptions(enabled=True), conversion=MP3_COPY)
    track = ItemRef(ItemKind.TRACK, "1")
    await run(harness, options, track)
    harness.catalog.errors["get_track:1"] = NotFoundError("gone")
    harness.transcoder.verify_failures = 1

    invalid = await run(harness, options, track)
    strict = await run(harness, replace(options, quality=Quality.HIGH, strict_quality=True), track)
    different_profile = await run(
        harness, replace(options, conversion=replace(MP3_COPY, mp3_vbr_quality=2)), track
    )

    assert invalid.failed == strict.failed == different_profile.failed == 1


async def test_older_single_renumbers_existing_files_and_dry_run_previews_changes(
    harness: Harness, options: DownloadOptions, tmp_path: Path
) -> None:
    later = replace(make_album("20"), type=AlbumType.SINGLE)
    earlier = replace(make_album("30"), type=AlbumType.SINGLE, release_date=date(2019, 1, 1))
    harness.catalog.add_album(later, [make_track("21", later)])
    harness.catalog.add_album(earlier, [make_track("31", earlier)])
    options = replace(
        options,
        layout=LayoutOptions(enabled=True, singles_numbering=SinglesNumbering.CHRONOLOGICAL),
        conversion=MP3_COPY,
    )
    later_ref = ItemRef(ItemKind.ALBUM, later.id)
    earlier_ref = ItemRef(ItemKind.ALBUM, earlier.id)
    await run(harness, options, later_ref)
    directory = tmp_path / "Artist" / "Singles"
    old = directory / "01. Song 21.flac"
    inode = old.stat().st_ino

    planned = await run(harness, replace(options, dry_run=True), earlier_ref)

    assert old.is_file()
    assert len(planned.renames) == 4

    actual = await run(harness, options, earlier_ref)
    again = await run(harness, options, later_ref, earlier_ref)

    assert dict(actual.renames) == dict(planned.renames)
    assert (directory / "02. Song 21.flac").stat().st_ino == inode
    assert actual.outcomes[0].path == directory / "01. Song 31.flac"
    assert actual.outcomes[0].extra_paths == (directory / "01. Song 31.mp3",)
    assert again.skipped == 2


async def test_invalid_existing_download_is_preserved_and_valid_sibling_is_reused(
    harness: Harness, options: DownloadOptions
) -> None:
    track = ItemRef(ItemKind.TRACK, "1")
    first = await run(harness, options, track)
    original = first.outcomes[0].path
    assert original is not None
    inode = original.stat().st_ino
    harness.transcoder.invalid_paths.add(original)

    refreshed = await run(harness, options, track)
    reused = await run(harness, options, track)

    assert original.stat().st_ino == inode
    good = original.with_stem(f"{original.stem} (2)")
    assert refreshed.outcomes[0].path == reused.outcomes[0].path == good
    assert reused.skipped == 1
    assert harness.fetcher.fetched == ["1", "1"]


async def test_interrupted_rename_recovers_before_existing_file_check(
    harness: Harness, options: DownloadOptions
) -> None:
    track = ItemRef(ItemKind.TRACK, "1")
    first = await run(harness, options, track)
    original = first.outcomes[0].path
    assert original is not None
    staged = original.with_name(".uyerip-move-original")
    journal = original.with_name(".uyerip-renumber.json")
    inode = original.stat().st_ino
    original.rename(staged)
    journal.write_text(
        json.dumps(
            {"phase": "publish", "moves": [[original.name, staged.name, original.name, inode]]},
        ),
    )
    harness.streams.calls.clear()

    resumed = await run(harness, options, track)

    assert resumed.skipped == 1
    assert not harness.streams.calls
    assert original.stat().st_ino == inode
    assert not staged.exists()
    assert not journal.exists()


async def test_same_codec_conversion_copy_uses_suffix(
    harness: Harness, options: DownloadOptions
) -> None:
    report = await run(
        harness,
        replace(options, conversion=ConversionOptions(codec=Codec.FLAC)),
        ItemRef(ItemKind.TRACK, "1"),
    )

    outcome = report.outcomes[0]
    assert outcome.path is not None
    assert outcome.extra_paths == (outcome.path.with_stem(f"{outcome.path.stem} (FLAC)"),)


async def test_chronological_preserves_unreadable_owned_single(
    harness: Harness, options: DownloadOptions, tmp_path: Path
) -> None:
    later = replace(make_album("20"), type=AlbumType.SINGLE)
    earlier = replace(make_album("30"), type=AlbumType.SINGLE, release_date=date(2019, 1, 1))
    harness.catalog.add_album(later, [make_track("21", later)])
    harness.catalog.add_album(earlier, [make_track("31", earlier)])
    options = replace(
        options,
        layout=LayoutOptions(enabled=True, singles_numbering=SinglesNumbering.CHRONOLOGICAL),
    )
    await run(harness, options, ItemRef(ItemKind.ALBUM, later.id))
    directory = tmp_path / "Artist" / "Singles"
    old = directory / "01. Song 21.flac"
    inode = old.stat().st_ino
    harness.transcoder.invalid_paths.add(old)

    actual = await run(harness, options, ItemRef(ItemKind.ALBUM, earlier.id))

    assert not actual.renames
    assert old.stat().st_ino == inode
    assert actual.outcomes[0].path == directory / "02. Song 31.flac"


async def test_custom_flat_multidisc_does_not_save_cover_outside_root(
    harness: Harness, options: DownloadOptions, tmp_path: Path
) -> None:
    root = tmp_path / "music"
    album = replace(make_album("40", "Double"), disctotal=2)
    harness.catalog.add_album(
        album, [make_track("41", album), replace(make_track("42", album), discnumber=2)]
    )

    report = await run(
        harness,
        replace(options, output_dir=root, layout=LayoutOptions(enabled=True, track="{title}")),
        album.ref,
    )

    assert report.downloaded == 2
    assert files(root) == ["Song 41.flac", "Song 42.flac"]
    assert not (root.parent / "cover.jpg").exists()
    assert not harness.covers_saved


async def test_forced_cover_with_audio_name_preserves_audio(
    harness: Harness, options: DownloadOptions
) -> None:
    first = await run(harness, options)
    audio = first.outcomes[0].path
    assert audio is not None
    original = audio.read_bytes()

    report = await run(
        harness, replace(options, force=True, artwork=ArtworkOptions(file_name=audio.name))
    )

    assert report.downloaded == 2
    assert audio.read_bytes() == original
    assert all(
        "Cover not saved: the cover name must have a JPEG extension" in outcome.warnings
        for outcome in report.outcomes
    )
    assert len(harness.covers_saved) == 1


async def test_force_preserves_existing_jpeg(
    harness: Harness, options: DownloadOptions, tmp_path: Path
) -> None:
    await run(harness, options)
    cover = tmp_path / ALBUM_DIR / "cover.jpg"
    cover.write_bytes(b"existing JPEG")

    report = await run(harness, replace(options, force=True))

    assert report.downloaded == 2
    assert cover.read_bytes() == b"existing JPEG"
    assert len(harness.covers_saved) == 1


async def test_force_preserves_destination_switched_during_fetch(
    harness: Harness, options: DownloadOptions, tmp_path: Path
) -> None:
    track = ItemRef(ItemKind.TRACK, "1")
    original = await run(harness, options, track)
    path = original.outcomes[0].path
    assert path is not None
    harness.fetcher.started.clear()
    gate = harness.fetcher.gate = asyncio.Event()
    replacement = asyncio.create_task(run(harness, replace(options, force=True), track))

    await harness.fetcher.started.wait()
    try:
        path.rename(path.with_suffix(".backup"))
        path.write_bytes(b"external replacement")
    finally:
        gate.set()
    await replacement

    assert path.read_bytes() == b"external replacement"
    assert not parts(tmp_path)


async def test_missing_mp3_uses_verified_flac_with_no_available_stream(
    harness: Harness, options: DownloadOptions
) -> None:
    track = ItemRef(ItemKind.TRACK, "1")
    original = await run(harness, options, track)
    flac = original.outcomes[0].path
    assert flac is not None
    harness.streams.allowed["1"] = set()
    harness.streams.calls.clear()

    report = await run(harness, replace(options, conversion=MP3_COPY), track)

    assert report.downloaded == 1
    assert report.outcomes[0].path == flac
    assert report.outcomes[0].extra_paths == (flac.with_suffix(".mp3"),)
    assert flac.with_suffix(".mp3").is_file()
    assert not harness.streams.calls
    assert harness.fetcher.fetched == ["1"]


async def test_invalid_renumber_journal_only_blocks_its_own_disc(
    harness: Harness, options: DownloadOptions, tmp_path: Path
) -> None:
    album = replace(make_album("40", "Double"), disctotal=2)
    harness.catalog.add_album(
        album, [make_track("41", album), replace(make_track("42", album), discnumber=2)]
    )
    broken = tmp_path / "Artist - 2020 - Double" / "Disc 1"
    broken.mkdir(parents=True)
    journal = broken / ".uyerip-renumber.json"
    journal.write_text("invalid")

    report = await run(harness, options, album.ref)

    assert by_ref(report) == {
        "track:41": OutcomeStatus.FAILED,
        "track:42": OutcomeStatus.DOWNLOADED,
    }
    assert journal.read_text() == "invalid"


async def test_retry_finishes_chronological_numbering_after_journal_error(
    harness: Harness, options: DownloadOptions, tmp_path: Path
) -> None:
    later = replace(make_album("20"), type=AlbumType.SINGLE)
    earlier = replace(make_album("30"), type=AlbumType.SINGLE, release_date=date(2019, 1, 1))
    harness.catalog.add_album(later, [make_track("21", later)])
    harness.catalog.add_album(earlier, [make_track("31", earlier)])
    options = replace(
        options,
        layout=LayoutOptions(enabled=True, singles_numbering=SinglesNumbering.CHRONOLOGICAL),
    )
    await run(harness, options, later.ref)

    class FailingSink(ListSink):
        def emit(self, event: ProgressEvent) -> None:
            super().emit(event)
            if isinstance(event, TrackFinished):
                raise JournalError("interrupted")

    harness.sink = FailingSink()
    with pytest.raises(JournalError, match="interrupted"):
        await run(harness, options, earlier.ref)

    harness.sink = ListSink()
    report = await run(harness, options, earlier.ref)

    directory = tmp_path / "Artist" / "Singles"
    assert report.skipped == 1
    assert report.outcomes[0].path == directory / "01. Song 31.flac"
    assert (directory / "02. Song 21.flac").is_file()
    assert harness.fetcher.fetched == ["21", "31"]


async def test_custom_path_confirms_offline_track_until_manually_moved(
    harness: Harness, options: DownloadOptions, tmp_path: Path
) -> None:
    options = replace(options, layout=LayoutOptions(enabled=True, track="Music/{ext}/{title}"))
    ref = ItemRef(ItemKind.TRACK, "1")
    report = await run(harness, options, ref)
    path = report.outcomes[0].path
    assert path is not None
    harness.catalog.errors["get_track:1"] = NotFoundError("gone")

    offline = await run(harness, options, ref)
    path.rename(tmp_path / path.name)
    moved = await run(harness, options, ref)

    assert offline.outcomes[0].path == path
    assert offline.skipped == 1
    assert moved.failed == 1


async def test_legacy_tagged_custom_file_requires_proof_of_current_path(
    harness: Harness, options: DownloadOptions
) -> None:
    options = replace(options, layout=LayoutOptions(enabled=True, track="Music/{ext}/{title}"))
    ref = ItemRef(ItemKind.TRACK, "1")
    report = await run(harness, options, ref)
    path = report.outcomes[0].path
    assert path is not None
    key = harness.tagger.file_key(path)
    harness.tagger.identities[key] = replace(
        harness.tagger.identities[key],
        layout_key=None,
        relative_placement=None,
        legacy_naming=(("title", "Song 1"),),
    )
    harness.catalog.errors["get_track:1"] = NotFoundError("gone")

    unchanged = await run(harness, options, ref)
    renamed = await run(
        harness,
        replace(options, layout=replace(options.layout, track="Music/{ext}/New {title}")),
        ref,
    )

    assert unchanged.skipped == 1
    assert renamed.failed == 1


async def test_single_sequence_rule_does_not_serialize_album_tracks(
    harness: Harness, options: DownloadOptions
) -> None:
    layout = LayoutOptions(
        enabled=True,
        track="{title}/{tracknumber:02d}. {title}",
        rules=(LayoutRule("Singles/{sequence:02d}. {title}", (("release_type", "single"),)),),
    )
    gate = asyncio.Event()
    harness.fetcher.gate = gate

    async with asyncio.TaskGroup() as group:
        task = group.create_task(run(harness, replace(options, layout=layout)))
        try:
            async with asyncio.timeout(2):
                await harness.fetcher.overlapping.wait()
            assert harness.fetcher.in_flight == 2
        finally:
            gate.set()

    assert task.result().downloaded == 2


async def test_renumber_failure_uses_ref_that_produced_folder(
    harness: Harness, options: DownloadOptions, monkeypatch: pytest.MonkeyPatch
) -> None:
    single = replace(make_album("20"), type=AlbumType.SINGLE)
    harness.catalog.add_album(single, [make_track("21", single)])
    single_ref = ItemRef(ItemKind.ALBUM, single.id)
    layout = LayoutOptions(enabled=True, singles_numbering=SinglesNumbering.CHRONOLOGICAL)

    def fail(_directory: Path, _moves: dict[Path, Path]) -> None:
        raise StorageError("rename denied")

    monkeypatch.setattr(library_store, "apply_renames", fail)
    report = await run(harness, replace(options, layout=layout), ALBUM_REF, single_ref)

    [failure] = [outcome for outcome in report.outcomes if outcome.status is OutcomeStatus.FAILED]
    assert (failure.ref, failure.reason) == (single_ref, "rename denied")


async def test_later_track_retries_failed_cover_fetch(
    harness: Harness, options: DownloadOptions, tmp_path: Path
) -> None:
    harness.artwork.next_error = TidalApiError("cdn temporarily down")
    options = replace(options, artwork=ArtworkOptions(embed=False), max_concurrent=1)

    report = await run(harness, options)

    assert report.downloaded == 2
    assert (tmp_path / ALBUM_DIR / "cover.jpg").read_bytes() == b"jpeg:cover-10:1280"
    assert harness.artwork.calls == [("cover-10", 1280)] * 2


async def test_copy_verifies_existing_original_once(
    harness: Harness, options: DownloadOptions, monkeypatch: pytest.MonkeyPatch
) -> None:
    ref = ItemRef(ItemKind.TRACK, "1")
    original = (await run(harness, options, ref)).outcomes[0].path
    assert original is not None
    verified: list[Path] = []
    verify = harness.transcoder.verify

    async def count(path: Path, expected_duration: float | None = None) -> None:
        verified.append(path)
        await verify(path, expected_duration)

    monkeypatch.setattr(harness.transcoder, "verify", count)
    report = await run(harness, replace(options, conversion=MP3_COPY), ref)

    assert report.downloaded == 1
    assert len(verified) == 2, verified
    assert verified.count(original) == 1


async def test_numbered_singles_read_each_identity_once(
    harness: Harness, options: DownloadOptions
) -> None:
    refs = []
    for index in range(10, 22):
        album = replace(make_album(str(index)), type=AlbumType.SINGLE)
        track = make_track(str(index), album)
        harness.catalog.add_album(album, [track])
        refs.append(ItemRef(ItemKind.ALBUM, album.id))
    options = replace(options, layout=LayoutOptions(enabled=True))
    assert (await run(harness, options, *refs[:6])).downloaded == 6
    ports = harness.ports
    request = DownloadRequest("numbered", tuple(refs[6:]), options)
    report = await download(request, ports, harness.sink, harness.cancel)

    assert report.downloaded == 6
    assert isinstance(ports.library, CountingLibraryStore)
    assert 6 <= ports.library.identity_reads <= 12


async def test_offline_resolution_walks_root_once(
    harness: Harness, options: DownloadOptions
) -> None:
    options = replace(options, layout=LayoutOptions(enabled=True, track="Music/{title}"))
    refs = tuple(ItemRef(ItemKind.TRACK, str(index)) for index in (1, 2))
    assert (await run(harness, options, *refs)).downloaded == 2
    for ref in refs:
        harness.catalog.errors[f"get_track:{ref.id}"] = NotFoundError("gone")
    ports = harness.ports
    request = DownloadRequest("offline", refs, options)
    report = await download(request, ports, harness.sink, harness.cancel)

    assert report.skipped == 2
    assert isinstance(ports.library, CountingLibraryStore)
    assert ports.library.walks == 1


async def test_replacement_target_changed_after_candidate_lookup(
    harness: Harness, options: DownloadOptions, monkeypatch: pytest.MonkeyPatch
) -> None:
    ref = ItemRef(ItemKind.TRACK, "1")
    path = (await run(harness, options, ref)).outcomes[0].path
    assert path is not None
    ports = harness.ports
    fingerprint = ports.library.file_identity
    calls = 0

    async def replace_after_match(candidate: Path) -> FileIdentity | None:
        nonlocal calls
        result = await fingerprint(candidate)
        if candidate == path:
            calls += 1
            if calls == 3:
                replacement = path.with_suffix(".external")
                replacement.write_bytes(b"external")
                replacement.replace(path)
        return result

    monkeypatch.setattr(ports.library, "file_identity", replace_after_match)
    request = DownloadRequest("changed", (ref,), replace(options, force=True))
    report = await download(request, ports, harness.sink, harness.cancel)

    assert report.failed == 1
    assert report.outcomes[0].reason == f"Replacement target changed: {path}"
    assert path.read_bytes() == b"external"


async def test_local_conversion_source_changes_before_lock(
    harness: Harness, options: DownloadOptions, monkeypatch: pytest.MonkeyPatch
) -> None:
    ref = ItemRef(ItemKind.TRACK, "1")
    path = (await run(harness, options, ref)).outcomes[0].path
    assert path is not None
    recover = library_store.recover

    def remove_source(directory: Path) -> None:
        recover(directory)
        path.unlink(missing_ok=True)

    monkeypatch.setattr(library_store, "recover", remove_source)
    harness.transcoder.result = "fail"
    report = await run(harness, replace(options, conversion=MP3_COPY), ref)

    assert report.failed == 1
    assert f"Local conversion source changed: {path}" in (report.outcomes[0].reason or "")


async def test_verification_retry_rejects_replacement_stream_with_other_format(
    harness: Harness, options: DownloadOptions, monkeypatch: pytest.MonkeyPatch
) -> None:
    get_stream = harness.streams.get_stream

    async def replace_format(track_id: str, quality: Quality) -> StreamInfo:
        stream = await get_stream(track_id, quality)
        if len(harness.streams.calls) == 2:
            return replace(stream, codec="aac", extension="m4a")
        return stream

    monkeypatch.setattr(harness.streams, "get_stream", replace_format)
    harness.transcoder.verify_failures = 1
    report = await run(harness, options, ItemRef(ItemKind.TRACK, "1"))

    assert report.failed == 1
    assert report.outcomes[0].reason == "The replacement stream differs from the requested format"


async def test_legacy_offline_track_cannot_prove_multi_disc_rule(
    harness: Harness, options: DownloadOptions
) -> None:
    layout = LayoutOptions(
        enabled=True,
        track="Music/{title}",
        rules=(LayoutRule("Multi/{title}", (("multi_disc", False),)),),
    )
    options = replace(options, layout=layout)
    ref = ItemRef(ItemKind.TRACK, "1")
    path = (await run(harness, options, ref)).outcomes[0].path
    assert path is not None
    assert path.parent.name == "Multi"
    key = harness.tagger.file_key(path)
    harness.tagger.identities[key] = replace(
        harness.tagger.identities[key],
        layout_key=None,
        relative_placement=None,
        legacy_naming=(("title", "Song 1"),),
    )
    harness.catalog.errors["get_track:1"] = NotFoundError("gone")

    report = await run(harness, options, ref)

    assert report.failed == 1
    assert report.outcomes[0].path is None


async def test_offline_placement_listing_failure_becomes_warning(
    harness: Harness, options: DownloadOptions, monkeypatch: pytest.MonkeyPatch
) -> None:
    options = replace(options, layout=LayoutOptions(enabled=True, track="Music/{title}"))
    refs = tuple(ItemRef(ItemKind.TRACK, str(index)) for index in (1, 2))
    for ref in refs:
        harness.catalog.errors[f"get_track:{ref.id}"] = NotFoundError("gone")
    ports = harness.ports
    walks = 0

    async def fail(_root: Path) -> tuple[Path, ...]:
        nonlocal walks
        walks += 1
        raise OSError("listing unavailable")

    monkeypatch.setattr(ports.library, "walk_files", fail)
    request = DownloadRequest("offline-failure", refs, options)
    report = await download(request, ports, harness.sink, harness.cancel)

    assert report.failed == 2
    assert {outcome.warnings for outcome in report.outcomes} == {
        ("Cannot check local placement: listing unavailable",)
    }
    assert walks == 1


async def test_local_library_rechecks_replaced_file(
    harness: Harness, options: DownloadOptions
) -> None:
    report = await run(harness, options, ItemRef(ItemKind.TRACK, "1"))
    path = report.outcomes[0].path
    assert path is not None
    ports = harness.ports
    assert isinstance(ports.library, CountingLibraryStore)
    local = LocalLibrary(ports.library, ports.transcoder, options, path.parent)

    identity = await local.identity(path)
    assert identity is not None
    assert await local.identity(path) == identity
    await local.verify(path)
    assert ports.library.identity_reads == 1

    replacement = path.with_suffix(".external")
    replacement.write_bytes(b"replacement")
    replacement_identity = replace(identity, track_id="2")
    harness.tagger.identities[harness.tagger.file_key(replacement)] = replacement_identity
    replacement.replace(path)
    harness.transcoder.verify_failures = 1

    assert await local.identity(path) == replacement_identity
    assert ports.library.identity_reads == 2
    with pytest.raises(MediaError, match="Verification failed"):
        await local.verify(path)
    await local.verify(path)
    harness.transcoder.verify_failures = 1
    await local.verify(path)
    assert harness.transcoder.verify_failures == 1
    with pytest.raises(MediaError, match="Verification failed"):
        await local.verify(path, expected_duration=1)


async def test_local_library_walk_observes_publication_after_snapshot(
    harness: Harness, options: DownloadOptions, tmp_path: Path
) -> None:
    options = replace(options, layout=LayoutOptions(enabled=True, track="Music/{title}"))
    ports = harness.ports
    assert isinstance(ports.library, CountingLibraryStore)
    root = await ports.library.resolve_path(tmp_path)
    local = LocalLibrary(ports.library, ports.transcoder, options, root)
    assert await local.local_direct("1", "track") == ()

    report = await run(harness, options, ItemRef(ItemKind.TRACK, "1"))
    path = report.outcomes[0].path
    assert path is not None
    local.invalidate(path.parent)

    assert await local.local_direct("1", "track") == (path,)
    assert ports.library.walks == 1
