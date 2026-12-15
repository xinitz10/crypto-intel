"""Kill switch (F4.02): levels, persistence, fail closed, actions, Telegram, CLI and drill."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st
from typer.testing import CliRunner

from crypto_intel.core.clock import SimulatedClock
from crypto_intel.core.events import (
    Bar,
    Event,
    OrderIntent,
    OrderSide,
    OrderStatus,
    OrderType,
    OrderUpdate,
    SleeveId,
)
from crypto_intel.execution.kill_executor import execute_plan, open_order_refs
from crypto_intel.execution.oms import OrderManager
from crypto_intel.interfaces.cli import app
from crypto_intel.interfaces.kill_drill import run_drill
from crypto_intel.interfaces.telegram_commands import (
    KillCommandHandler,
    RecordingAlerts,
    hash_pin,
    verify_pin,
)
from crypto_intel.risk.kill_switch import (
    KillLevel,
    KillSwitch,
    KillSwitchError,
    OpenOrderRef,
    PositionRef,
    level_for_breach,
    plan_actions,
)

T = datetime(2026, 12, 13, 12, tzinfo=UTC)
D = Decimal


@pytest.fixture
def clock() -> SimulatedClock:
    return SimulatedClock(T)


def test_starts_normal_and_only_goes_up(tmp_path: Path, clock: SimulatedClock) -> None:
    ks = KillSwitch(tmp_path, clock)
    assert ks.level is KillLevel.NORMAL and ks.history() == []
    ks.trigger(KillLevel.CANCEL_OPEN, "teste", "cli")
    ks.trigger(KillLevel.BLOCK_NEW, "alarme menor", "auto:x")  # ignored: lower
    assert ks.level is KillLevel.CANCEL_OPEN
    assert ks.state.reason == "teste" and ks.state.since == T
    actions = [r["action"] for r in ks.history()]
    assert actions == ["trigger", "trigger_ignored"]


def test_trigger_and_reset_need_reasons(tmp_path: Path, clock: SimulatedClock) -> None:
    ks = KillSwitch(tmp_path, clock)
    with pytest.raises(KillSwitchError):
        ks.trigger(KillLevel.NORMAL, "x", "cli")
    with pytest.raises(KillSwitchError):
        ks.trigger(KillLevel.BLOCK_NEW, "  ", "cli")
    ks.trigger(KillLevel.BLOCK_NEW, "x", "cli")
    with pytest.raises(KillSwitchError):
        ks.reset("", "Fellipe")
    with pytest.raises(KillSwitchError):
        ks.reset("ok", " ")
    ks.reset("conferido", "Fellipe")
    assert ks.level is KillLevel.NORMAL
    assert ks.history()[-1]["source"] == "manual:Fellipe"


def test_persists_across_restarts(tmp_path: Path, clock: SimulatedClock) -> None:
    KillSwitch(tmp_path, clock).trigger(KillLevel.FLATTEN_SHORT, "queda", "telegram")
    again = KillSwitch(tmp_path, clock)
    assert again.level is KillLevel.FLATTEN_SHORT and again.state.source == "telegram"


def test_broken_state_fails_closed(tmp_path: Path, clock: SimulatedClock) -> None:
    ks = KillSwitch(tmp_path, clock)
    ks.trigger(KillLevel.BLOCK_NEW, "x", "cli")
    ks.reset("ok", "F")
    ks.state_path.write_text("{nada", encoding="utf-8")
    broken = KillSwitch(tmp_path, clock)
    assert broken.level is KillLevel.BLOCK_NEW
    assert "ilegível" in broken.state.reason
    assert broken.history()[-1]["action"] == "fail_closed"
    ks.state_path.write_text(json.dumps({"level": 9}), encoding="utf-8")
    assert KillSwitch(tmp_path, clock).level is KillLevel.BLOCK_NEW


def test_missing_state_with_history_fails_closed(tmp_path: Path, clock: SimulatedClock) -> None:
    ks = KillSwitch(tmp_path, clock)
    ks.trigger(KillLevel.BLOCK_NEW, "x", "cli")
    ks.state_path.unlink()
    assert KillSwitch(tmp_path, clock).level is KillLevel.BLOCK_NEW


@settings(max_examples=100, deadline=None)
@given(st.lists(st.sampled_from([1, 2, 3, 0]), max_size=12))
def test_level_is_the_max_since_the_last_reset(ops: list[int]) -> None:
    import tempfile  # noqa: PLC0415

    with tempfile.TemporaryDirectory() as tmp:
        ks = KillSwitch(Path(tmp), SimulatedClock(T))
        expected = KillLevel.NORMAL
        for op in ops:
            if op == 0:
                ks.reset("r", "f")
                expected = KillLevel.NORMAL
            else:
                ks.trigger(KillLevel(op), "r", "cli")
                expected = max(expected, KillLevel(op))
            assert ks.level is expected
        assert KillSwitch(Path(tmp), SimulatedClock(T)).level is expected


def test_plan_actions_by_level() -> None:
    orders = [OpenOrderRef("a", "short", "X"), OpenOrderRef("b", "medium", "Y")]
    positions = [
        PositionRef("short", "X", D("0.1")),
        PositionRef("short", "Z", D(0)),
        PositionRef("medium", "Y", D(1)),
    ]
    normal = plan_actions(KillLevel.NORMAL, orders, positions)
    assert not normal.block_new and normal.cancel == () and normal.flatten == ()
    block = plan_actions(KillLevel.BLOCK_NEW, orders, positions)
    assert block.block_new and block.cancel == ()
    cancel = plan_actions(KillLevel.CANCEL_OPEN, orders, positions)
    assert cancel.cancel == ("a", "b") and cancel.flatten == ()
    flat = plan_actions(KillLevel.FLATTEN_SHORT, orders, positions)
    assert [p.instrument for p in flat.flatten] == ["X"]  # only the short sleeve, only held


def test_level_for_breach() -> None:
    assert level_for_breach({"drawdown", "cost_to_risk"}) is KillLevel.CANCEL_OPEN
    assert level_for_breach({"daily_loss"}) is KillLevel.NORMAL
    assert KillLevel.BLOCK_NEW.label == "bloquear ordens novas"


# -- executor ---------------------------------------------------------------------------


def _intent(coid: str) -> OrderIntent:
    return OrderIntent(
        event_id=f"i:{coid}",
        event_time=T,
        available_time=T,
        client_order_id=coid,
        sleeve=SleeveId.SHORT,
        instrument="BINANCE:BTCUSDT",
        side=OrderSide.BUY,
        order_type=OrderType.LIMIT,
        quantity=D("0.001"),
        limit_price=D(90_000),
        risk_decision_id="r",
    )


class FakeBroker:
    """Cancels 'ok'; ignores 'silent'; raises on 'boom'."""

    def submit(self, intent: OrderIntent) -> list[Event]:
        return []

    def on_bar(self, bar: Bar) -> list[Event]:
        return []

    def cancel(self, client_order_id: str, at: datetime) -> list[Event]:
        if client_order_id == "boom":
            raise RuntimeError("exchange fora do ar")
        if client_order_id == "silent":
            return []
        return [
            OrderUpdate(
                event_id=f"u:{client_order_id}",
                event_time=at,
                available_time=at,
                client_order_id=client_order_id,
                status=OrderStatus.CANCELED,
                filled_qty=D(0),
            )
        ]


def test_execute_plan_reports_failures() -> None:
    oms = OrderManager()
    for coid in ("ok", "silent", "boom"):
        oms.register(_intent(coid))
        oms.apply_update(
            OrderUpdate(
                event_id=f"a:{coid}",
                event_time=T,
                available_time=T,
                client_order_id=coid,
                status=OrderStatus.ACCEPTED,
                filled_qty=D(0),
            )
        )
    positions = [PositionRef("short", "BINANCE:BTCUSDT", D("0.5"))]
    plan = plan_actions(KillLevel.FLATTEN_SHORT, open_order_refs(oms), positions)
    done = execute_plan(plan, oms, FakeBroker(), T + timedelta(seconds=1), reason="teste")
    assert done.cancelled == ["ok"]
    assert len(done.failed) == 2 and not done.ok
    assert [o.intent.client_order_id for o in oms.open_orders()] == ["silent", "boom"]
    (flat,) = done.flatten_targets
    assert flat.target_qty == 0 and flat.sleeve is SleeveId.SHORT


# -- Telegram ---------------------------------------------------------------------------

PIN = "123456"
HASH = hash_pin(PIN, salt=b"0123456789abcdef")


def _handler(tmp_path: Path, clock: SimulatedClock) -> KillCommandHandler:
    return KillCommandHandler(KillSwitch(tmp_path, clock), 7, HASH, clock, RecordingAlerts())


def test_pin_hash() -> None:
    assert verify_pin(PIN, HASH) and not verify_pin("654321", HASH)
    assert hash_pin(PIN) != hash_pin(PIN)  # salted
    assert not verify_pin(PIN, "garbage") and not verify_pin(PIN, "md5$a$b")
    with pytest.raises(ValueError, match="dígitos"):
        hash_pin("12ab56")
    with pytest.raises(ValueError, match="dígitos"):
        hash_pin("123")


def test_telegram_commands(tmp_path: Path, clock: SimulatedClock) -> None:
    h = _handler(tmp_path, clock)
    assert h.handle(99, f"/parar zerar {PIN}") is None  # stranger: silence
    assert h.handle(7, "   ") is None
    assert "normal" in (h.handle(7, "/status") or "")
    assert "Comandos" in (h.handle(7, "/ajuda") or "")
    assert "Use:" in (h.handle(7, f"/parar explodir {PIN}") or "")
    assert "Use:" in (h.handle(7, "/parar zerar") or "")
    assert "computador" in (h.handle(7, "/reset") or "")
    reply = h.handle(7, f"/parar@robo_bot bloquear {PIN} mercado estranho") or ""
    assert reply.startswith("Feito") and "Apague" in reply
    assert h.switch.level is KillLevel.BLOCK_NEW and h.switch.state.source == "telegram"
    assert h.switch.state.reason == "mercado estranho"
    assert "Já estava" in (h.handle(7, f"/parar bloquear {PIN}") or "")
    assert "desde" in (h.handle(7, "/status") or "")
    assert isinstance(h.alerts, RecordingAlerts) and len(h.alerts.sent) == 2


def test_telegram_lockout(tmp_path: Path, clock: SimulatedClock) -> None:
    h = _handler(tmp_path, clock)
    assert h.handle(7, "/parar zerar 000000") == "PIN errado."
    assert h.handle(7, "/parar zerar 000001") == "PIN errado."
    assert "bloqueado por 15" in (h.handle(7, "/parar zerar 000002") or "")
    assert "Bloqueado" in (h.handle(7, f"/parar zerar {PIN}") or "")  # right PIN, still locked
    assert h.switch.level is KillLevel.NORMAL
    clock.advance_to(T + timedelta(minutes=16))
    assert (h.handle(7, f"/parar zerar {PIN}") or "").startswith("Feito")
    assert h.switch.level is KillLevel.FLATTEN_SHORT


# -- drill and CLI ----------------------------------------------------------------------


def test_drill_passes(tmp_path: Path) -> None:
    result = run_drill(tmp_path / "d", T)
    assert result.passed, [s for s in result.steps if not s.passed]
    assert len(result.steps) == 10
    report = (tmp_path / "d" / "drill.md").read_text(encoding="utf-8")
    assert "APROVADO" in report and "FLATTEN_SHORT" in report
    with pytest.raises(ValueError, match="vazia"):
        run_drill(tmp_path / "d", T)


def test_cli_trigger_status_reset(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("CI_DATA_DIR", str(tmp_path))
    run = CliRunner().invoke
    out = run(app, ["kill", "status"])
    assert out.exit_code == 0 and "normal" in out.output
    assert run(app, ["kill", "reset", "--motivo", "x", "--quem", "F"]).output.startswith("Já")
    out = run(app, ["kill", "acionar", "--nivel", "explodir", "--motivo", "x"])
    assert out.exit_code == 1
    out = run(app, ["kill", "acionar", "--nivel", "cancelar", "--motivo", "teste"])
    assert out.exit_code == 0 and "ACIONADO" in out.output
    out = run(app, ["kill", "acionar", "--nivel", "bloquear", "--motivo", "menor"])
    assert "Nada mudou" in out.output
    out = run(app, ["kill", "status"])
    assert "cancelar ordens abertas" in out.output and "teste" in out.output
    out = run(app, ["kill", "reset", "--motivo", "ok", "--quem", "F"], input="não\n")
    assert out.exit_code == 1 and KillSwitch(tmp_path / "state", SimulatedClock(T)).level == 2
    out = run(app, ["kill", "reset", "--motivo", "ok", "--quem", "F"], input="RESET\n")
    assert out.exit_code == 0 and "normal" in out.output
    out = run(app, ["kill", "acionar", "--nivel", "zerar", "--motivo", "x"])
    out = run(app, ["kill", "reset", "--motivo", " ", "--quem", "F", "--sim"])
    assert out.exit_code == 1


def test_cli_pin_and_drill(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("CI_DATA_DIR", str(tmp_path))
    run = CliRunner().invoke
    out = run(app, ["kill", "pin"], input="246810\n246810\n")
    assert out.exit_code == 0
    line = next(x for x in out.output.splitlines() if x.startswith("CI_KILL_PIN_HASH="))
    assert verify_pin("246810", line.split("=", 1)[1])
    assert run(app, ["kill", "pin"], input="246810\n111111\n").exit_code == 1
    assert run(app, ["kill", "pin"], input="12\n12\n").exit_code == 1
    out = run(app, ["kill", "drill", "--pasta", str(tmp_path / "drill")])
    assert out.exit_code == 0 and "DRILL APROVADO: 10 de 10" in out.output
