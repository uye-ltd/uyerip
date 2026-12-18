import shutil
from collections.abc import Callable
from dataclasses import replace
from datetime import date
from pathlib import Path

import pytest

from uyerip.adapters.tidal.http import RetryPolicy
from uyerip.services.models import (
    Album,
    AlbumRef,
    Artist,
    Credits,
    Lyrics,
    Quality,
    StreamInfo,
    Track,
    TrackJob,
    TrackTags,
)

CREDITS = Credits(composers=("Comp",), lyricists=("Lyr", "Ist"), producers=("Prod",))
AUDIO_FIXTURES = Path(__file__).resolve().parents[1] / "fixtures" / "audio"


async def no_sleep(seconds: float) -> None:
    return None


@pytest.fixture
def retry() -> RetryPolicy:
    return RetryPolicy(max_retries=2, sleep=no_sleep)


@pytest.fixture
def audio_copy(tmp_path: Path) -> Callable[[str], Path]:
    def copy(name: str) -> Path:
        destination = tmp_path / name
        shutil.copyfile(AUDIO_FIXTURES / f"silence.{name.rsplit('.', 1)[-1]}", destination)
        return destination

    return copy


@pytest.fixture
def make_tags(tmp_path: Path) -> Callable[..., TrackTags]:
    """Build `TrackTags` for a fully populated track; keyword arguments replace its fields."""
    artist = Artist("1", "Artist")
    album = Album(
        id="10",
        title="Album",
        artists=(artist,),
        albumartist="Album Artist",
        release_date=date(2020, 5, 17),
        tracktotal=12,
        disctotal=2,
        copyright="(C) Label",
    )
    track = Track(
        id="100",
        title="Song (Live)",
        artists=(artist,),
        artist="Artist",
        album=AlbumRef("10", "Album"),
        tracknumber=3,
        discnumber=2,
        isrc="USABC2000001",
        explicit=True,
    )
    job = TrackJob(
        ref=track.ref,
        track=track,
        album=album,
        directory=tmp_path,
        stem="song",
        quality=Quality.LOSSLESS,
    )
    stream = StreamInfo(
        urls=("https://example.test/a",),
        codec="flac",
        extension="flac",
        quality=Quality.LOSSLESS,
        replay_gain=-6.5,
        peak=0.98,
        album_replay_gain=-7.25,
        album_peak=0.999,
    )
    base = TrackTags(job=job, stream=stream)

    def make(
        *,
        cover: bytes | None = None,
        lyrics: Lyrics | None = None,
        contributors: Credits | None = CREDITS,
        replaygain: bool = True,
        exclude_tags: frozenset[str] = frozenset(),
    ) -> TrackTags:
        return replace(
            base,
            cover=cover,
            lyrics=lyrics,
            credits=contributors,
            replaygain=replaygain,
            exclude_tags=exclude_tags,
        )

    return make
