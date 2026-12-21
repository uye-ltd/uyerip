from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import pytest

from uyerip.services.errors import InvalidInputError
from uyerip.services.models import (
    Album,
    AlbumRef,
    Artist,
    FavoritesKind,
    ItemKind,
    ItemRef,
    OutcomeStatus,
    Playlist,
    PlaylistContext,
    PlaylistLayout,
    Quality,
    RunReport,
    Service,
    TidalSession,
    Track,
    TrackJob,
    TrackOutcome,
    best_quality,
    full_title,
    join_artists,
)

START = datetime(2026, 12, 18, 10, 0, tzinfo=UTC)
ALBUM = Album(
    id="10",
    title="Album",
    artists=(Artist("1", "A"),),
    albumartist="A",
    release_date=date(2020, 5, 1),
    tracktotal=12,
)
TRACK = Track(
    id="20",
    title="Song",
    artists=(Artist("1", "A"),),
    artist="A",
    album=AlbumRef("10", "Album"),
    tracknumber=3,
)
PLAYLIST = Playlist(id="36ea71a8-445e-41a4-82ab-6628c581535d", title="Mix Tape", tracks_count=40)
PLAYLIST_REF = ItemRef(ItemKind.PLAYLIST, PLAYLIST.id)


@pytest.mark.parametrize(
    ("quality", "expected"),
    [
        (Quality.LOSSLESS, (Quality.LOSSLESS, Quality.HIGH, Quality.LOW)),
        (Quality.HIGH, (Quality.HIGH, Quality.LOW)),
        (Quality.LOW, (Quality.LOW,)),
    ],
)
def test_quality_fallbacks(quality: Quality, expected: tuple[Quality, ...]) -> None:
    assert quality.fallbacks() == expected


def test_quality_order() -> None:
    assert Quality.LOW.rank < Quality.HIGH.rank < Quality.LOSSLESS.rank
    assert best_quality([Quality.HIGH, Quality.LOSSLESS, Quality.LOW]) is Quality.LOSSLESS
    assert best_quality([]) is None


@pytest.mark.parametrize(
    ("title", "version", "expected"),
    [
        ("Song ", None, "Song"),
        ("Song", "", "Song"),
        ("Song", "Live", "Song (Live)"),
        ("Song (Live)", "Live", "Song (Live)"),
    ],
)
def test_full_title(title: str, version: str | None, expected: str) -> None:
    assert full_title(title, version) == expected


def test_join_artists() -> None:
    assert join_artists([Artist("1", "A"), Artist("2", "B")]) == "A, B"


def test_item_ref_str_and_url() -> None:
    ref = ItemRef(ItemKind.ALBUM, "42")

    assert str(ref) == "album:42"
    assert ref.url == "https://tidal.com/browse/album/42"
    assert ItemRef(ItemKind.FAVORITES, FavoritesKind.TRACKS).url is None
    assert ItemRef.parse(str(ref)) == ref


def test_spotify_ref_round_trip() -> None:
    ref = ItemRef(ItemKind.PLAYLIST, "37i9dQZF1DXcBWIGoYBM5M", Service.SPOTIFY)

    assert str(ref) == "spotify:playlist:37i9dQZF1DXcBWIGoYBM5M"
    assert ref.url == "https://open.spotify.com/playlist/37i9dQZF1DXcBWIGoYBM5M"
    assert ItemRef.parse(str(ref)) == ref


def test_spotify_ref_rejects_unsupported_kinds() -> None:
    with pytest.raises(InvalidInputError, match="Spotify mix references are not supported"):
        ItemRef(ItemKind.MIX, "0" * 22, Service.SPOTIFY)
    with pytest.raises(InvalidInputError, match="expected one of track, album, artist, playlist"):
        ItemRef.parse(f"spotify:show:{'0' * 22}")
    with pytest.raises(InvalidInputError, match="kind:id"):
        ItemRef.parse("spotify:track")


def test_item_ref_rejects_bad_ids() -> None:
    with pytest.raises(InvalidInputError, match="Invalid album ID"):
        ItemRef(ItemKind.ALBUM, "x")
    with pytest.raises(InvalidInputError, match="kind:id"):
        ItemRef.parse("42")


def test_album_and_track_properties() -> None:
    assert ALBUM.year == 2020
    assert Album(id="1", title="T", artists=(), albumartist="").year is None
    assert ALBUM.ref == ItemRef(ItemKind.ALBUM, "10")
    assert TRACK.ref == ItemRef(ItemKind.TRACK, "20")


def _job(playlist: PlaylistContext | None = None) -> TrackJob:
    return TrackJob(
        ref=TRACK.ref,
        track=TRACK,
        album=ALBUM,
        directory=Path("out"),
        stem="03. A - Song",
        quality=Quality.LOSSLESS,
        playlist=playlist,
    )


def test_track_job_tags_without_playlist() -> None:
    job = _job()

    assert job.path("flac") == Path("out/03. A - Song.flac")
    assert (job.tag_album, job.tag_tracknumber, job.tag_tracktotal) == ("Album", 3, 12)


def test_track_job_tags_in_playlist_folder_layout() -> None:
    job = _job(PlaylistContext(PLAYLIST, PLAYLIST_REF, position=7))

    assert (job.tag_album, job.tag_tracknumber, job.tag_tracktotal) == ("Mix Tape", 7, 40)


