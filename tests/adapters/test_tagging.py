import io
import json
from collections.abc import Callable
from dataclasses import replace
from datetime import UTC, date, datetime
from pathlib import Path

import mutagen
import pytest
from mutagen.flac import FLAC
from mutagen.id3 import ID3
from mutagen.mp4 import MP4
from mutagen.oggopus import OggOpus
from mutagen.oggvorbis import OggVorbis
from PIL import Image

from uyerip.adapters.tagging import MutagenTagger, canonical_names, collect_fields, read_identity
from uyerip.services.errors import MediaError
from uyerip.services.models import (
    AlbumType,
    Credits,
    Lyrics,
    MediaIdentity,
    MediaRole,
    Quality,
    TrackTags,
)

type MakeTags = Callable[..., TrackTags]
type AudioCopy = Callable[[str], Path]

LYRICS = Lyrics(plain="plain text", synced="[00:01.00] synced")


def cover_bytes() -> bytes:
    output = io.BytesIO()
    Image.new("RGB", (16, 16), "green").save(output, format="JPEG")
    return output.getvalue()


def test_collect_fields(make_tags: MakeTags) -> None:
    fields = collect_fields(make_tags(lyrics=LYRICS))

    assert fields == {
        "title": "Song (Live)",
        "artist": "Artist",
        "albumartist": "Album Artist",
        "album": "Album",
        "tracknumber": "3",
        "tracktotal": "12",
        "discnumber": "2",
        "disctotal": "2",
        "date": "2020-05-17",
        "isrc": "USABC2000001",
        "copyright": "(C) Label",
        "explicit": "1",
        "lyrics": "[00:01.00] synced",
        "composer": "Comp",
        "lyricist": "Lyr, Ist",
        "producer": "Prod",
        "replaygain_track_gain": "-6.50 dB",
        "replaygain_track_peak": "0.980000",
        "replaygain_album_gain": "-7.25 dB",
        "replaygain_album_peak": "0.999000",
    }


def test_collect_fields_prefers_plain_when_not_synced_and_honors_switches(
    make_tags: MakeTags,
) -> None:
    tags = make_tags(lyrics=Lyrics(plain="plain text"), replaygain=False, contributors=None)
    track = replace(tags.job.track, explicit=False, isrc=None)
    tags = replace(tags, job=replace(tags.job, track=track, credits=None))

    fields = collect_fields(tags)

    assert fields["lyrics"] == "plain text"
    assert not {"composer", "explicit", "isrc"} & fields.keys()
    assert not any(name.startswith("replaygain") for name in fields)


def test_job_credits_are_used_when_tags_have_none(make_tags: MakeTags) -> None:
    tags = make_tags(contributors=None)
    tags = replace(tags, job=replace(tags.job, credits=Credits(composers=("Job Comp",))))

    assert collect_fields(tags)["composer"] == "Job Comp"


def test_excluded_names_use_aliases_and_groups(make_tags: MakeTags) -> None:
    fields = collect_fields(
        make_tags(exclude_tags=frozenset({"YEAR", " ISRC ", "replaygain", "album_artist"}))
    )

    assert not {"date", "isrc", "albumartist"} & fields.keys()
    assert not any(name.startswith("replaygain") for name in fields)
    assert canonical_names(frozenset({"replaygain"})) >= {"replaygain_track_gain"}


def test_flac_round_trip(make_tags: MakeTags, audio_copy: AudioCopy) -> None:
    path = audio_copy("a.flac")
    tags = make_tags(lyrics=LYRICS, cover=cover_bytes())

    MutagenTagger().write(path, tags)
    MutagenTagger().write(path, tags)

    audio = FLAC(path)
    assert audio["TITLE"] == ["Song (Live)"]
    assert audio["TRACKNUMBER"] == ["3"]
    assert audio["TRACKTOTAL"] == ["12"]
    assert audio["ISRC"] == ["USABC2000001"]
    assert audio["REPLAYGAIN_TRACK_GAIN"] == ["-6.50 dB"]
    assert audio["LYRICIST"] == ["Lyr, Ist"]
    assert audio["ITUNESADVISORY"] == ["1"]
    assert len(audio.pictures) == 1
    assert (audio.pictures[0].mime, audio.pictures[0].type) == ("image/jpeg", 3)
    assert (audio.pictures[0].width, audio.pictures[0].height) == (16, 16)


