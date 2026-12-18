from pathlib import Path
from typing import Annotated

from typer import Option

from uyerip.services.jobs import ConversionMode
from uyerip.services.models import Quality

QualityOption = Annotated[
    Quality | None,
    Option("--quality", "-q", case_sensitive=False, help="Stream quality; the setting if omitted."),
]
OutputDirOption = Annotated[
    Path | None,
    Option("--output-dir", "-o", help="Download root; the `downloads.folder` setting if omitted."),
]
ConvertOption = Annotated[
    str | None,
    Option(
        "--convert",
        metavar="CODEC[:BITRATE]",
        help="Convert tracks with ffmpeg: FLAC, ALAC, MP3, AAC, OPUS, or VORBIS; bitrate in kbps.",
    ),
]
KeepOriginalOption = Annotated[
    bool | None,
    Option(
        "--keep-original/--replace-original",
        help="Keep the original next to the conversion, or delete it after verification.",
    ),
]
Mp3Option = Annotated[
    bool,
    Option("--mp3-320", "-m", help="Preset: an MP3 320 kbps copy; excludes --convert."),
]
DryRunOption = Annotated[
    bool,
    Option("--dry-run", help="Show the planned paths without downloading."),
]


def conversion_mode(keep_original: bool | None) -> ConversionMode | None:
    """Map the keep/replace flag pair to a conversion mode; `None` when neither is given."""
    if keep_original is None:
        return None
    return ConversionMode.COPY if keep_original else ConversionMode.REPLACE
