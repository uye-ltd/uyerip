import base64
import io
import json
from collections.abc import Callable
from dataclasses import asdict
from datetime import date, datetime
from pathlib import Path
from typing import Final, cast

import mutagen
from mutagen import MutagenError
from mutagen.flac import FLAC, Picture
from mutagen.id3 import (
    APIC,
    ID3,
    TALB,
    TCOM,
    TCOP,
    TDRC,
    TEXT,
    TIT2,
    TPE1,
    TPE2,
    TPOS,
    TRCK,
    TSRC,
    TXXX,
    USLT,
    Frame,
)
from mutagen.mp3 import MP3
from mutagen.mp4 import MP4, MP4Cover, MP4FreeForm, MP4Tags
from mutagen.oggopus import OggOpus
from mutagen.oggvorbis import OggVorbis
from PIL import Image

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

# Canonical tag names accepted in `exclude_tags`; aliases map to them.
_ALIASES: Final = {
    "year": "date",
    "album_artist": "albumartist",
    "totaltracks": "tracktotal",
    "totaldiscs": "disctotal",
    "track": "tracknumber",
    "disc": "discnumber",
    "unsyncedlyrics": "lyrics",
}
_REPLAYGAIN: Final = (
    "replaygain_track_gain",
    "replaygain_track_peak",
    "replaygain_album_gain",
    "replaygain_album_peak",
)
_ITUNES: Final = "----:com.apple.iTunes:"
_COVER_TYPE_FRONT: Final = 3
_EXPLICIT_RATING: Final = 1
_UTF8: Final = 3


def canonical_names(names: frozenset[str]) -> frozenset[str]:
    """Normalize excluded tag names; `replaygain` stands for all four ReplayGain tags."""
    result: set[str] = set()
    for name in names:
        lowered = name.strip().lower()
        lowered = _ALIASES.get(lowered, lowered)
        if lowered == "replaygain":
            result.update(_REPLAYGAIN)
        else:
            result.add(lowered)
    return frozenset(result)


def collect_fields(tags: TrackTags) -> dict[str, str]:
    """Map canonical tag names to text values, without empty or excluded ones."""
    job, track, album = tags.job, tags.job.track, tags.job.album
    contributors = tags.credits or job.credits
    fields: dict[str, str | None] = {
        "title": track.title,
        "artist": track.artist,
        "albumartist": album.albumartist,
        "album": job.tag_album,
        "tracknumber": str(job.tag_tracknumber),
        "tracktotal": str(job.tag_tracktotal),
        "discnumber": str(track.discnumber),
        "disctotal": str(album.disctotal),
        "date": None if album.release_date is None else album.release_date.isoformat(),
        "isrc": track.isrc,
        "copyright": album.copyright,
        "explicit": "1" if track.explicit else None,
        "lyrics": _lyrics_text(tags.lyrics),
        **_credit_fields(contributors),
        **_replaygain_fields(tags),
    }
    excluded = canonical_names(tags.exclude_tags)
    result = {
        name: value.strip()
        for name, value in fields.items()
        if value and value.strip() and name not in excluded
    }
    if tags.identity is not None:
        values = asdict(tags.identity)
        result["uyerip"] = json.dumps(values, default=_identity_json_default)
    return result


def _identity_json_default(value: date | datetime) -> str:
    return value.isoformat()


def _lyrics_text(lyrics: Lyrics | None) -> str | None:
    if lyrics is None:
        return None
    return lyrics.synced or lyrics.plain


def _credit_fields(contributors: Credits | None) -> dict[str, str | None]:
    if contributors is None:
        return {}
    return {
        "composer": ", ".join(contributors.composers),
        "lyricist": ", ".join(contributors.lyricists),
        "producer": ", ".join(contributors.producers),
    }


def _replaygain_fields(tags: TrackTags) -> dict[str, str | None]:
    if not tags.replaygain:
        return {}
    stream = tags.stream
    return {
        "replaygain_track_gain": _gain(stream.replay_gain),
        "replaygain_track_peak": _peak(stream.peak),
        "replaygain_album_gain": _gain(stream.album_replay_gain),
        "replaygain_album_peak": _peak(stream.album_peak),
    }


def _gain(value: float | None) -> str | None:
    return None if value is None else f"{value:.2f} dB"


def _peak(value: float | None) -> str | None:
    return None if value is None else f"{value:.6f}"


def _cover(tags: TrackTags) -> bytes | None:
    if not tags.cover or "cover" in canonical_names(tags.exclude_tags):
        return None
    return tags.cover


def _picture(cover: bytes) -> Picture:
    picture = Picture()
    picture.type = _COVER_TYPE_FRONT
    picture.mime = "image/jpeg"
    picture.desc = "Cover"
    picture.data = cover
    try:
        with Image.open(io.BytesIO(cover)) as image:
            picture.width, picture.height = image.size
            picture.depth = 8 * len(image.getbands())
    except OSError:
        pass  # A picture block without dimensions is still valid.
    return picture