def test_write_replaces_existing_tags_and_skips_cover_when_excluded(
    make_tags: MakeTags, audio_copy: AudioCopy
) -> None:
    path = audio_copy("a.flac")
    old = FLAC(path)
    old["GENRE"] = ["Old"]
    old.save()

    MutagenTagger().write(path, make_tags(cover=cover_bytes(), exclude_tags=frozenset({"cover"})))

    audio = FLAC(path)
    assert "GENRE" not in audio
    assert audio.pictures == []


def test_m4a_round_trip(make_tags: MakeTags, audio_copy: AudioCopy) -> None:
    path = audio_copy("a.m4a")

    MutagenTagger().write(path, make_tags(lyrics=LYRICS, cover=cover_bytes()))
    MutagenTagger().write(path, make_tags(lyrics=LYRICS, cover=cover_bytes()))

    audio = MP4(path)
    assert audio["\xa9nam"] == ["Song (Live)"]
    assert audio["aART"] == ["Album Artist"]
    assert audio["trkn"] == [(3, 12)]
    assert audio["disk"] == [(2, 2)]
    assert audio["\xa9day"] == ["2020-05-17"]
    assert audio["\xa9wrt"] == ["Comp"]
    assert audio["----:com.apple.iTunes:ISRC"] == [b"USABC2000001"]
    assert audio["----:com.apple.iTunes:replaygain_track_gain"] == [b"-6.50 dB"]
    assert audio["rtng"] == [1]
    assert len(audio["covr"]) == 1


def test_mp3_round_trip_uses_id3v23(make_tags: MakeTags, audio_copy: AudioCopy) -> None:
    path = audio_copy("a.mp3")

    MutagenTagger().write(path, make_tags(lyrics=LYRICS, cover=cover_bytes()))
    MutagenTagger().write(path, make_tags(lyrics=LYRICS, cover=cover_bytes()))

    audio = ID3(path)
    assert audio.version == (2, 3, 0)
    assert audio["TIT2"].text == ["Song (Live)"]
    assert audio["TRCK"].text == ["3/12"]
    assert audio["TPOS"].text == ["2/2"]
    assert str(audio["TDRC"].text[0]) == "2020-05-17"
    assert audio["TSRC"].text == ["USABC2000001"]
    assert audio["TCOM"].text == ["Comp"]
    assert audio["TEXT"].text == ["Lyr, Ist"]
    assert audio["TCOP"].text == ["(C) Label"]
    assert audio["USLT::eng"].text == "[00:01.00] synced"
    assert audio["TXXX:REPLAYGAIN_ALBUM_PEAK"].text == ["0.999000"]
    assert audio["APIC:Cover"].mime == "image/jpeg"


def test_mp3_date_is_written_in_id3v23_frames(make_tags: MakeTags, audio_copy: AudioCopy) -> None:
    path = audio_copy("a.mp3")

    MutagenTagger().write(path, make_tags())

    raw = path.read_bytes()
    assert b"TYER" in raw
    assert b"TDAT" in raw
    assert b"TDRC" not in raw
    assert str(ID3(path)["TDRC"].text[0]) == "2020-05-17"


def test_mp3_without_total_writes_plain_numbers(make_tags: MakeTags, audio_copy: AudioCopy) -> None:
    path = audio_copy("a.mp3")

    MutagenTagger().write(path, make_tags(exclude_tags=frozenset({"tracktotal", "disctotal"})))

    audio = ID3(path)
    assert audio["TRCK"].text == ["3"]
    assert audio["TPOS"].text == ["2"]


def test_opus_round_trip(make_tags: MakeTags, audio_copy: AudioCopy) -> None:
    path = audio_copy("a.opus")

    MutagenTagger().write(path, make_tags(cover=cover_bytes()))

    audio = OggOpus(path)
    assert audio["TITLE"] == ["Song (Live)"]
    assert audio["REPLAYGAIN_ALBUM_GAIN"] == ["-7.25 dB"]
    assert len(audio["METADATA_BLOCK_PICTURE"]) == 1


def test_ogg_vorbis_is_detected_from_content(make_tags: MakeTags, audio_copy: AudioCopy) -> None:
    path = audio_copy("a.ogg")

    MutagenTagger().write(path, make_tags())

    assert OggVorbis(path)["ARTIST"] == ["Artist"]


def test_ogg_file_that_is_not_vorbis_or_opus(
    make_tags: MakeTags, audio_copy: AudioCopy, tmp_path: Path
) -> None:
    path = audio_copy("a.flac").rename(tmp_path / "wrong.ogg")

    with pytest.raises(MediaError, match="not an Ogg"):
        MutagenTagger().write(path, make_tags())


