"""Order journal in Postgres (F4.05, SPEC §12): every order and every change, saved.

Two tables in the operational database (ADR-0003):

* ``orders``: one row per ``client_order_id`` with the latest state (the same record the
  JSON file keeps), so the whole book can be rebuilt after a crash;
* ``order_events``: append-only history (registered, sent, filled...), never updated.

Each ``record`` writes both in one transaction: either both are saved or neither. The
caller records an order **before** sending it; if the database is down, ``record`` raises
and the order is not sent (fail closed). Because ``client_order_id`` is deterministic, a
restart that finds the order already in the journal will not send it again.

The connection settings come from ``data.job_runs.conninfo`` (same ``.env`` variables);
the password is never logged.
"""

from __future__ import annotations

import json
import re
from datetime import datetime
from typing import Any, Protocol, cast

import psycopg
from psycopg import sql
from psycopg.types.json import Jsonb

from crypto_intel.execution.oms import ManagedOrder, OrderManager

DDL = sql.SQL("""
CREATE TABLE IF NOT EXISTS {orders} (
    client_order_id TEXT PRIMARY KEY,
    sleeve TEXT NOT NULL,
    instrument TEXT NOT NULL,
    side TEXT NOT NULL,
    status TEXT NOT NULL,
    record JSONB NOT NULL,
    created_at TIMESTAMPTZ NOT NULL,
    updated_at TIMESTAMPTZ NOT NULL
);
CREATE TABLE IF NOT EXISTS {events} (
    id BIGSERIAL PRIMARY KEY,
    client_order_id TEXT NOT NULL REFERENCES {orders} (client_order_id),
    at TIMESTAMPTZ NOT NULL,
    event TEXT NOT NULL,
    status TEXT NOT NULL,
    filled_qty NUMERIC NOT NULL
);
CREATE INDEX IF NOT EXISTS {index} ON {events} (client_order_id, id);
""")
_PREFIX = re.compile(r"^[a-z_]{0,16}$")


class OrderJournal(Protocol):
    def check(self) -> None:
        """Raise if the journal cannot be written (call before trading)."""
        ...

    def record(self, order: ManagedOrder, at: datetime, event: str) -> None: ...

    def load(self) -> OrderManager: ...


class PostgresOrderJournal:
    """``prefix`` separates books: ``""`` for the testnet orders, ``"paper_"`` for the
    simulated orders of the paper robot, so one never reconciles the other."""

    def __init__(self, info: str, prefix: str = "") -> None:
        if not _PREFIX.match(prefix):
            raise ValueError(f"prefixo inválido: {prefix!r}")
        self._info = info
        self._orders = sql.Identifier(f"{prefix}orders")
        self._events = sql.Identifier(f"{prefix}order_events")
        self._index = sql.Identifier(f"{prefix}order_events_order")
        self._ready = False

    def _connect(self) -> psycopg.Connection[tuple[object, ...]]:
        conn = psycopg.connect(self._info)
        if not self._ready:
            with conn.transaction():
                conn.execute(
                    DDL.format(orders=self._orders, events=self._events, index=self._index)
                )
            self._ready = True
        return conn

    def check(self) -> None:
        with self._connect() as conn:
            conn.execute("SELECT 1")

    def record(self, order: ManagedOrder, at: datetime, event: str) -> None:
        intent = order.intent
        record = order.to_record()
        with self._connect() as conn, conn.transaction():
            conn.execute(
                sql.SQL(
                    "INSERT INTO {} (client_order_id, sleeve, instrument, side, status, record,"
                    " created_at, updated_at) VALUES (%s, %s, %s, %s, %s, %s, %s, %s)"
                    " ON CONFLICT (client_order_id) DO UPDATE SET status = EXCLUDED.status,"
                    " record = EXCLUDED.record, updated_at = EXCLUDED.updated_at"
                ).format(self._orders),
                (
                    intent.client_order_id,
                    intent.sleeve.value,
                    intent.instrument,
                    intent.side.value,
                    order.status.value,
                    Jsonb(record),
                    at,
                    at,
                ),
            )
            conn.execute(
                sql.SQL(
                    "INSERT INTO {} (client_order_id, at, event, status, filled_qty)"
                    " VALUES (%s, %s, %s, %s, %s)"
                ).format(self._events),
                (intent.client_order_id, at, event, order.status.value, order.filled_qty),
            )

    def load(self) -> OrderManager:
        with self._connect() as conn:
            rows = conn.execute(
                sql.SQL("SELECT record FROM {} ORDER BY created_at").format(self._orders)
            ).fetchall()
        return OrderManager.from_records([_as_record(r[0]) for r in rows])

    def events(self, limit: int = 20) -> list[tuple[datetime, str, str, str, str]]:
        """Latest events, newest first: (at, client_order_id, event, status, filled_qty)."""
        with self._connect() as conn:
            rows = conn.execute(
                sql.SQL(
                    "SELECT at, client_order_id, event, status, filled_qty FROM {}"
                    " ORDER BY id DESC LIMIT %s"
                ).format(self._events),
                (limit,),
            ).fetchall()
        return [(cast(datetime, r[0]), str(r[1]), str(r[2]), str(r[3]), str(r[4])) for r in rows]


def _as_record(value: object) -> dict[str, Any]:
    """JSONB comes back as a dict; a string (other drivers) is parsed."""
    if isinstance(value, str):
        return cast(dict[str, Any], json.loads(value))
    return cast(dict[str, Any], value)