_VORBIS_KEYS: Final = {
    "uyerip": "UYERIP",
    "title": "TITLE",
    "artist": "ARTIST",
    "albumartist": "ALBUMARTIST",
    "album": "ALBUM",
    "tracknumber": "TRACKNUMBER",
    "tracktotal": "TRACKTOTAL",
    "discnumber": "DISCNUMBER",
    "disctotal": "DISCTOTAL",
    "date": "DATE",
    "isrc": "ISRC",
    "copyright": "COPYRIGHT",
    "composer": "COMPOSER",
    "lyricist": "LYRICIST",
    "producer": "PRODUCER",
    "lyrics": "LYRICS",
    "explicit": "ITUNESADVISORY",
    **{name: name.upper() for name in _REPLAYGAIN},
}


def _write_flac(path: Path, tags: TrackTags, fields: dict[str, str]) -> None:
    audio = FLAC(path)
    audio.clear()
    audio.clear_pictures()
    for name, value in fields.items():
        audio[_VORBIS_KEYS[name]] = [value]
    if (cover := _cover(tags)) is not None:
        audio.add_picture(_picture(cover))
    audio.save()


def _write_ogg(path: Path, tags: TrackTags, fields: dict[str, str]) -> None:
    audio = _open_ogg(path)
    audio.clear()
    for name, value in fields.items():
        audio[_VORBIS_KEYS[name]] = [value]
    if (cover := _cover(tags)) is not None:
        block = base64.b64encode(_picture(cover).write()).decode("ascii")
        audio["METADATA_BLOCK_PICTURE"] = [block]
    audio.save()


def _open_ogg(path: Path) -> OggOpus | OggVorbis:
    if path.suffix.lower() == ".opus":
        return OggOpus(path)
    detected = mutagen.File(path)
    if isinstance(detected, OggOpus | OggVorbis):
        return detected
    raise MediaError(f"{path.name} is not an Ogg Vorbis or Opus file")


_MP4_TEXT_KEYS: Final = {
    "title": "\xa9nam",
    "artist": "\xa9ART",
    "albumartist": "aART",
    "album": "\xa9alb",
    "date": "\xa9day",
    "copyright": "cprt",
    "composer": "\xa9wrt",
    "lyrics": "\xa9lyr",
}
_MP4_FREEFORM_KEYS: Final = {
    "uyerip": "UYERIP",
    "isrc": "ISRC",
    "lyricist": "LYRICIST",
    "producer": "PRODUCER",
    **{name: name for name in _REPLAYGAIN},
}


def _mp4_items(fields: dict[str, str]) -> dict[str, list[object]]:
    items: dict[str, list[object]] = {
        key: [fields[name]] for name, key in _MP4_TEXT_KEYS.items() if name in fields
    }
    for name, key in _MP4_FREEFORM_KEYS.items():
        if name in fields:
            items[_ITUNES + key] = [MP4FreeForm(fields[name].encode("utf-8"))]
    return items


def _mp4_numbers(fields: dict[str, str]) -> dict[str, list[object]]:
    items: dict[str, list[object]] = {}
    for name, key in (("track", "trkn"), ("disc", "disk")):
        if f"{name}number" in fields:
            number, total = fields[f"{name}number"], fields.get(f"{name}total", "0")
            items[key] = [(int(number), int(total))]
    if "explicit" in fields:
        items["rtng"] = [_EXPLICIT_RATING]
    return items


def _write_mp4(path: Path, tags: TrackTags, fields: dict[str, str]) -> None:
    audio = MP4(path)
    if audio.tags is None:
        audio.add_tags()
    items = cast("MP4Tags", audio.tags)
    items.clear()

    items.update(_mp4_items(fields))
    items.update(_mp4_numbers(fields))
    if (cover := _cover(tags)) is not None:
        items["covr"] = [MP4Cover(cover, imageformat=MP4Cover.FORMAT_JPEG)]
    audio.save()


_ID3_TEXT_FRAMES: Final = {
    "title": TIT2,
    "artist": TPE1,
    "albumartist": TPE2,
    "album": TALB,
    "isrc": TSRC,
    "composer": TCOM,
    "lyricist": TEXT,
    "copyright": TCOP,
    "date": TDRC,
}
_ID3_USER_TEXT: Final = ("uyerip", "producer", "explicit", *_REPLAYGAIN)


def _id3_frames(fields: dict[str, str]) -> list[Frame]:
    frames: list[Frame] = [
        frame(encoding=_UTF8, text=[fields[name]])
        for name, frame in _ID3_TEXT_FRAMES.items()
        if name in fields
    ]
    for name, frame in (("track", TRCK), ("disc", TPOS)):
        if f"{name}number" in fields:
            total = fields.get(f"{name}total")
            text = fields[f"{name}number"] + (f"/{total}" if total else "")
            frames.append(frame(encoding=_UTF8, text=[text]))
    if "lyrics" in fields:
        frames.append(USLT(encoding=_UTF8, lang="eng", desc="", text=fields["lyrics"]))
    frames.extend(
        TXXX(
            encoding=_UTF8,
            desc="ITUNESADVISORY" if name == "explicit" else name.upper(),
            text=[fields[name]],
        )
        for name in _ID3_USER_TEXT
        if name in fields
    )
    return frames


