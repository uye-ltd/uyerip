from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any, Final

from uyerip.config import Settings
from uyerip.services.errors import InvalidInputError
from uyerip.services.jobs import (
    ArtistOptions,
    ArtworkOptions,
    Codec,
    ConversionMode,
    ConversionOptions,
    DownloadOptions,
    MetadataOptions,
)
from uyerip.services.models import PlaylistLayout, Quality
from uyerip.services.naming import LayoutOptions, LayoutRule, NamingOptions, SinglesNumbering

MP3_PRESET_BITRATE: Final = 320

_DIRECT_OVERRIDES: Final = (
    "quality",
    "output_dir",
    "force",
    "playlist_layout",
    "album_as_playlist",
    "renumber",
    "dry_run",
    "match_by_title",
)


@dataclass(frozen=True, slots=True)
class OptionOverrides:
    """Per-run changes to the default options; `None` keeps the default."""

    quality: Quality | None = None
    output_dir: Path | None = None
    force: bool | None = None
    playlist_layout: PlaylistLayout | None = None
    album_as_playlist: bool | None = None
    renumber: bool | None = None
    dry_run: bool | None = None
    match_by_title: bool | None = None
    flac: bool = False
    mp3: str | None = None


def default_options(settings: Settings) -> DownloadOptions:
    """Build the download options that settings define."""
    layout = settings.layout
    legacy = bool(
        settings.naming.model_fields_set & {"album_folder", "track_file", "playlist_folder"}
        or "singles_in_album_folder" in settings.downloads.model_fields_set
    )
    return DownloadOptions(
        layout=LayoutOptions(
            not legacy or layout.track is not None or bool(layout.rules),
            layout.track,
            tuple(LayoutRule(rule.track, tuple(rule.when.items())) for rule in layout.rules),
            SinglesNumbering(layout.singles_numbering),
        ),
        quality=Quality(settings.tidal.quality),
        force=False,
        output_dir=settings.downloads.folder,
        playlist_layout=PlaylistLayout(settings.playlists.layout),
        album_as_playlist=settings.playlists.album_as_playlist,
        renumber=settings.playlists.renumber,
        dry_run=False,
        match_by_title=settings.spotify.match_by_title,
        max_concurrent=settings.downloads.max_concurrent,
        verify_existing=settings.downloads.verify_existing,
        naming=NamingOptions(
            album_folder=settings.naming.album_folder,
            track_file=settings.naming.track_file,
            playlist_folder=settings.naming.playlist_folder,
            ascii_only=settings.naming.ascii_only,
            max_name_bytes=settings.naming.max_name_bytes,
            disc_subdirectories=settings.downloads.disc_subdirectories,
            singles_in_album_folder=settings.downloads.singles_in_album_folder,
        ),
        artwork=ArtworkOptions(
            embed=settings.artwork.embed,
            embed_px=settings.artwork.embed_px,
            save=settings.artwork.save,
            save_px=settings.artwork.save_px,
            file_name=settings.artwork.file_name,
        ),
        metadata=MetadataOptions(
            embed_lyrics=settings.metadata.embed_lyrics,
            credits=settings.metadata.credits,
            replaygain=settings.metadata.replaygain,
            exclude_tags=tuple(settings.metadata.exclude_tags),
        ),
        artist=ArtistOptions(
            include_eps_singles=settings.artist.include_eps_singles,
            main_artist_only=settings.artist.main_artist_only,
            dedupe_titles=settings.artist.dedupe_titles,
        ),
    )


def _mp3_conversion(spec: str, *, keep_original: bool) -> ConversionOptions:
    encoding, _, value = spec.partition(":")
    if encoding not in {"c", "v"} or not value.isascii() or not value.isdecimal():
        raise InvalidInputError("MP3 encoding must be c:BITRATE or v:QUALITY")
    try:
        number = int(value)
    except ValueError:
        raise InvalidInputError("MP3 encoding value is too large") from None
    return ConversionOptions(
        codec=Codec.MP3,
        mode=ConversionMode.COPY if keep_original else ConversionMode.REPLACE,
        lossy_bitrate=number if encoding == "c" else MP3_PRESET_BITRATE,
        mp3_cbr=encoding == "c",
        mp3_vbr_quality=number if encoding == "v" else None,
    )


def resolve_options(
    settings: Settings, overrides: OptionOverrides | None = None
) -> DownloadOptions:
    """Apply per-run overrides to the options that settings define."""
    base = default_options(settings)
    if overrides is None:
        return base

    changes: dict[str, Any] = {
        name: value for name in _DIRECT_OVERRIDES if (value := getattr(overrides, name)) is not None
    }
    if overrides.mp3 is not None:
        changes["conversion"] = _mp3_conversion(overrides.mp3, keep_original=overrides.flac)
    if overrides.quality is not None:
        changes["strict_quality"] = True
    if overrides.flac:
        changes["quality"] = overrides.quality or Quality.LOSSLESS
        changes["require_flac"] = True
    return replace(base, **changes)