def test_unsupported_extension(make_tags: MakeTags, tmp_path: Path) -> None:
    with pytest.raises(MediaError, match="unsupported file type"):
        MutagenTagger().write(tmp_path / "a.wav", make_tags())


def test_corrupt_file_is_a_media_error(make_tags: MakeTags, tmp_path: Path) -> None:
    path = tmp_path / "a.flac"
    path.write_bytes(b"not flac at all")

    with pytest.raises(MediaError, match=r"Cannot tag a\.flac"):
        MutagenTagger().write(path, make_tags())


def test_cover_that_is_not_an_image_still_embeds(
    make_tags: MakeTags, audio_copy: AudioCopy
) -> None:
    path = audio_copy("a.flac")

    MutagenTagger().write(path, make_tags(cover=b"raw"))

    assert FLAC(path).pictures[0].data == b"raw"


@pytest.mark.parametrize("name", ["a.m4a", "a.mp3"])
def test_sparse_tags_on_a_file_without_tags(
    make_tags: MakeTags, audio_copy: AudioCopy, name: str
) -> None:
    path = audio_copy(name)
    mutagen.File(path).delete()
    tags = make_tags(
        contributors=None,
        replaygain=False,
        exclude_tags=frozenset({"tracknumber", "discnumber", "cover"}),
        cover=cover_bytes(),
    )
    track = replace(tags.job.track, explicit=False, isrc=None)
    tags = replace(tags, job=replace(tags.job, track=track))

    MutagenTagger().write(path, tags)

    audio = mutagen.File(path)
    keys = {str(key) for key in audio.tags}
    assert not {"trkn", "disk", "covr", "TRCK", "TPOS", "APIC:Cover", "rtng", "TSRC"} & keys
    assert keys


def test_m4a_without_an_ilst_atom_gets_tags(
    make_tags: MakeTags, audio_copy: AudioCopy, monkeypatch: pytest.MonkeyPatch
) -> None:
    class Bare(MP4):
        def __init__(self, filename: Path) -> None:
            super().__init__(filename)
            self.tags = None

    path = audio_copy("a.m4a")
    monkeypatch.setattr("uyerip.adapters.tagging.MP4", Bare)

    MutagenTagger().write(path, make_tags())

    assert MP4(path)["\xa9nam"] == ["Song (Live)"]


@pytest.mark.parametrize("extension", ["flac", "m4a", "mp3", "opus", "ogg"])
def test_identity_roundtrip(extension: str, audio_copy: AudioCopy, make_tags: MakeTags) -> None:
    path = audio_copy(f"track.{extension}")
    identity = MediaIdentity(
        track_id="10",
        album_id="20",
        release_type=AlbumType.ALBUM,
        release_date=date(2025, 1, 1),
        source="tidal",
        saved_at=datetime(2026, 1, 1, tzinfo=UTC),
        quality=Quality.LOSSLESS,
        role=MediaRole.ORIGINAL,
        numbered=True,
        bit_depth=16,
        sample_rate=44100,
        isrc="USABC2000001",
        codec="flac",
        profile="original",
        placement="album/track.flac",
    )

    assert read_identity(path) is None
    MutagenTagger().write(path, replace(make_tags(), identity=identity))

    assert read_identity(path) == identity


def test_read_identity_ignores_missing_or_unreadable_audio(tmp_path: Path) -> None:
    path = tmp_path / "track.flac"

    assert read_identity(path) is None
    path.write_bytes(b"not audio")
    assert read_identity(path) is None


@pytest.mark.parametrize("value", ["[]", '{"track_id": "10", "numbered": "false"}'])
def test_read_identity_ignores_invalid_metadata(value: str, audio_copy: AudioCopy) -> None:
    path = audio_copy("track.flac")
    audio = FLAC(path)
    audio["UYERIP"] = value
    audio.save()

    assert read_identity(path) is None


def test_read_identity_ignores_unknown_role(audio_copy: AudioCopy) -> None:
    path = audio_copy("track.flac")
    audio = FLAC(path)
    audio["UYERIP"] = json.dumps(
        {
            "track_id": "10",
            "album_id": "20",
            "release_type": "ALBUM",
            "release_date": None,
            "source": "album:20",
            "saved_at": "2026-01-01T00:00:00+00:00",
            "quality": "LOSSLESS",
            "role": "unknown",
            "numbered": False,
        }
    )
    audio.save()

    assert read_identity(path) is None
