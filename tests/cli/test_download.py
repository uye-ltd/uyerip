import asyncio
import json
import os
import signal
from dataclasses import replace
from pathlib import Path

import pytest
from rich.text import Text
from typer.testing import CliRunner

from tests.cli.conftest import FakeRuntime, make_report, outcome
from uyerip.cli.app import app
from uyerip.services.errors import AuthRequiredError, PlaybackDeniedError
from uyerip.services.jobs import Codec, ConversionMode
from uyerip.services.models import ItemKind, ItemRef, OutcomeStatus, PlaylistLayout, Quality
from uyerip.services.ports import CancelToken

runner = CliRunner()

ALBUM = ItemRef(ItemKind.ALBUM, "1")


def plain(output: str) -> str:
    return Text.from_ansi(output).plain


def test_download_renders_a_summary_table(fake: FakeRuntime) -> None:
    result = runner.invoke(app, ["download", "album:1"])

    assert result.exit_code == 0
    text = plain(result.stdout)
    assert "downloaded" in text
    assert "Song [one]" in text
    assert "/music/1.flac" in text
    assert "no lyrics" in text
    assert "1 downloaded, 0 skipped, 0 failed" in text
    assert fake.last_request().refs == (ALBUM,)


def test_download_json_prints_the_report_on_stdout(fake: FakeRuntime) -> None:
    result = runner.invoke(app, ["--output-format", "json", "download", "album:1"])

    assert result.exit_code == 0
    data = json.loads(result.stdout)
    assert data["request_id"] == "rid"
    assert data["downloaded"] == 1
    assert result.stderr == ""


def test_download_partial_failure_exits_3_after_printing_the_report(fake: FakeRuntime) -> None:
    fake.report = make_report(
        outcome(),
        replace(
            outcome(OutcomeStatus.FAILED, "2", "Broken", "no stream"),
            path=Path("/music/2.flac"),
            extra_paths=(Path("/music/2.mp3"),),
        ),
        outcome(OutcomeStatus.SKIPPED, "3"),
    )

    result = runner.invoke(app, ["download", "album:1"])

    assert result.exit_code == 3
    output = plain(result.stdout)
    assert "no stream" in output
    assert "/music/2.flac" in output
    assert "/music/2.mp3" in output
    assert "1 downloaded, 1 skipped, 1 failed" in plain(result.stdout)
    assert "1 of 3 items failed" in result.stderr


def test_download_failure_in_json_mode_keeps_stdout_a_report(fake: FakeRuntime) -> None:
    fake.report = make_report(outcome(OutcomeStatus.FAILED, "2", "Broken", "no stream"))

    result = runner.invoke(app, ["-f", "json", "download", "album:1"])

    assert result.exit_code == 3
    assert json.loads(result.stdout)["failed"] == 1
    assert json.loads(result.stderr)["error"]["type"] == "DownloadIncompleteError"


def test_download_cancelled_report_exits_130(fake: FakeRuntime) -> None:
    fake.report = make_report(outcome(), cancelled=True)

    result = runner.invoke(app, ["download", "album:1"])

    assert result.exit_code == 130
    assert "(cancelled)" in plain(result.stdout)


def test_download_dry_run_shows_planned_paths(fake: FakeRuntime) -> None:
    fake.report = make_report(outcome(OutcomeStatus.PLANNED))

    result = runner.invoke(app, ["download", "album:1", "--dry-run"])

    assert result.exit_code == 0
    assert "planned" in plain(result.stdout)
    assert fake.last_options().dry_run is True


def test_download_auth_error_exits_4(fake: FakeRuntime) -> None:
    fake.error = AuthRequiredError("Not logged in")

    result = runner.invoke(app, ["download", "album:1"])

    assert result.exit_code == 4
    assert "Error: Not logged in" in result.stderr
    assert result.stdout == ""


def test_download_playback_denied_exits_9_with_one_message(fake: FakeRuntime) -> None:
    fake.error = PlaybackDeniedError("Tidal refused playback for this session's client")

    result = runner.invoke(app, ["download", "album:1"])

    assert result.exit_code == 9
    assert result.stderr.count("Tidal refused playback") == 1
    assert result.stdout == ""


def test_download_reads_piped_stdin_when_no_refs(fake: FakeRuntime) -> None:
    result = runner.invoke(app, ["download"], input="album:1\n\n# comment\ntrack:2\n")

    assert result.exit_code == 0
    assert fake.last_request().refs == (ALBUM, ItemRef(ItemKind.TRACK, "2"))


def test_download_ignores_stdin_when_refs_are_given(fake: FakeRuntime) -> None:
    result = runner.invoke(app, ["download", "album:1"], input="track:2\n")

    assert result.exit_code == 0
    assert fake.last_request().refs == (ALBUM,)


