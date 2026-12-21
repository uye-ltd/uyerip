import asyncio
import contextlib
import math
import shutil
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from functools import cached_property
from pathlib import Path
from typing import Final, Protocol

import mutagen

from uyerip.adapters.files import remove_file
from uyerip.services.errors import MediaError, ToolMissingError
from uyerip.services.jobs import Codec, ConversionOptions

STDERR_TAIL: Final = 800
_MPEG1_MIN_RATE: Final = 32000
_MPEG2_MIN_RATE: Final = 16000
_MPEG2_MAX_RATE: Final = 24000
_MPEG2_MAX_BITRATE: Final = 160
_MPEG2_ONLY_BITRATE: Final = 144
_MPEG25_MAX_BITRATE: Final = 64
_MPEG1_MIN_BITRATE: Final = 32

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
    """Build the ffmpeg command for the requested audio format."""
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
    if options.mp3_vbr_quality is not None:
        args += ["-q:a", str(options.mp3_vbr_quality)]
    elif not options.codec.lossless:
        args += ["-b:a", f"{options.lossy_bitrate}k"]
    args += _resampling_args(options, source)
    return [*args, "-f", muxer, str(dest_part)]


def _resampling_args(options: ConversionOptions, source: SourceFormat) -> list[str]:
    args: list[str] = []
    # libopus resamples to 48 kHz or lower on its own, so -ar is not passed for it.
    rate = options.sample_rate
    if source.sample_rate is None or rate is None or source.sample_rate <= rate:
        rate = None
    if options.mp3_cbr:
        rate = _mp3_cbr_sample_rate(rate or source.sample_rate, options.lossy_bitrate)
    if rate is not None and options.codec is not Codec.OPUS and rate != source.sample_rate:
        args += ["-ar", str(rate)]
    depth = options.bit_depth
    if depth is not None and source.bit_depth is not None and source.bit_depth > depth:
        args += _SAMPLE_FORMATS.get((options.codec, depth), [])
    return args


def _mp3_cbr_sample_rate(rate: int | None, bitrate: int) -> int | None:
    # LAME can lower the bitrate when the sample rate selects another MPEG version.
    if bitrate > _MPEG2_MAX_BITRATE:
        return max(rate or _MPEG1_MIN_RATE, _MPEG1_MIN_RATE)
    if bitrate == _MPEG2_ONLY_BITRATE or bitrate < _MPEG1_MIN_BITRATE:
        return (
            _MPEG2_MAX_RATE
            if rate is None or rate > _MPEG2_MAX_RATE
            else max(rate, _MPEG2_MIN_RATE)
        )
    if bitrate > _MPEG25_MAX_BITRATE and (rate is None or rate < _MPEG2_MIN_RATE):
        return _MPEG2_MIN_RATE
    return rate


class FfmpegTranscoder:
    """Convert audio files with an ffmpeg subprocess."""

    def __init__(self, ffmpeg_path: str = "ffmpeg", *, spawn: Spawn | None = None) -> None:
        self._ffmpeg = ffmpeg_path
        self._spawn: Spawn = spawn or asyncio.create_subprocess_exec

    def available(self) -> bool:
        """Whether ffmpeg is on the PATH or at the configured path."""
        return self._executable is not None

    @cached_property
    def _executable(self) -> str | None:
        return shutil.which(self._ffmpeg)

    async def convert(self, src: Path, dest_part: Path, options: ConversionOptions) -> None:
        """Convert `src` to `dest_part` and verify the result; `src` is never touched."""
        executable = self._executable
        if executable is None:
            raise ToolMissingError(f"ffmpeg not found: {self._ffmpeg!r}")
        source = await asyncio.to_thread(probe_source, src)
        args = build_args(executable, src, dest_part, options, source)
        dest_part.parent.mkdir(parents=True, exist_ok=True)
        try:
            _, stderr, code = await self._run(args)
            if code != 0:
                raise MediaError(f"ffmpeg failed for {src.name} (exit {code}): {stderr}")
            bitrate = options.lossy_bitrate if options.mp3_cbr else None
            await asyncio.to_thread(_verify, dest_part, src.name, bitrate)
        except BaseException:
            remove_file(dest_part)
            raise

    async def verify(self, path: Path, expected_duration: float | None = None) -> None:
        """Decode the entire audio stream and check its duration when known."""
        executable = self._executable
        if executable is None:
            raise ToolMissingError(f"ffmpeg not found: {self._ffmpeg!r}")
        args = [
            executable,
            "-nostdin",
            "-hide_banner",
            "-loglevel",
            "error",
            "-xerror",
            "-err_detect",
            "explode",
            "-i",
            str(path),
            "-map",
            "0:a:0",
            # Count decoded samples independent of gaps in container timestamps.
            "-af",
            "asetpts=N/SR/TB",
            "-progress",
            "pipe:1",
            "-nostats",
            "-f",
            "null",
            "-",
        ]
        stdout, stderr, code = await self._run(args, capture_stdout=True)
        if code != 0 or stderr:
            raise MediaError(f"ffmpeg verification failed for {path.name} (exit {code}): {stderr}")
        duration = _decoded_duration(stdout)
        if duration <= 0:
            raise MediaError(f"No decoded audio in {path.name}")
        if expected_duration is None:
            return
        if not math.isfinite(expected_duration) or expected_duration < 0:
            raise MediaError(f"Invalid expected duration for {path.name}: {expected_duration}")
        tolerance = min(1.0, expected_duration * 0.1)
        if duration + tolerance < expected_duration:
            raise MediaError(
                f"Decoded audio in {path.name} is too short "
                f"({duration:.2f}s; expected {expected_duration:.2f}s)"
            )

    async def _run(
        self, args: list[str], *, capture_stdout: bool = False
    ) -> tuple[bytes, str, int]:
        process = await self._spawn(
            *args,
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE if capture_stdout else asyncio.subprocess.DEVNULL,
            stderr=asyncio.subprocess.PIPE,
        )
        try:
            stdout, stderr = await process.communicate()
        except BaseException:
            with contextlib.suppress(ProcessLookupError):
                process.kill()
            await process.wait()
            raise
        text = (stderr or b"").decode("utf-8", errors="replace").strip()
        return stdout or b"", text[-STDERR_TAIL:], process.returncode or 0


def _decoded_duration(progress: bytes) -> float:
    for line in reversed(progress.splitlines()):
        key, _, value = line.partition(b"=")
        if key == b"out_time_us" and value.isdigit():
            return int(value) / 1_000_000
    return 0.0


def _verify(dest_part: Path, name: str, mp3_bitrate: int | None) -> None:
    if not dest_part.exists() or dest_part.stat().st_size == 0:
        raise MediaError(f"ffmpeg produced no output for {name}")
    try:
        audio = mutagen.File(dest_part)
    except mutagen.MutagenError:
        audio = None
    if audio is None:
        raise MediaError(f"ffmpeg output for {name} cannot be read back")
    if mp3_bitrate is not None and getattr(audio.info, "bitrate", None) != mp3_bitrate * 1000:
        raise MediaError(f"ffmpeg output for {name} does not match {mp3_bitrate} kbps CBR")
