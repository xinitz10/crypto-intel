"""Order journal on a real Postgres (CI starts one; locally set CI_TEST_POSTGRES to run)."""

from __future__ import annotations

import os
from datetime import timedelta
from decimal import Decimal
from pathlib import Path

import psycopg
import pytest
from psycopg.conninfo import conninfo_to_dict

from crypto_intel.core.events import OrderStatus
from crypto_intel.execution.oms import OrderManager
from crypto_intel.execution.order_journal import PostgresOrderJournal
from crypto_intel.risk.kill_switch import KillLevel
from tests.integration.test_testnet_demo import demo
from tests.unit.recovery_fakes import CrashAfterSend, QueryableTestnet
from tests.unit.test_oms import COID, T, fill, intent, update

DSN = os.environ.get("CI_TEST_POSTGRES", "")
pytestmark = pytest.mark.skipif(not DSN, reason="CI_TEST_POSTGRES não definido")


@pytest.fixture
def journal() -> PostgresOrderJournal:
    with psycopg.connect(DSN, autocommit=True) as conn:
        conn.execute("DROP TABLE IF EXISTS order_events")
        conn.execute("DROP TABLE IF EXISTS orders")
    return PostgresOrderJournal(DSN)


def test_record_load_and_events(journal: PostgresOrderJournal) -> None:
    journal.check()
    assert not journal.load().orders and journal.events() == []
    oms = OrderManager()
    order, _ = oms.register(intent())
    journal.record(order, T, "registrada")
    oms.apply_update(update(OrderStatus.ACCEPTED))
    oms.apply_fill(fill("t1", "0.01"))
    oms.apply_update(update(OrderStatus.PARTIALLY_FILLED, "0.01"))
    journal.record(order, T + timedelta(seconds=1), "resposta da corretora")

    loaded = journal.load().orders[COID]
    assert loaded.status is OrderStatus.PARTIALLY_FILLED
    assert loaded.filled_qty == Decimal("0.01") and loaded.trade_ids == {"t1"}
    assert loaded.intent == order.intent and loaded.history == order.history
    events = journal.events()
    assert [(e[2], e[3], e[4]) for e in events] == [
        ("resposta da corretora", "PARTIALLY_FILLED", "0.01"),
        ("registrada", "NEW", "0"),
    ]
    with psycopg.connect(DSN) as conn:
        row = conn.execute("SELECT count(*) FROM orders").fetchone()
    assert row is not None and row[0] == 1  # one row per order, many events


def test_event_for_unknown_order_is_refused(journal: PostgresOrderJournal) -> None:
    journal.check()
    with (
        pytest.raises(psycopg.errors.ForeignKeyViolation),
        psycopg.connect(DSN, autocommit=True) as conn,
    ):
        conn.execute(
            "INSERT INTO order_events (client_order_id, at, event, status, filled_qty)"
            " VALUES ('nope', now(), 'x', 'NEW', 0)"
        )


def test_database_down_means_nothing_is_sent(tmp_path: Path) -> None:
    params = conninfo_to_dict(DSN)
    params["port"] = "1"  # nothing listens there
    params["connect_timeout"] = "2"
    down = PostgresOrderJournal(" ".join(f"{k}={v}" for k, v in params.items()))
    with pytest.raises(psycopg.OperationalError):
        down.check()


def test_crash_and_restart_with_postgres(tmp_path: Path, journal: PostgresOrderJournal) -> None:
    fake = QueryableTestnet()
    first, _ = demo(tmp_path, fake, journal)
    first.client.new_order = CrashAfterSend(first.client.new_order)  # type: ignore[method-assign]
    with pytest.raises(CrashAfterSend.Crash):
        first.run(Decimal(20))
    (tmp_path / "orders.json").unlink()  # the database alone must be enough

    second, switch = demo(tmp_path, fake, journal)
    assert second.recover()
    [order] = second.oms.orders.values()
    assert order.status is OrderStatus.FILLED
    assert len(fake.orders) == 1 and switch.level is KillLevel.NORMAL
    assert [e[2] for e in journal.events()] == ["recuperada", "registrada"]


def test_cli_orders(
    journal: PostgresOrderJournal, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from typer.testing import CliRunner  # noqa: PLC0415

    from crypto_intel.interfaces import cli  # noqa: PLC0415

    params = conninfo_to_dict(DSN)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("POSTGRES_HOST", str(params.get("host", "127.0.0.1")))
    monkeypatch.setenv("POSTGRES_PORT", str(params.get("port", "5432")))
    monkeypatch.setenv("POSTGRES_USER", str(params["user"]))
    monkeypatch.setenv("POSTGRES_PASSWORD", str(params.get("password", "")))
    monkeypatch.setenv("POSTGRES_DB", str(params["dbname"]))
    run = CliRunner()
    empty = run.invoke(cli.app, ["testnet", "ordens"])
    assert empty.exit_code == 0 and "Nenhuma ordem" in empty.output
    oms = OrderManager()
    order, _ = oms.register(intent())
    journal.record(order, T, "registrada")
    out = run.invoke(cli.app, ["testnet", "ordens"])
    assert out.exit_code == 0 and COID in out.output and "registrada" in out.output


def test_paper_book_is_separate(journal: PostgresOrderJournal) -> None:
    with psycopg.connect(DSN, autocommit=True) as conn:
        conn.execute("DROP TABLE IF EXISTS paper_order_events")
        conn.execute("DROP TABLE IF EXISTS paper_orders")
    paper = PostgresOrderJournal(DSN, prefix="paper_")
    oms = OrderManager()
    order, _ = oms.register(intent())
    paper.record(order, T, "simulada: registrada")
    assert COID in paper.load().orders
    assert not journal.load().orders  # the testnet book does not see paper orders
    with pytest.raises(ValueError, match="prefixo"):
        PostgresOrderJournal(DSN, prefix="x; DROP TABLE orders")
