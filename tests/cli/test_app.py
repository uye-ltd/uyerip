import logging
import subprocess

import pytest
from typer.testing import CliRunner

from uyerip.cli.app import app

runner = CliRunner()


def test_version_output_contains_app_name() -> None:
    result = runner.invoke(app, ["--version"])
    assert result.exit_code == 0
    assert "uyerip" in result.output


@pytest.mark.parametrize("flag", ["--authors", "-A"])
def test_authors_flag_shows_author_name(flag: str) -> None:
    result = runner.invoke(app, [flag])
    assert result.exit_code == 0
    assert "Igor Lashkov" in result.output


def test_help_lists_completion_group() -> None:
    result = runner.invoke(app, ["--help"])
    assert result.exit_code == 0
    assert "completion" in result.output


def test_output_format_invalid_value_fails() -> None:
    result = runner.invoke(app, ["--output-format", "xml", "completion", "show"])
    assert result.exit_code != 0


@pytest.mark.parametrize("flag", ["--verbose", "-V"])
def test_verbose_flag_enables_debug_logging(monkeypatch: pytest.MonkeyPatch, flag: str) -> None:
    monkeypatch.setattr(subprocess, "run", lambda cmd, **_: subprocess.CompletedProcess(cmd, 0))

    result = runner.invoke(app, [flag, "completion", "show"])

    assert result.exit_code == 0
    assert logging.getLogger().level == logging.DEBUG
