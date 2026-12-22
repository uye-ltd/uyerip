import asyncio
import shutil
import subprocess
from pathlib import Path

import mutagen
import pytest

from uyerip.adapters.ffmpeg import FfmpegTranscoder, SourceFormat, build_args, probe_source
from uyerip.services.errors import MediaError, ToolMissingError
from uyerip.services.jobs import Codec, ConversionOptions

requires_ffmpeg = pytest.mark.skipif(
    shutil.which("ffmpeg") is None, reason="ffmpeg is not installed; real conversion is skipped"
)

AUDIO_FIXTURES = Path(__file__).resolve().parents[1] / "fixtures" / "audio"
SRC = Path("/in/a.flac")
DEST = Path("/out/a.mp3.part")


def args_for(
    codec: Codec,
    source: SourceFormat | None = None,
    *,
    lossy_bitrate: int = 320,
    sample_rate: int | None = None,
    bit_depth: int | None = None,
) -> list[str]:
    options = ConversionOptions(
        codec=codec, lossy_bitrate=lossy_bitrate, sample_rate=sample_rate, bit_depth=bit_depth
    )
    return build_args("ffmpeg", SRC, DEST, options, source or SourceFormat())


@pytest.mark.parametrize(
    ("codec", "expected", "muxer"),
    [
        (Codec.FLAC, ["-c:a", "flac"], "flac"),
        (Codec.ALAC, ["-c:a", "alac"], "ipod"),
        (Codec.MP3, ["-c:a", "libmp3lame", "-id3v2_version", "3", "-b:a", "256k"], "mp3"),
        (Codec.AAC, ["-c:a", "aac", "-b:a", "256k"], "ipod"),
        (Codec.OPUS, ["-c:a", "libopus", "-b:a", "256k"], "opus"),
        (Codec.VORBIS, ["-c:a", "libvorbis", "-b:a", "256k"], "ogg"),
    ],
)
def test_codec_arguments(codec: Codec, expected: list[str], muxer: str) -> None:
    args = args_for(codec, lossy_bitrate=256)

    assert args[:3] == ["ffmpeg", "-nostdin", "-hide_banner"]
    assert args[args.index("-i") + 1] == str(SRC)
    assert "-map_metadata" in args
    assert "-vn" in args
    assert args[args.index("-c:a") : args.index("-c:a") + len(expected)] == expected
    assert args[-3:] == ["-f", muxer, str(DEST)]


def test_mp3_vbr_uses_quality_without_bitrate() -> None:
    options = ConversionOptions(mp3_vbr_quality=2)

    args = build_args("ffmpeg", SRC, DEST, options, SourceFormat())

    assert args[args.index("-q:a") + 1] == "2"
    assert "-b:a" not in args


def test_resampling_only_lowers_rate_and_depth() -> None:
    high = SourceFormat(sample_rate=96000, bit_depth=24)
    low = SourceFormat(sample_rate=44100, bit_depth=16)

    assert args_for(Codec.FLAC, high, sample_rate=48000, bit_depth=16)[-7:-3] == [
        "-ar",
        "48000",
        "-sample_fmt",
        "s16",
    ]
    assert "-ar" not in args_for(Codec.FLAC, low, sample_rate=48000)
    assert "-sample_fmt" not in args_for(Codec.FLAC, low, bit_depth=24)
    assert "-ar" not in args_for(Codec.FLAC, SourceFormat(), sample_rate=48000)
    assert "-ar" not in args_for(Codec.OPUS, high, sample_rate=48000)


@pytest.mark.parametrize(
    ("bitrate", "source_rate", "target_rate", "expected"),
    [
        # MPEG-2 only bitrates are clamped to 16-24 kHz.
        (8, 44100, None, "24000"),
        (8, None, None, "24000"),
        (144, 96000, None, "24000"),
        (24, 8000, None, "16000"),
        (144, 22050, None, None),
        # MPEG-2.5 bitrates keep low rates.
        (32, 8000, None, None),
        (64, 12000, None, None),
        (64, None, None, None),
        (64, 44100, 11025, "11025"),
        # Above 64 kbps the rate is at least the MPEG-2 minimum.
        (80, 12000, None, "16000"),
        (128, None, None, "16000"),
        (160, 44100, 11025, "16000"),
        (160, 44100, None, None),
    ],
)
def test_mp3_cbr_sample_rate_below_mpeg1(
    bitrate: int, source_rate: int | None, target_rate: int | None, expected: str | None
) -> None:
    options = ConversionOptions(lossy_bitrate=bitrate, sample_rate=target_rate, mp3_cbr=True)

    args = build_args("ffmpeg", SRC, DEST, options, SourceFormat(sample_rate=source_rate))

    assert (args[args.index("-ar") + 1] if "-ar" in args else None) == expected


