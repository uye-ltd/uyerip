import pytest
from typer.testing import CliRunner

from uyerip.cli.app import app

runner = CliRunner()


@pytest.mark.enable_socket
def test_version_end_to_end() -> None:
    result = runner.invoke(app, ["--version"])

    assert result.exit_code == 0
    assert "uyerip" in result.output