def _write_mp3(path: Path, tags: TrackTags, fields: dict[str, str]) -> None:
    audio = MP3(path)
    if audio.tags is None:
        audio.add_tags()
    items = cast("ID3", audio.tags)
    items.clear()

    for frame in _id3_frames(fields):
        items.add(frame)
    if (cover := _cover(tags)) is not None:
        items.add(
            APIC(
                encoding=_UTF8,
                mime="image/jpeg",
                type=_COVER_TYPE_FRONT,
                desc="Cover",
                data=cover,
            )
        )

    # Saving as v2.3 keeps v2.4-only frames such as TDRC unless they are converted first.
    items.update_to_v23()
    audio.save(v1=0, v2_version=3)


type _Writer = Callable[[Path, TrackTags, dict[str, str]], None]

_WRITERS: Final[dict[str, _Writer]] = {
    ".flac": _write_flac,
    ".m4a": _write_mp4,
    ".mp4": _write_mp4,
    ".mp3": _write_mp3,
    ".opus": _write_ogg,
    ".ogg": _write_ogg,
}


class MutagenTagger:
    """Write tags into FLAC, MP4, MP3, and Ogg files with mutagen."""

    def write(self, path: Path, tags: TrackTags) -> None:
        """Replace the file's tags, skipping `tags.exclude_tags`; `cover` skips the picture."""
        writer = _WRITERS.get(path.suffix.lower())
        if writer is None:
            raise MediaError(f"Cannot tag {path.name}: unsupported file type {path.suffix!r}")
        try:
            writer(path, tags, collect_fields(tags))
        except mutagen.MutagenError as error:
            raise MediaError(f"Cannot tag {path.name}: {error}") from error


_IDENTITY_STRINGS: Final = ("track_id", "album_id", "source", "role")
_IDENTITY_OPTIONAL_STRINGS: Final = (
    "release_date",
    "isrc",
    "codec",
    "profile",
    "placement",
    "layout_key",
    "relative_placement",
)
_IDENTITY_OPTIONAL_INTS: Final = ("bit_depth", "sample_rate")


def read_identity(path: Path) -> MediaIdentity | None:
    """Read ownership and release metadata from a supported audio file."""
    if not path.is_file() or path.suffix.lower() not in _WRITERS:
        return None
    try:
        audio = mutagen.File(path)
        if audio is None or audio.tags is None:
            return None
        if isinstance(audio, MP3):
            frame = audio.tags.get("TXXX:UYERIP")
            if not isinstance(frame, TXXX):
                return None
            raw = str(frame)
        elif isinstance(audio, MP4):
            raw = audio.tags[f"{_ITUNES}UYERIP"][0]
        else:
            raw = audio.tags["UYERIP"][0]
        values = json.loads(raw)
        if not isinstance(values, dict) or not _valid_identity_types(values):
            return None
        return MediaIdentity(
            track_id=values["track_id"],
            album_id=values["album_id"],
            release_type=AlbumType(values["release_type"]),
            release_date=date.fromisoformat(values["release_date"])
            if values["release_date"]
            else None,
            source=values["source"],
            saved_at=datetime.fromisoformat(values["saved_at"]),
            quality=Quality(values["quality"]),
            role=MediaRole(values["role"]),
            numbered=values["numbered"],
            bit_depth=values.get("bit_depth"),
            sample_rate=values.get("sample_rate"),
            isrc=values.get("isrc"),
            codec=values.get("codec"),
            profile=values.get("profile"),
            placement=values.get("placement"),
            layout_key=values.get("layout_key"),
            relative_placement=values.get("relative_placement"),
            legacy_naming=_legacy_naming(audio) if not values.get("relative_placement") else (),
        )
    except OSError, MutagenError, KeyError, IndexError, TypeError, ValueError:
        return None


def _legacy_naming(audio: mutagen.FileType) -> tuple[tuple[str, str], ...]:
    tags = audio.tags
    if tags is None:
        return ()
    names = ("title", "artist", "albumartist", "album")
    keys = (
        ("TIT2", "TPE1", "TPE2", "TALB")
        if isinstance(audio, MP3)
        else ("\xa9nam", "\xa9ART", "aART", "\xa9alb")
        if isinstance(audio, MP4)
        else ("TITLE", "ARTIST", "ALBUMARTIST", "ALBUM")
    )
    fields = []
    for name, key in zip(names, keys, strict=True):
        if value := tags.get(key):
            fields.append((name, str(value[0]) if isinstance(value, list) else str(value)))
    return tuple(fields)


def _valid_identity_types(values: dict[str, object]) -> bool:
    return (
        all(isinstance(values.get(key), str) and values[key] for key in _IDENTITY_STRINGS)
        and isinstance(values.get("numbered"), bool)
        and all(isinstance(values.get(key), str | None) for key in _IDENTITY_OPTIONAL_STRINGS)
        and all(type(values.get(key)) in (int, type(None)) for key in _IDENTITY_OPTIONAL_INTS)
    )