def test_download_reads_an_input_file_with_arguments(fake: FakeRuntime, tmp_path: Path) -> None:
    refs_file = tmp_path / "refs.txt"
    refs_file.write_text("# albums\ntidal.com/album/2\n", encoding="utf-8")

    result = runner.invoke(app, ["download", "album:1", "-i", str(refs_file)])

    assert result.exit_code == 0
    assert fake.last_request().refs == (ALBUM, ItemRef(ItemKind.ALBUM, "2"))


def test_download_input_dash_reads_stdin(fake: FakeRuntime) -> None:
    result = runner.invoke(app, ["download", "--input", "-"], input="album:1\n")

    assert result.exit_code == 0
    assert fake.last_request().refs == (ALBUM,)


def test_download_missing_input_file_exits_2(fake: FakeRuntime, tmp_path: Path) -> None:
    result = runner.invoke(app, ["download", "-i", str(tmp_path / "missing.txt")])

    assert result.exit_code == 2
    assert "Cannot read" in result.stderr
    assert fake.calls == []


def test_download_without_references_exits_2(fake: FakeRuntime) -> None:
    result = runner.invoke(app, ["download"], input="\n")

    assert result.exit_code == 2
    assert "No references given" in result.stderr


def test_download_invalid_reference_exits_2(fake: FakeRuntime) -> None:
    result = runner.invoke(app, ["download", "not a ref"])

    assert result.exit_code == 2
    assert "Not a Tidal or Spotify URL or reference" in result.stderr


@pytest.mark.parametrize(
    ("args", "kind"),
    [
        ([], ItemKind.TRACK),
        (["--type", "album"], ItemKind.ALBUM),
        (["--type", "ARTIST"], ItemKind.ARTIST),
    ],
)
def test_download_type_sets_the_kind_of_bare_ids(
    fake: FakeRuntime, args: list[str], kind: ItemKind
) -> None:
    result = runner.invoke(app, ["download", "77", *args])

    assert result.exit_code == 0
    assert fake.last_request().refs == (ItemRef(kind, "77"),)


def test_download_options_default_to_settings(fake: FakeRuntime, tmp_path: Path) -> None:
    result = runner.invoke(app, ["download", "album:1"])

    assert result.exit_code == 0
    options = fake.last_options()
    assert options.quality is Quality.LOSSLESS
    assert options.force is False
    assert options.conversion is None
    assert options.playlist_layout is PlaylistLayout.FOLDER


def test_download_maps_every_option(fake: FakeRuntime, tmp_path: Path) -> None:
    args = [
        "download",
        "album:1",
        "-q",
        "high",
        "-o",
        str(tmp_path),
        "--force",
        "--playlist-layout",
        "library",
        "--original-album",
        "--no-renumber",
        "--mp3",
        "c:192",
    ]

    result = runner.invoke(app, args)

    assert result.exit_code == 0
    options = fake.last_options()
    assert options.quality is Quality.HIGH
    assert options.output_dir == tmp_path
    assert options.force
    assert options.strict_quality
    assert options.playlist_layout is PlaylistLayout.LIBRARY
    assert (options.album_as_playlist, options.renumber) == (False, False)
    assert options.conversion is not None
    assert (options.conversion.codec, options.conversion.lossy_bitrate) == (Codec.MP3, 192)
    assert options.conversion.mode is ConversionMode.REPLACE


def test_download_positive_toggles(fake: FakeRuntime) -> None:
    result = runner.invoke(
        app, ["download", "album:1", "--playlist-as-album", "--renumber", "--flac", "--mp3"]
    )

    assert result.exit_code == 0
    options = fake.last_options()
    assert (options.album_as_playlist, options.renumber) == (True, True)
    assert options.conversion is not None
    assert options.conversion.mode is ConversionMode.COPY


@pytest.mark.parametrize(
    ("flags", "keep_flac", "bitrate", "vbr"),
    [
        (["--flac"], True, None, None),
        (["--mp3"], False, 320, None),
        (["--flac", "--mp3"], True, 320, None),
        (["--mp3", "c:256"], False, 256, None),
        (["--mp3=c:256"], False, 256, None),
        (["--mp3", "v:2"], False, 320, 2),
        (["--mp3=v:0", "--flac"], True, 320, 0),
    ],
)
def test_audio_outputs(
    fake: FakeRuntime, flags: list[str], keep_flac: bool, bitrate: int | None, vbr: int | None
) -> None:
    result = runner.invoke(app, ["download", *flags, "album:1"])

    assert result.exit_code == 0, result.output
    options = fake.last_options()
    assert options.require_flac is keep_flac
    if bitrate is None:
        assert options.conversion is None
    else:
        assert options.conversion is not None
        assert options.conversion.codec is Codec.MP3
        assert options.conversion.lossy_bitrate == bitrate
        assert options.conversion.mp3_vbr_quality == vbr
        assert options.conversion.mp3_cbr is (vbr is None)
        assert options.conversion.mode is (
            ConversionMode.COPY if keep_flac else ConversionMode.REPLACE
        )


