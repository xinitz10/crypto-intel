"""Job run log (F1.13): settings, and how a run is recorded whatever fails."""

from datetime import UTC, datetime
from pathlib import Path

import pytest

from crypto_intel.core.clock import SimulatedClock
from crypto_intel.data.job_runs import (
    DatabaseNotConfiguredError,
    conninfo,
    read_dotenv,
    run_recorded,
)

NOW = datetime(2026, 12, 9, 11, 0, tzinfo=UTC)


class MemoryStore:
    def __init__(self, broken: bool = False) -> None:
        self.rows: dict[int, tuple[str, str, str]] = {}
        self.broken = broken

    def start(self, job_id: str, at: datetime) -> int:
        if self.broken:
            raise ConnectionError("db down")
        self.rows[len(self.rows) + 1] = (job_id, "running", "")
        return len(self.rows)

    def finish(self, run_id: int, at: datetime, status: str, detail: str) -> None:
        self.rows[run_id] = (self.rows[run_id][0], status, detail)


def test_ok_and_failed_runs_are_recorded() -> None:
    store, clock = MemoryStore(), SimulatedClock(NOW)
    assert run_recorded(store, clock, "daily_report", lambda: Path("r.md")) == Path("r.md")
    assert store.rows[1] == ("daily_report", "ok", "r.md")

    def boom() -> None:
        raise RuntimeError("sem dados")

    with pytest.raises(RuntimeError):
        run_recorded(store, clock, "daily_report", boom)
    assert store.rows[2] == ("daily_report", "failed", "RuntimeError: sem dados")


def test_database_down_does_not_stop_the_job() -> None:
    clock = SimulatedClock(NOW)
    assert run_recorded(MemoryStore(broken=True), clock, "daily_report", lambda: 7) == 7
    assert run_recorded(None, clock, "daily_report", lambda: 8) == 8


def test_settings_from_env_and_dotenv(tmp_path: Path) -> None:
    dotenv = tmp_path / ".env"
    dotenv.write_text(
        "# comment\nPOSTGRES_USER=crypto_intel\n"
        "POSTGRES_PASSWORD='only-for-tests'\n\nPOSTGRES_DB=ci\n",
        encoding="utf-8",
    )
    assert read_dotenv(dotenv)["POSTGRES_PASSWORD"] == "only-for-tests"  # noqa: S105
    info = conninfo({}, dotenv)
    assert "host=127.0.0.1" in info and "port=5432" in info and "dbname=ci" in info
    env_wins = conninfo({"POSTGRES_DB": "other", "POSTGRES_PORT": "5433"}, dotenv)
    assert "dbname=other" in env_wins and "port=5433" in env_wins
    with pytest.raises(DatabaseNotConfiguredError):
        conninfo({}, tmp_path / "missing.env")
