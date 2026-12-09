"""Job run log (F1.13, ADR-0004): each scheduled job records start, end and outcome.

Runs are stored in the ``job_runs`` table of the operational Postgres (ADR-0003). The
connection comes from the same variables Docker Compose uses (``POSTGRES_USER``,
``POSTGRES_PASSWORD``, ``POSTGRES_DB``; optional ``POSTGRES_HOST``/``POSTGRES_PORT``),
read from the environment or, when absent, from ``.env`` in the working folder. The
password is never logged.

Losing the log must not stop a read-only job such as the daily report: if Postgres is
down, the job still runs and a warning says the run was not recorded. A failed job is
recorded as ``failed`` and logged as an error (the alert; Telegram comes in Phase 4).
"""

from __future__ import annotations

import os
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Protocol

import psycopg
from psycopg.conninfo import make_conninfo

from crypto_intel.core.clock import Clock
from crypto_intel.core.logging import get_logger

STATUSES = ("running", "ok", "failed")
DETAIL_MAX = 2000
CONNECT_TIMEOUT = 5

DDL = """
CREATE TABLE IF NOT EXISTS job_runs (
    id BIGSERIAL PRIMARY KEY,
    job_id TEXT NOT NULL,
    started_at TIMESTAMPTZ NOT NULL,
    finished_at TIMESTAMPTZ,
    status TEXT NOT NULL CHECK (status IN ('running', 'ok', 'failed')),
    detail TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS job_runs_job_started ON job_runs (job_id, started_at DESC);
"""

log = get_logger("job_runs")


class DatabaseNotConfiguredError(RuntimeError):
    """No Postgres settings in the environment or in .env."""


@dataclass(frozen=True)
class JobRun:
    id: int
    job_id: str
    started_at: datetime
    finished_at: datetime | None
    status: str
    detail: str


def read_dotenv(path: Path) -> dict[str, str]:
    """KEY=VALUE lines; blank lines and comments ignored; surrounding quotes removed."""
    if not path.is_file():
        return {}
    out: dict[str, str] = {}
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        out[key.strip()] = value.strip().strip("'\"")
    return out


def conninfo(env: Mapping[str, str] | None = None, dotenv: Path = Path(".env")) -> str:
    """Connection string for the operational Postgres; raises if nothing is configured."""
    values = {**read_dotenv(dotenv), **(os.environ if env is None else env)}
    user, db = values.get("POSTGRES_USER"), values.get("POSTGRES_DB")
    if not user or not db:
        raise DatabaseNotConfiguredError("POSTGRES_USER e POSTGRES_DB não definidos (.env)")
    return make_conninfo(
        host=values.get("POSTGRES_HOST", "127.0.0.1"),
        port=values.get("POSTGRES_PORT", "5432"),
        user=user,
        password=values.get("POSTGRES_PASSWORD", ""),
        dbname=db,
        connect_timeout=str(CONNECT_TIMEOUT),
    )


class JobRunStore(Protocol):
    def start(self, job_id: str, at: datetime) -> int: ...

    def finish(self, run_id: int, at: datetime, status: str, detail: str) -> None: ...


class PostgresJobRuns:
    """``job_runs`` table; the schema is created on first use (idempotent)."""

    def __init__(self, info: str) -> None:
        self._info = info
        self._ready = False

    def _connect(self) -> psycopg.Connection[tuple[object, ...]]:
        conn = psycopg.connect(self._info, autocommit=True)
        if not self._ready:
            conn.execute(DDL)
            self._ready = True
        return conn

    def start(self, job_id: str, at: datetime) -> int:
        with self._connect() as conn:
            row = conn.execute(
                "INSERT INTO job_runs (job_id, started_at, status) VALUES (%s, %s, 'running')"
                " RETURNING id",
                (job_id, at),
            ).fetchone()
        if row is None:  # pragma: no cover - INSERT ... RETURNING always returns a row
            raise RuntimeError("job_runs insert returned nothing")
        return int(str(row[0]))

    def finish(self, run_id: int, at: datetime, status: str, detail: str) -> None:
        if status not in STATUSES:
            raise ValueError(f"status inválido: {status}")
        with self._connect() as conn:
            conn.execute(
                "UPDATE job_runs SET finished_at = %s, status = %s, detail = %s WHERE id = %s",
                (at, status, detail[:DETAIL_MAX], run_id),
            )

    def recent(self, limit: int = 10) -> list[JobRun]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT id, job_id, started_at, finished_at, status, detail FROM job_runs"
                " ORDER BY started_at DESC, id DESC LIMIT %s",
                (limit,),
            ).fetchall()
        return [
            JobRun(
                id=int(str(r[0])),
                job_id=str(r[1]),
                started_at=_as_datetime(r[2]),
                finished_at=None if r[3] is None else _as_datetime(r[3]),
                status=str(r[4]),
                detail=str(r[5]),
            )
            for r in rows
        ]


def _as_datetime(value: object) -> datetime:
    if not isinstance(value, datetime):  # pragma: no cover - TIMESTAMPTZ maps to datetime
        raise TypeError(f"esperava data e hora, veio {type(value).__name__}")
    return value


def run_recorded[T](store: JobRunStore | None, clock: Clock, job_id: str, fn: Callable[[], T]) -> T:
    """Run ``fn`` and record it; a log failure only warns, a job failure is re-raised."""
    run_id: int | None = None
    if store is not None:
        try:
            run_id = store.start(job_id, clock.now())
        except Exception as exc:
            log.warning("job_run_not_recorded", job=job_id, error=type(exc).__name__)
    try:
        result = fn()
    except Exception as exc:
        log.error("job_failed", job=job_id, error=str(exc))
        _finish(store, run_id, clock, job_id, "failed", f"{type(exc).__name__}: {exc}")
        raise
    _finish(store, run_id, clock, job_id, "ok", "" if result is None else str(result))
    return result


def _finish(
    store: JobRunStore | None,
    run_id: int | None,
    clock: Clock,
    job_id: str,
    status: str,
    detail: str,
) -> None:
    if store is None or run_id is None:
        return
    try:
        store.finish(run_id, clock.now(), status, detail)
    except Exception as exc:
        log.warning("job_run_not_recorded", job=job_id, error=type(exc).__name__)