@pytest.mark.parametrize(
    "context",
    [
        PlaylistContext(PLAYLIST, PLAYLIST_REF, position=7, layout=PlaylistLayout.LIBRARY),
        PlaylistContext(
            PLAYLIST, PLAYLIST_REF, position=7, album_as_playlist=False, renumber=False
        ),
    ],
)
def test_track_job_tags_keep_album_values(context: PlaylistContext) -> None:
    job = _job(context)

    assert (job.tag_album, job.tag_tracknumber, job.tag_tracktotal) == ("Album", 3, 12)


def _report(*statuses: OutcomeStatus) -> RunReport:
    outcomes = tuple(
        TrackOutcome(ItemRef(ItemKind.TRACK, str(index)), f"T{index}", status)
        for index, status in enumerate(statuses)
    )
    return RunReport("req-1", outcomes, START, START + timedelta(seconds=5))


def test_report_counts() -> None:
    report = _report(
        OutcomeStatus.DOWNLOADED,
        OutcomeStatus.DOWNLOADED,
        OutcomeStatus.SKIPPED,
        OutcomeStatus.FAILED,
        OutcomeStatus.PLANNED,
    )

    assert (report.downloaded, report.skipped, report.failed, report.planned) == (2, 1, 1, 1)
    assert not report.ok
    assert report.duration == timedelta(seconds=5)
    assert _report(OutcomeStatus.SKIPPED).ok


def test_outcome_round_trip() -> None:
    outcome = TrackOutcome(
        ItemRef(ItemKind.TRACK, "1"),
        "Song",
        OutcomeStatus.FAILED,
        reason="Audio processing failed",
        path=Path("/music/a.flac"),
        extra_paths=(Path("/music/a.mp3"),),
        quality=Quality.LOSSLESS,
        source=ItemRef(ItemKind.ALBUM, "9"),
        warnings=("Cover not saved",),
        error_kind="MediaError",
    )

    assert TrackOutcome.from_dict(outcome.to_dict()) == outcome


def test_outcome_and_report_from_dict_default_optional_keys() -> None:
    outcome = TrackOutcome(ItemRef(ItemKind.TRACK, "1"), "Song", OutcomeStatus.SKIPPED)
    data = outcome.to_dict()
    del data["source"], data["warnings"]
    report = _report().to_dict()
    del report["cancelled"]

    assert TrackOutcome.from_dict(data) == outcome
    assert not RunReport.from_dict(report).cancelled


def test_report_round_trip() -> None:
    report = replace(
        _report(OutcomeStatus.FAILED, OutcomeStatus.SKIPPED),
        cancelled=True,
        renames=((Path("01. Song.flac"), Path("02. Song.flac")),),
    )
    data = report.to_dict()

    assert (data["failed"], data["planned"], data["cancelled"]) == (1, 0, True)
    assert RunReport.from_dict(data) == report


@pytest.mark.parametrize(
    ("change", "message"),
    [
        ({"schema_version": 2}, "unsupported schema_version"),
        ({"schema_version": True}, "unsupported schema_version"),
        ({"status": "lost"}, "expected one of downloaded, skipped, failed, planned"),
        ({"source": "album:x"}, "Invalid album ID"),
        ({"warnings": [1]}, "list of strings"),
        ({"ref": "track:x"}, "Invalid track ID"),
        ({"title": 1}, "expected a string"),
        ({"reason": 3}, "expected a string"),
        ({"path": ""}, "non-empty path"),
        ({"path": 5}, "expected a string"),
        ({"extra_paths": "a"}, "expected a list"),
        ({"extra_paths": [1]}, "list of strings"),
        ({"extra_paths": [""]}, "non-empty paths"),
        ({"quality": "HI_RES"}, "expected one of"),
    ],
)
def test_outcome_from_dict_rejects(change: dict[str, object], message: str) -> None:
    data = TrackOutcome(ItemRef(ItemKind.TRACK, "1"), "Song", OutcomeStatus.SKIPPED).to_dict()

    with pytest.raises(InvalidInputError, match=message):
        TrackOutcome.from_dict(data | change)


def test_outcome_from_dict_rejects_missing_keys_and_non_objects() -> None:
    with pytest.raises(InvalidInputError, match="missing"):
        TrackOutcome.from_dict({"schema_version": 1})
    with pytest.raises(InvalidInputError, match="expected an object, got list"):
        TrackOutcome.from_dict([])


@pytest.mark.parametrize(
    ("change", "message"),
    [
        ({"started_at": "yesterday"}, "ISO 8601"),
        ({"started_at": "2026-12-18T10:00:00"}, "no time zone"),
        ({"outcomes": [{"schema_version": 1}]}, "missing"),
    ],
)
def test_report_from_dict_rejects(change: dict[str, object], message: str) -> None:
    with pytest.raises(InvalidInputError, match=message):
        RunReport.from_dict(_report().to_dict() | change)


def test_session_expiry_and_repr_hide_tokens() -> None:
    session = TidalSession(
        access_token="secret-access",
        refresh_token="secret-refresh",
        expires_at=START + timedelta(minutes=10),
        user_id="1",
        country_code="US",
    )

    assert session.expires_within(START, timedelta(minutes=15))
    assert not session.expires_within(START, timedelta(minutes=5))
    assert "secret" not in repr(session)
