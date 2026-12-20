from pathlib import Path
from typing import Annotated, Any

from typer import Option
from typer.core import TyperCommand, TyperOption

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
FlacOutputOption = Annotated[
    bool,
    Option("--flac", help="Require a lossless stream and keep the FLAC."),
]
Mp3OutputOption = Annotated[
    str | None,
    Option(
        "--mp3",
        metavar="[c:BITRATE|v:QUALITY]",
        help="Save MP3 at 320 kbps CBR by default. Add --flac to keep both files.",
    ),
]
DryRunOption = Annotated[
    bool,
    Option("--dry-run", help="Show the planned paths without downloading."),
]


class AudioOutputCommand(TyperCommand):
    """Supply the default MP3 encoding before Typer parses option values."""

    # Typer's parser accepts its private vendored Click context.
    def parse_args(self, ctx: Any, args: list[str]) -> list[str]:  # noqa: ANN401
        """Normalize bare --mp3 while preserving option values and references."""
        value_options = {
            alias
            for param in self.params
            if isinstance(param, TyperOption) and not param.is_flag and not param.count
            for alias in param.opts
        }
        normalized: list[str] = []
        index = 0
        while index < len(args):
            arg = args[index]
            index += 1
            if arg == "--":
                normalized.extend(args[index - 1 :])
                break
            if arg == "--mp3":
                if index < len(args) and args[index].startswith(("c:", "v:")):
                    normalized.append(f"--mp3={args[index]}")
                    index += 1
                else:
                    normalized.append("--mp3=c:320")
                continue
            normalized.append(arg)
            if index < len(args) and _takes_next_value(arg, value_options):
                normalized.append(args[index])
                index += 1
        return super().parse_args(ctx, normalized)


def _takes_next_value(arg: str, value_options: set[str]) -> bool:
    if arg.startswith("--"):
        return arg in value_options
    if arg.startswith("-"):
        # A value-taking short option consumes the remainder of its cluster, if present.
        return next(
            (
                index == len(arg) - 1
                for index, char in enumerate(arg[1:], 1)
                if f"-{char}" in value_options
            ),
            False,
        )
    return False


def conversion_mode(keep_original: bool | None) -> ConversionMode | None:
    """Map the keep/replace flag pair to a conversion mode; `None` when neither is given."""
    if keep_original is None:
        return None
    return ConversionMode.COPY if keep_original else ConversionMode.REPLACE
