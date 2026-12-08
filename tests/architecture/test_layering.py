"""Architecture guards: layering contracts and the wall-clock ban."""

import shutil
import subprocess
import sys
from pathlib import Path

import pytest


def _tool(name: str) -> str:
    path = Path(sys.executable).parent / name
    found = str(path) if path.exists() else shutil.which(name)
    if found is None:
        pytest.skip(f"{name} not installed")
    return found


def test_import_contracts_hold(repo_root: Path) -> None:
    result = subprocess.run(
        [_tool("lint-imports")], cwd=repo_root, capture_output=True, text=True, check=False
    )
    assert result.returncode == 0, result.stdout + result.stderr


def test_import_contract_catches_violation(repo_root: Path) -> None:
    """A strategy importing execution must break the build."""
    bad = repo_root / "src" / "crypto_intel" / "strategies" / "_tmp_violation.py"
    bad.write_text("import crypto_intel.execution  # noqa: F401\n", encoding="utf-8")
    try:
        result = subprocess.run(
            [_tool("lint-imports"), "--no-cache"],
            cwd=repo_root,
            capture_output=True,
            text=True,
            check=False,
        )
    finally:
        bad.unlink()
    assert result.returncode != 0


def test_wall_clock_is_banned_outside_clock(repo_root: Path, tmp_path: Path) -> None:
    target = repo_root / "src" / "crypto_intel" / "core" / "_tmp_now.py"
    target.write_text(
        "from datetime import UTC, datetime\n\nNOW = datetime.now(UTC)\n", encoding="utf-8"
    )
    try:
        result = subprocess.run(
            [_tool("ruff"), "check", "--select", "TID251", str(target)],
            cwd=repo_root,
            capture_output=True,
            text=True,
            check=False,
        )
    finally:
        target.unlink()
    assert result.returncode != 0
    assert "TID251" in result.stdout