@pytest.mark.parametrize(
    ("codec", "depth", "expected"),
    [
        (Codec.FLAC, 24, ["-sample_fmt", "s32", "-bits_per_raw_sample", "24"]),
        (Codec.ALAC, 16, ["-sample_fmt", "s16p"]),
        (Codec.ALAC, 24, ["-sample_fmt", "s32p", "-bits_per_raw_sample", "24"]),
        (Codec.MP3, 16, []),
    ],
)
def test_bit_depth_arguments(codec: Codec, depth: int, expected: list[str]) -> None:
    source = SourceFormat(sample_rate=96000, bit_depth=32)

    args = args_for(codec, source, bit_depth=depth)

    joined = " ".join(args)
    assert (" ".join(expected) in joined) if expected else "-sample_fmt" not in joined


def test_probe_source_reads_sample_rate_and_depth() -> None:
    assert probe_source(AUDIO_FIXTURES / "silence.flac") == SourceFormat(8000, 16)
    assert probe_source(AUDIO_FIXTURES / "silence.mp3").bit_depth is None
    assert probe_source(AUDIO_FIXTURES / "missing.flac") == SourceFormat()


def test_probe_source_of_unrecognized_file(tmp_path: Path) -> None:
    path = tmp_path / "x.flac"
    path.write_bytes(b"junk")

    assert probe_source(path) == SourceFormat()


