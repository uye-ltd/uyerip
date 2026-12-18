import asyncio
import contextlib
import shutil
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Final, Protocol

import mutagen

from uyerip.adapters.files import remove_file
from uyerip.services.errors import MediaError, ToolMissingError
from uyerip.services.jobs import Codec, ConversionOptions

STDERR_TAIL: Final = 800

# ffmpeg encoder arguments and muxer name per target codec; the output file is `.part`.
_CODEC_ARGS: Final = {
    Codec.FLAC: ("flac", ["-c:a", "flac"]),
    Codec.ALAC: ("ipod", ["-c:a", "alac"]),
    Codec.MP3: ("mp3", ["-c:a", "libmp3lame", "-id3v2_version", "3"]),
    Codec.AAC: ("ipod", ["-c:a", "aac"]),
    Codec.OPUS: ("opus", ["-c:a", "libopus"]),
    Codec.VORBIS: ("ogg", ["-c:a", "libvorbis"]),
}
_SAMPLE_FORMATS: Final = {
    (Codec.FLAC, 16): ["-sample_fmt", "s16"],
    (Codec.FLAC, 24): ["-sample_fmt", "s32", "-bits_per_raw_sample", "24"],
    (Codec.ALAC, 16): ["-sample_fmt", "s16p"],
    (Codec.ALAC, 24): ["-sample_fmt", "s32p", "-bits_per_raw_sample", "24"],
}


class ChildProcess(Protocol):
    """The part of an asyncio subprocess that the transcoder uses."""

    @property
    def returncode(self) -> int | None:
        """Exit code, or None while running."""
        ...

    async def communicate(self) -> tuple[bytes, bytes]:
        """Wait for exit and return stdout and stderr."""
        ...

    def kill(self) -> None:
        """Kill the process."""
        ...

    async def wait(self) -> int:
        """Wait for exit."""
        ...


type Spawn = Callable[..., Awaitable[ChildProcess]]


@dataclass(frozen=True, slots=True)
class SourceFormat:
    """Sample rate and bit depth of a source file; None when unknown."""

    sample_rate: int | None = None
    bit_depth: int | None = None


def probe_source(path: Path) -> SourceFormat:
    """Read the sample rate and bit depth of an audio file with mutagen."""
    try:
        audio = mutagen.File(path)
    except mutagen.MutagenError:
        return SourceFormat()
    info = None if audio is None else audio.info
    return SourceFormat(
        sample_rate=getattr(info, "sample_rate", None),
        bit_depth=getattr(info, "bits_per_sample", None),
    )


def build_args(
    ffmpeg: str,
    src: Path,
    dest_part: Path,
    options: ConversionOptions,
    source: SourceFormat,
) -> list[str]:
    """Build the ffmpeg command; sample rate and bit depth are only ever lowered."""
    muxer, codec_args = _CODEC_ARGS[options.codec]
    args = [
        ffmpeg,
        "-nostdin",
        "-hide_banner",
        "-loglevel",
        "error",
        "-y",
        "-i",
        str(src),
        "-map",
        "0:a:0",
        "-map_metadata",
        "-1",
        "-vn",
        *codec_args,
    ]
    if not options.codec.lossless:
        args += ["-b:a", f"{options.lossy_bitrate}k"]
    args += _resampling_args(options, source)
    return [*args, "-f", muxer, str(dest_part)]


def _resampling_args(options: ConversionOptions, source: SourceFormat) -> list[str]:
    args: list[str] = []
    # libopus resamples to 48 kHz or lower on its own, so -ar is not passed for it.
    rate = options.sample_rate
    if (
        rate is not None
        and options.codec is not Codec.OPUS
        and source.sample_rate is not None
        and source.sample_rate > rate
    ):
        args += ["-ar", str(rate)]
    depth = options.bit_depth
    if depth is not None and source.bit_depth is not None and source.bit_depth > depth:
        args += _SAMPLE_FORMATS.get((options.codec, depth), [])
    return args


class FfmpegTranscoder:
    """Convert audio files with an ffmpeg subprocess."""

    def __init__(self, ffmpeg_path: str = "ffmpeg", *, spawn: Spawn | None = None) -> None:
        self._ffmpeg = ffmpeg_path
        self._spawn: Spawn = spawn or asyncio.create_subprocess_exec

    def available(self) -> bool:
        """Whether ffmpeg is on the PATH or at the configured path."""
        return shutil.which(self._ffmpeg) is not None

    async def convert(self, src: Path, dest_part: Path, options: ConversionOptions) -> None:
        """Convert `src` to `dest_part` and verify the result; `src` is never touched."""
        if not self.available():
            raise ToolMissingError(f"ffmpeg not found: {self._ffmpeg!r}")
        source = await asyncio.to_thread(probe_source, src)
        args = build_args(self._ffmpeg, src, dest_part, options, source)
        dest_part.parent.mkdir(parents=True, exist_ok=True)
        try:
            stderr, code = await self._run(args)
            if code != 0:
                raise MediaError(f"ffmpeg failed for {src.name} (exit {code}): {stderr}")
            await asyncio.to_thread(_verify, dest_part, src.name)
        except BaseException:
            remove_file(dest_part)
            raise

    async def _run(self, args: list[str]) -> tuple[str, int]:
        process = await self._spawn(
            *args,
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.DEVNULL,
            stderr=asyncio.subprocess.PIPE,
        )
        try:
            _, stderr = await process.communicate()
        except BaseException:
            with contextlib.suppress(ProcessLookupError):
                process.kill()
            await process.wait()
            raise
        text = (stderr or b"").decode("utf-8", errors="replace").strip()
        return text[-STDERR_TAIL:], process.returncode or 0


def _verify(dest_part: Path, name: str) -> None:
    if not dest_part.exists() or dest_part.stat().st_size == 0:
        raise MediaError(f"ffmpeg produced no output for {name}")
    try:
        readable = mutagen.File(dest_part) is not None
    except mutagen.MutagenError:
        readable = False
    if not readable:
        raise MediaError(f"ffmpeg output for {name} cannot be read back")
