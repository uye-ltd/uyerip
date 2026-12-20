from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any, Final

from uyerip.config import ConversionSettings, Settings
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
from uyerip.services.naming import NamingOptions

MP3_PRESET_BITRATE: Final = 320

_DIRECT_OVERRIDES: Final = (
    "quality",
    "output_dir",
    "force",
    "use_db",
    "playlist_layout",
    "album_as_playlist",
    "renumber",
    "dry_run",
)


@dataclass(frozen=True, slots=True)
class OptionOverrides:
    """Per-run changes to the default options; `None` keeps the default.

    `convert` is `CODEC[:BITRATE]`; `mp3_preset` selects an MP3 320 copy and excludes `convert`.
    """

    quality: Quality | None = None
    output_dir: Path | None = None
    force: bool | None = None
    use_db: bool | None = None
    playlist_layout: PlaylistLayout | None = None
    album_as_playlist: bool | None = None
    renumber: bool | None = None
    convert: str | None = None
    conversion_mode: ConversionMode | None = None
    mp3_preset: bool = False
    dry_run: bool | None = None
    flac: bool = False
    mp3: str | None = None


def conversion_options(settings: ConversionSettings) -> ConversionOptions:
    """Build conversion options from the `conversion` settings, whether enabled or not."""
    return ConversionOptions(
        codec=Codec(settings.codec),
        mode=ConversionMode(settings.mode),
        lossy_bitrate=settings.lossy_bitrate,
        sample_rate=settings.sample_rate,
        bit_depth=settings.bit_depth,
        copy_suffix=settings.copy_suffix,
    )


def default_options(settings: Settings) -> DownloadOptions:
    """Build the download options that settings define."""
    return DownloadOptions(
        quality=Quality(settings.tidal.quality),
        force=False,
        use_db=settings.database.enabled,
        output_dir=settings.downloads.folder,
        playlist_layout=PlaylistLayout(settings.playlists.layout),
        album_as_playlist=settings.playlists.album_as_playlist,
        renumber=settings.playlists.renumber,
        write_m3u8=settings.playlists.write_m3u8,
        conversion=conversion_options(settings.conversion) if settings.conversion.enabled else None,
        dry_run=False,
        max_concurrent=settings.downloads.max_concurrent,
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
            write_lrc=settings.metadata.write_lrc,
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


def parse_conversion_spec(spec: str) -> tuple[Codec, int | None]:
    """Split `CODEC[:BITRATE]`; the bitrate is in kbps."""
    name, _, bitrate_text = spec.partition(":")
    try:
        codec = Codec(name.strip().upper())
    except ValueError:
        allowed = ", ".join(Codec)
        raise InvalidInputError(f"Unknown codec {name!r}; expected one of {allowed}") from None
    if not bitrate_text:
        return codec, None
    try:
        bitrate = int(bitrate_text)
    except ValueError:
        raise InvalidInputError(f"Bitrate must be a number in kbps, got {bitrate_text!r}") from None
    return codec, bitrate


def _conversion(
    settings: Settings, base: DownloadOptions, overrides: OptionOverrides
) -> ConversionOptions | None:
    if overrides.mp3_preset and overrides.convert is not None:
        raise InvalidInputError("The MP3 320 preset cannot be combined with an explicit codec")

    defaults = conversion_options(settings.conversion)
    mode = overrides.conversion_mode
    if overrides.mp3_preset:
        return replace(
            defaults,
            codec=Codec.MP3,
            lossy_bitrate=MP3_PRESET_BITRATE,
            mode=mode or ConversionMode.COPY,
        )
    if overrides.convert is not None:
        codec, bitrate = parse_conversion_spec(overrides.convert)
        return replace(
            defaults,
            codec=codec,
            lossy_bitrate=defaults.lossy_bitrate if bitrate is None else bitrate,
            mode=mode or defaults.mode,
        )
    if mode is not None:
        if base.conversion is None:
            raise InvalidInputError(
                "Keeping or replacing the original needs a conversion: "
                "pass a codec or the MP3 preset, or enable conversion in the settings"
            )
        return replace(base.conversion, mode=mode)
    return base.conversion


def _mp3_conversion(
    settings: ConversionSettings, spec: str, *, keep_original: bool
) -> ConversionOptions:
    encoding, _, value = spec.partition(":")
    if encoding not in {"c", "v"} or not value.isascii() or not value.isdecimal():
        raise InvalidInputError("MP3 encoding must be c:BITRATE or v:QUALITY")
    try:
        number = int(value)
    except ValueError:
        raise InvalidInputError("MP3 encoding value is too large") from None
    return replace(
        conversion_options(settings),
        codec=Codec.MP3,
        mode=ConversionMode.COPY if keep_original else ConversionMode.REPLACE,
        lossy_bitrate=number if encoding == "c" else MP3_PRESET_BITRATE,
        mp3_cbr=encoding == "c",
        mp3_vbr_quality=number if encoding == "v" else None,
    )


def _format_conversion(
    settings: ConversionSettings, overrides: OptionOverrides
) -> ConversionOptions | None:
    if (
        overrides.mp3_preset
        or overrides.convert is not None
        or overrides.conversion_mode is not None
    ):
        raise InvalidInputError(
            "--flac and --mp3 cannot be combined with legacy conversion options"
        )
    if overrides.mp3 is None:
        return None
    return _mp3_conversion(settings, overrides.mp3, keep_original=overrides.flac)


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
    if overrides.flac or overrides.mp3 is not None:
        changes["conversion"] = _format_conversion(settings.conversion, overrides)
    else:
        changes["conversion"] = _conversion(settings, base, overrides)
    if overrides.flac:
        changes["quality"] = overrides.quality or Quality.LOSSLESS
        changes["require_flac"] = True
    return replace(base, **changes)