def test_available_uses_path_lookup(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    program = tmp_path / "fake-ffmpeg"
    program.write_text("#!/bin/sh\n")
    program.chmod(0o755)

    assert FfmpegTranscoder(str(program)).available()
    assert not FfmpegTranscoder(str(tmp_path / "nope")).available()


def test_available_caches_first_lookup(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[str] = []
    program = str(tmp_path / "fake-ffmpeg")
    missing = str(tmp_path / "missing")

    def lookup(path: str) -> str | None:
        calls.append(path)
        return program if path == program else None

    monkeypatch.setattr(shutil, "which", lookup)
    available = FfmpegTranscoder(program)
    unavailable = FfmpegTranscoder(missing)
    assert not calls

    for _ in range(2):
        assert available.available()
        assert not unavailable.available()
    assert calls == [program, missing]


class FakeProcess:
    def __init__(
        self, *, code: int = 0, stdout: bytes = b"", stderr: bytes = b"", hang: bool = False
    ) -> None:
        self.returncode: int | None = code
        self._stdout = stdout
        self._stderr = stderr
        self._hang = hang
        self.killed = False
        self.waited = False
        self.started = asyncio.Event()

    async def communicate(self) -> tuple[bytes, bytes]:
        self.started.set()
        if self._hang:
            await asyncio.sleep(30)
        return self._stdout, self._stderr

    def kill(self) -> None:
        self.killed = True

    async def wait(self) -> int:
        self.waited = True
        return 0


class Spawner:
    def __init__(self, process: FakeProcess, *, output: Path | None = None) -> None:
        self.process = process
        self.output = output
        self.calls: list[tuple[str, ...]] = []

    async def __call__(self, *args: str, **kwargs: object) -> FakeProcess:
        self.calls.append(args)
        if self.output is not None:
            shutil.copyfile(self.output, args[-1])
        return self.process


@pytest.fixture
def fake_ffmpeg(tmp_path: Path) -> str:
    program = tmp_path / "ffmpeg"
    program.write_text("#!/bin/sh\n")
    program.chmod(0o755)
    return str(program)


async def test_convert_success_with_mocked_process(tmp_path: Path, fake_ffmpeg: str) -> None:
    src, dest = tmp_path / "a.flac", tmp_path / "a.mp3.part"
    shutil.copyfile(AUDIO_FIXTURES / "silence.flac", src)
    spawner = Spawner(FakeProcess(), output=AUDIO_FIXTURES / "silence.mp3")

    await FfmpegTranscoder(fake_ffmpeg, spawn=spawner).convert(src, dest, ConversionOptions())

    assert dest.stat().st_size > 0
    assert src.exists()
    assert spawner.calls[0][0] == fake_ffmpeg
    assert spawner.calls[0][-1] == str(dest)


async def test_convert_rejects_silently_changed_cbr(tmp_path: Path, fake_ffmpeg: str) -> None:
    src, dest = AUDIO_FIXTURES / "silence.flac", tmp_path / "a.mp3.part"
    spawner = Spawner(FakeProcess(), output=AUDIO_FIXTURES / "silence.mp3")

    with pytest.raises(MediaError, match="does not match 320 kbps CBR"):
        await FfmpegTranscoder(fake_ffmpeg, spawn=spawner).convert(
            src, dest, ConversionOptions(mp3_cbr=True)
        )

    assert not dest.exists()


async def test_convert_reports_exit_code_and_stderr_tail(tmp_path: Path, fake_ffmpeg: str) -> None:
    src, dest = tmp_path / "a.flac", tmp_path / "a.part"
    src.write_bytes(b"x")
    dest.write_bytes(b"partial")
    spawner = Spawner(FakeProcess(code=1, stderr=b"x" * 5000 + b"bad codec"))

    with pytest.raises(MediaError, match=r"exit 1.*bad codec") as caught:
        await FfmpegTranscoder(fake_ffmpeg, spawn=spawner).convert(src, dest, ConversionOptions())

    assert len(str(caught.value)) < 1000
    assert not dest.exists()
    assert src.exists()


async def test_convert_rejects_missing_or_empty_output(tmp_path: Path, fake_ffmpeg: str) -> None:
    src, dest = tmp_path / "a.flac", tmp_path / "a.part"
    src.write_bytes(b"x")
    transcoder = FfmpegTranscoder(fake_ffmpeg, spawn=Spawner(FakeProcess()))

    with pytest.raises(MediaError, match="no output"):
        await transcoder.convert(src, dest, ConversionOptions())

    empty = tmp_path / "empty"
    empty.write_bytes(b"")
    transcoder = FfmpegTranscoder(fake_ffmpeg, spawn=Spawner(FakeProcess(), output=empty))
    with pytest.raises(MediaError, match="no output"):
        await transcoder.convert(src, dest, ConversionOptions())
    assert not dest.exists()


async def test_convert_rejects_unreadable_output(tmp_path: Path, fake_ffmpeg: str) -> None:
    src, dest = tmp_path / "a.flac", tmp_path / "a.part"
    src.write_bytes(b"x")
    garbage = tmp_path / "garbage"
    garbage.write_bytes(b"\x00" * 64)
    transcoder = FfmpegTranscoder(fake_ffmpeg, spawn=Spawner(FakeProcess(), output=garbage))

    with pytest.raises(MediaError, match="cannot be read"):
        await transcoder.convert(src, dest, ConversionOptions())

    assert not dest.exists()


async def test_convert_unreadable_output_when_mutagen_raises(
    tmp_path: Path, fake_ffmpeg: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    src, dest = tmp_path / "a.flac", tmp_path / "a.part"
    src.write_bytes(b"x")

    def broken(path: Path) -> None:
        raise mutagen.MutagenError("bad")

    monkeypatch.setattr("uyerip.adapters.ffmpeg.mutagen.File", broken)
    transcoder = FfmpegTranscoder(
        fake_ffmpeg, spawn=Spawner(FakeProcess(), output=AUDIO_FIXTURES / "silence.mp3")
    )

    with pytest.raises(MediaError, match="cannot be read"):
        await transcoder.convert(src, dest, ConversionOptions())


async def test_missing_ffmpeg_raises_tool_missing(tmp_path: Path) -> None:
    with pytest.raises(ToolMissingError, match="ffmpeg"):
        await FfmpegTranscoder(str(tmp_path / "nope")).convert(
            tmp_path / "a.flac", tmp_path / "a.part", ConversionOptions()
        )


async def test_cancellation_kills_process_and_removes_part(
    tmp_path: Path, fake_ffmpeg: str
) -> None:
    src, dest = tmp_path / "a.flac", tmp_path / "a.part"
    src.write_bytes(b"x")
    process = FakeProcess(hang=True)
    spawner = Spawner(process)
    task = asyncio.create_task(
        FfmpegTranscoder(fake_ffmpeg, spawn=spawner).convert(src, dest, ConversionOptions())
    )
    await process.started.wait()
    dest.write_bytes(b"partial")

    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task

    assert process.killed
    assert process.waited
    assert not dest.exists()
    assert src.exists()


async def test_kill_tolerates_exited_process(tmp_path: Path, fake_ffmpeg: str) -> None:
    class Gone(FakeProcess):
        def kill(self) -> None:
            raise ProcessLookupError

    src = tmp_path / "a.flac"
    src.write_bytes(b"x")
    process = Gone(hang=True)
    task = asyncio.create_task(
        FfmpegTranscoder(fake_ffmpeg, spawn=Spawner(process)).convert(
            src, tmp_path / "a.part", ConversionOptions()
        )
    )
    await process.started.wait()

    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task

    assert process.waited


@requires_ffmpeg
@pytest.mark.parametrize(
    ("codec", "suffix"),
    [
        (Codec.FLAC, "flac"),
        (Codec.ALAC, "m4a"),
        (Codec.MP3, "mp3"),
        (Codec.AAC, "m4a"),
        (Codec.OPUS, "opus"),
    ],
)
async def test_real_conversion(tmp_path: Path, codec: Codec, suffix: str) -> None:
    src, dest = tmp_path / "in.flac", tmp_path / f"out.{suffix}.part"
    shutil.copyfile(AUDIO_FIXTURES / "silence.flac", src)
    transcoder = FfmpegTranscoder()
    if codec is Codec.MP3 and "libmp3lame" not in _encoders():
        pytest.skip("ffmpeg lacks libmp3lame")
    if codec is Codec.OPUS and "libopus" not in _encoders():
        pytest.skip("ffmpeg lacks libopus")

    await transcoder.convert(src, dest, ConversionOptions(codec=codec, lossy_bitrate=64))

    assert dest.stat().st_size > 0
    assert mutagen.File(dest) is not None
    assert src.read_bytes() == (AUDIO_FIXTURES / "silence.flac").read_bytes()


@requires_ffmpeg
@pytest.mark.parametrize("bitrate", [256, 320])
async def test_real_cbr_delivers_requested_bitrate_from_low_rate_source(
    tmp_path: Path, bitrate: int
) -> None:
    if "libmp3lame" not in _encoders():
        pytest.skip("ffmpeg lacks libmp3lame")
    src, dest = AUDIO_FIXTURES / "silence.flac", tmp_path / "out.mp3"
    options = ConversionOptions(lossy_bitrate=bitrate, mp3_cbr=True)

    await FfmpegTranscoder().convert(src, dest, options)

    audio = mutagen.File(dest)
    assert audio is not None
    assert audio.info.bitrate == bitrate * 1000


@requires_ffmpeg
async def test_real_conversion_failure_cleans_up(tmp_path: Path) -> None:
    src, dest = tmp_path / "in.flac", tmp_path / "out.part"
    src.write_bytes(b"not audio")

    with pytest.raises(MediaError, match="ffmpeg failed"):
        await FfmpegTranscoder().convert(src, dest, ConversionOptions(codec=Codec.FLAC))

    assert not dest.exists()


def _encoders() -> str:
    program = shutil.which("ffmpeg") or "ffmpeg"
    result = subprocess.run(  # noqa: S603  # Fixed arguments.
        [program, "-hide_banner", "-encoders"], capture_output=True, text=True, check=False
    )
    return result.stdout


@pytest.mark.parametrize(
    ("process", "expected", "error"),
    [
        (FakeProcess(code=1, stderr=b"bad frame"), None, "bad frame"),
        (FakeProcess(stderr=b"bad packet"), None, "bad packet"),
        (FakeProcess(stdout=b"out_time_us=N/A"), None, "No decoded audio"),
        (FakeProcess(stdout=b"out_time_us=3000000"), 5.0, "too short"),
        (FakeProcess(stdout=b"out_time_us=3000000"), float("nan"), "Invalid expected duration"),
    ],
)
async def test_verify_rejects_bad_audio(
    fake_ffmpeg: str,
    process: FakeProcess,
    expected: float | None,
    error: str,
) -> None:
    with pytest.raises(MediaError, match=error):
        await FfmpegTranscoder(fake_ffmpeg, spawn=Spawner(process)).verify(SRC, expected)


async def test_verify_checks_decoded_duration(fake_ffmpeg: str) -> None:
    process = FakeProcess(stdout=b"out_time_us=2000000\nprogress=continue\nout_time_us=4500000")
    spawner = Spawner(process)

    await FfmpegTranscoder(fake_ffmpeg, spawn=spawner).verify(SRC, 5.0)

    assert "-xerror" in spawner.calls[0]
    assert spawner.calls[0][-3:] == ("-f", "null", "-")


async def test_verify_accepts_any_duration_without_an_expectation(fake_ffmpeg: str) -> None:
    spawner = Spawner(FakeProcess(stdout=b"out_time_us=1"))

    await FfmpegTranscoder(fake_ffmpeg, spawn=spawner).verify(SRC)

    assert len(spawner.calls) == 1


async def test_verify_requires_ffmpeg(tmp_path: Path) -> None:
    with pytest.raises(ToolMissingError):
        await FfmpegTranscoder(str(tmp_path / "missing")).verify(SRC)


@requires_ffmpeg
async def test_verify_real_audio() -> None:
    await FfmpegTranscoder().verify(AUDIO_FIXTURES / "silence.flac", 0.1)
