"""compose.yaml: services that must never start by accident."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import yaml

ROOT = Path(__file__).resolve().parents[2]


def services() -> dict[str, Any]:
    data: dict[str, Any] = yaml.safe_load((ROOT / "compose.yaml").read_text(encoding="utf-8"))
    return data["services"]


def test_only_postgres_starts_without_a_profile() -> None:
    default = [name for name, svc in services().items() if "profiles" not in svc]
    assert default == ["postgres"]


def test_scheduler_service() -> None:
    svc = services()["scheduler"]
    assert svc["profiles"] == ["agendador"]
    assert svc["command"] == ["ci", "scheduler"]
    assert "./data:/app/data" in svc["volumes"]
    assert any(v.endswith(":ro") and "STATUS.json" in v for v in svc["volumes"])
    assert svc["environment"]["CI_DATA_DIR"] == "/app/data"
