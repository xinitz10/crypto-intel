from pathlib import Path

from typer.testing import CliRunner

from crypto_intel.interfaces.cli import app


def test_config_check(base_config_path: Path) -> None:
    result = CliRunner().invoke(app, ["config", "check", "--path", str(base_config_path)])
    assert result.exit_code == 0, result.output
    assert "config_hash" in result.output