@pytest.mark.parametrize(
    ("flags", "message"),
    [
        (["--mp3=c:257"], "Unsupported MP3 CBR bitrate"),
        (["--mp3", "c:0"], "lossy_bitrate must be positive"),
        (["--mp3", "v:10"], "MP3 VBR quality must be between 0 and 9"),
        (["--mp3", "v:no"], "MP3 encoding must be"),
        (["--mp3=v:"], "MP3 encoding must be"),
        (["--flac", "-q", "HIGH"], "FLAC requires lossless stream quality"),
    ],
)
def test_invalid_audio_outputs(fake: FakeRuntime, flags: list[str], message: str) -> None:
    result = runner.invoke(app, ["download", "album:1", *flags])

    assert result.exit_code == 2
    assert message in plain(result.stderr)
    assert fake.calls == []


def test_mp3_spelling_in_option_value(fake: FakeRuntime) -> None:
    result = runner.invoke(app, ["download", "album:1", "-o", "--mp3"])

    assert result.exit_code == 0
    assert fake.last_options().output_dir == Path("--mp3")
    assert fake.last_options().conversion is None


@pytest.mark.parametrize(
    "flag", ["--convert", "--keep-original", "--replace-original", "-m", "--mp3-320", "--no-db"]
)
def test_download_rejects_removed_option(fake: FakeRuntime, flag: str) -> None:
    result = runner.invoke(app, ["download", "album:1", flag])

    assert result.exit_code == 2
    assert "No such option" in plain(result.stderr)
    assert fake.calls == []


def test_download_rejects_unknown_quality(fake: FakeRuntime) -> None:
    result = runner.invoke(app, ["download", "album:1", "-q", "ultra"])

    assert result.exit_code == 2


def test_download_help_lists_options() -> None:
    result = runner.invoke(app, ["download", "--help"])

    text = plain(result.output)
    for option in ("--input", "--quality", "--output-dir", "--mp3", "--flac", "--dry-run"):
        assert option in text


async def interrupt_once(cancel: CancelToken) -> None:
    os.kill(os.getpid(), signal.SIGINT)
    await asyncio.wait_for(cancel.wait(), timeout=5)


async def interrupt_twice(cancel: CancelToken) -> None:
    os.kill(os.getpid(), signal.SIGINT)
    await asyncio.wait_for(cancel.wait(), timeout=5)
    os.kill(os.getpid(), signal.SIGINT)
    await asyncio.sleep(10)


def test_first_ctrl_c_cancels_gracefully_and_prints_the_partial_report(
    fake: FakeRuntime,
) -> None:
    fake.report = make_report(outcome(), cancelled=True)
    fake.on_execute = interrupt_once

    result = runner.invoke(app, ["download", "album:1"])

    assert result.exit_code == 130
    assert "(cancelled)" in plain(result.stdout)


def test_second_ctrl_c_cancels_the_task_at_once(fake: FakeRuntime) -> None:
    fake.on_execute = interrupt_twice

    result = runner.invoke(app, ["download", "album:1"])

    assert result.exit_code == 130
    assert "Error: Cancelled" in result.stderr
    assert result.stdout == ""


def test_keyboard_interrupt_without_signal_support_exits_130(
    fake: FakeRuntime, monkeypatch: pytest.MonkeyPatch
) -> None:
    def no_signals(*_: object) -> None:
        raise NotImplementedError

    async def raise_interrupt(cancel: CancelToken) -> None:
        raise KeyboardInterrupt

    monkeypatch.setattr("asyncio.unix_events._UnixSelectorEventLoop.add_signal_handler", no_signals)
    fake.on_execute = raise_interrupt

    result = runner.invoke(app, ["download", "album:1"])

    assert result.exit_code == 130
    assert "Error: Cancelled" in result.stderr


@pytest.mark.parametrize(
    ("flags", "expected"),
    [([], False), (["--match-by-title"], True), (["--no-match-by-title"], False)],
)
def test_download_match_by_title(fake: FakeRuntime, flags: list[str], *, expected: bool) -> None:
    ref = "https://open.spotify.com/track/T000000000000000000001"

    result = runner.invoke(app, ["download", ref, *flags])

    assert result.exit_code == 0
    assert fake.last_options().match_by_title is expected
    assert str(fake.last_request().refs[0]) == "spotify:track:T000000000000000000001"
