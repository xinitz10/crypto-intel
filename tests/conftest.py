from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def repo_root() -> Path:
    return REPO_ROOT


@pytest.fixture
def base_config_path(repo_root: Path) -> Path:
    return repo_root / "configs" / "base.yaml"
