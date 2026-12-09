"""job_runs on a real Postgres (CI starts one; locally set CI_TEST_POSTGRES to run)."""

import os
from datetime import UTC, datetime, timedelta
from pathlib import Path

import psycopg
import pytest
from psycopg.conninfo import conninfo_to_dict

from crypto_intel.core.clock import SimulatedClock
from crypto_intel.data.job_runs import PostgresJobRuns
from crypto_intel.data.sources import MissingDataError
from crypto_intel.interfaces.scheduler import recorded_daily_job

from .test_daily_report import NOW, FailingClient
from .test_m1 import ROOT, setup_data

DSN = os.environ.get("CI_TEST_POSTGRES", "")
pytestmark = pytest.mark.skipif(not DSN, reason="CI_TEST_POSTGRES não definido")


@pytest.fixture
def store() -> PostgresJobRuns:
    with psycopg.connect(DSN, autocommit=True) as conn:
        conn.execute("DROP TABLE IF EXISTS job_runs")
    return PostgresJobRuns(DSN)


def test_start_finish_recent(store: PostgresJobRuns) -> None:
    t = datetime(2026, 12, 9, 11, 0, tzinfo=UTC)
    first = store.start("daily_report", t)
    store.finish(first, t + timedelta(seconds=12), "ok", "data/reports/daily/2026-12-09.md")
    second = store.start("daily_report", t + timedelta(days=1))
    runs = store.recent()
    assert [r.id for r in runs] == [second, first]
    assert runs[1].status == "ok" and runs[1].finished_at == t + timedelta(seconds=12)
    assert runs[0].status == "running" and runs[0].finished_at is None
    with pytest.raises(ValueError, match="status inválido"):
        store.finish(first, t, "maybe", "")
    with (
        pytest.raises(psycopg.errors.CheckViolation),
        psycopg.connect(DSN, autocommit=True) as conn,
    ):
        conn.execute("UPDATE job_runs SET status = 'maybe'")


def test_scheduler_job_is_recorded(store: PostgresJobRuns, tmp_path: Path) -> None:
    clock = SimulatedClock(NOW)
    with pytest.raises(MissingDataError):  # no data yet: the job fails
        recorded_daily_job(store, clock, FailingClient(), root=tmp_path)
    setup_data(tmp_path)
    path = recorded_daily_job(store, clock, FailingClient(), root=tmp_path)
    ok, failed = store.recent()
    assert ok.status == "ok" and ok.detail == str(path)
    assert failed.status == "failed" and failed.detail


def test_cli_jobs(store: PostgresJobRuns, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from typer.testing import CliRunner  # noqa: PLC0415

    from crypto_intel.interfaces import cli  # noqa: PLC0415

    parts = conninfo_to_dict(DSN)
    monkeypatch.chdir(ROOT)
    for key, env in (("host", "HOST"), ("port", "PORT"), ("user", "USER"), ("dbname", "DB")):
        monkeypatch.setenv(f"POSTGRES_{env}", str(parts.get(key, "")))
    monkeypatch.setenv("POSTGRES_PASSWORD", str(parts.get("password", "")))
    run = CliRunner()
    empty = run.invoke(cli.app, ["jobs"])
    assert empty.exit_code == 0 and "Nenhuma execução" in empty.output
    t = datetime(2026, 12, 9, 11, 0, 5, tzinfo=UTC)
    run_id = store.start("daily_report", t)
    store.finish(run_id, t + timedelta(seconds=3), "failed", "RuntimeError: sem dados")
    out = run.invoke(cli.app, ["jobs"]).output
    assert "09/12/2026 08:00  daily_report  FALHOU  3 s  RuntimeError: sem dados" in out
    monkeypatch.setenv("POSTGRES_PORT", "1")  # nothing listens there
    down = run.invoke(cli.app, ["jobs"])
    assert down.exit_code == 1 and "banco desligado" in down.output
