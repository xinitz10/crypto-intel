"""Kill switch drill (F4.02, SPEC §11 "testado periodicamente com simulações").

A self-contained rehearsal with the real classes (KillSwitch, RiskEngine, OrderManager,
SimBroker, the Telegram command handler) and invented positions; it never touches an
exchange nor the real kill switch state. Every step is checked and the whole drill
fails if one step fails. The audit log of the switch stays in the drill folder.

Steps:

1. normal: a new purchase is approved by the risk engine;
2. Telegram with a wrong PIN: refused, nothing changes;
3. Telegram with the right PIN, level "cancelar": blocks and cancels;
4. the same purchase is now vetoed (``kill_switch``);
5. the two open orders are cancelled at the broker and in the OMS;
6. computer (CLI path), level "zerar": the short sleeve is sold; the sale passes the risk
   engine (reducing is always allowed) and the simulated broker fills it;
7. restart: a new process reads the level from disk (persisted);
8. broken state file: loads as "bloquear" (fail closed);
9. a reset from Telegram is refused; the manual reset at the computer returns to normal
   and the purchase is approved again.
"""

from __future__ import annotations

import json
import shutil
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from decimal import Decimal
from pathlib import Path

from crypto_intel.core.clock import SimulatedClock
from crypto_intel.core.costs import CostModel, FeeSchedule
from crypto_intel.core.events import (
    Bar,
    Fill,
    OrderIntent,
    OrderSide,
    OrderType,
    OrderUpdate,
    SleeveId,
    TargetPosition,
)
from crypto_intel.core.market import BarInterval
from crypto_intel.core.symbol_rules import SymbolRules
from crypto_intel.execution.adapters.sim_broker import SimBroker
from crypto_intel.execution.kill_executor import execute_plan, open_order_refs
from crypto_intel.execution.oms import OrderManager, make_client_order_id
from crypto_intel.interfaces.telegram_commands import (
    KillCommandHandler,
    RecordingAlerts,
    hash_pin,
)
from crypto_intel.risk.engine import RiskEngine, RiskLimits, RiskState
from crypto_intel.risk.kill_switch import KillLevel, KillSwitch, PositionRef, plan_actions

D = Decimal
BTC = "BINANCE:BTCUSDT"
ETH = "BINANCE:ETHUSDT"
CHAT = 424242
DRILL_PIN = "927364"  # invented for the drill only; the real PIN is never in the code


def _rules(symbol: str, base: str) -> SymbolRules:
    return SymbolRules(
        symbol=symbol,
        status="TRADING",
        base_asset=base,
        quote_asset="USDT",
        spot_allowed=True,
        tick_size=D("0.01"),
        min_price=D("0.01"),
        max_price=D(1_000_000),
        step_size=D("0.00001"),
        min_qty=D("0.00001"),
        max_qty=D(9000),
        market_step_size=D("0.00001"),
        market_min_qty=D(0),
        market_max_qty=D(100),
        min_notional=D(5),
        max_notional=D(9_000_000),
        min_notional_applies_to_market=True,
        max_notional_applies_to_market=False,
    )


RULES = {"BTCUSDT": _rules("BTCUSDT", "BTC"), "ETHUSDT": _rules("ETHUSDT", "ETH")}
LIMITS = RiskLimits(
    max_cost_to_risk=D("0.20"),
    daily_loss=D("0.01"),
    max_drawdown=D("0.15"),
    drawdown_scope=frozenset({SleeveId.MEDIUM, SleeveId.SHORT}),
    max_asset_fraction=D("0.20"),
    max_trade_risk=D("0.0025"),
    max_order_fraction=D("0.25"),
)


@dataclass
class DrillStep:
    number: int
    title: str
    passed: bool
    detail: str


@dataclass
class DrillResult:
    directory: Path
    steps: list[DrillStep] = field(default_factory=list[DrillStep])

    @property
    def passed(self) -> bool:
        return bool(self.steps) and all(s.passed for s in self.steps)


def _bar(inst: str, close_time: datetime, price: Decimal) -> Bar:
    return Bar(
        event_id=f"bar:{inst}:{close_time.isoformat()}",
        event_time=close_time,
        available_time=close_time,
        instrument=inst,
        interval=BarInterval.M1,
        open_time=close_time - timedelta(minutes=1),
        open=price,
        high=price * D("1.001"),
        low=price * D("0.999"),
        close=price,
        volume=D(500),
        quote_volume=D(500) * price,
        trades=1000,
    )


class _Drill:
    def __init__(self, directory: Path, start: datetime) -> None:
        self.dir = directory
        self.clock = SimulatedClock(start)
        self.costs = CostModel(FeeSchedule(maker=D("0.001"), taker=D("0.001")))
        self.engine = RiskEngine(LIMITS, self.costs)
        self.oms = OrderManager()
        self.broker = SimBroker(self.costs, RULES)
        self.alerts = RecordingAlerts()
        self.switch = KillSwitch(directory / "state", self.clock)
        self.telegram = KillCommandHandler(
            self.switch, CHAT, hash_pin(DRILL_PIN), self.clock, self.alerts
        )
        self.positions = {(SleeveId.SHORT, BTC): D("0.003"), (SleeveId.MEDIUM, ETH): D("0.2")}
        self.prices = {BTC: D(100_000), ETH: D(4000)}
        self.result = DrillResult(directory)
        self.seq = 0

    # helpers --------------------------------------------------------------------------

    def tick(self, seconds: int = 5) -> datetime:
        self.clock.advance_to(self.clock.now() + timedelta(seconds=seconds))
        return self.clock.now()

    def step(self, title: str, passed: bool, detail: str) -> None:
        self.result.steps.append(DrillStep(len(self.result.steps) + 1, title, passed, detail))

    def buy_target(self) -> TargetPosition:
        self.seq += 1
        now = self.clock.now()
        return TargetPosition(
            event_id=f"drill-target-{self.seq}",
            event_time=now,
            available_time=now,
            sleeve=SleeveId.SHORT,
            strategy_id="C1",
            instrument=BTC,
            target_qty=D("0.005"),
            signal_id="drill-signal",
            stop_price=D(98_000),
        )

    def state(self) -> RiskState:
        return RiskState(
            price=self.prices[BTC],
            current_qty=self.positions[(SleeveId.SHORT, BTC)],
            sleeve_equity=D(4000),
            sleeve_equity_day_start=D(4000),
            scope_equity=D(8000),
            scope_peak_equity=D(8000),
            kill_level=self.switch.level,
        )

    def limit_order(self, sleeve: SleeveId, inst: str, qty: str, price: str) -> str:
        now = self.clock.now()
        coid = make_client_order_id(sleeve, "drill", f"{inst}:{now.isoformat()}")
        intent = OrderIntent(
            event_id=f"intent:{coid}",
            event_time=now,
            available_time=now,
            client_order_id=coid,
            sleeve=sleeve,
            instrument=inst,
            side=OrderSide.BUY,
            order_type=OrderType.LIMIT,
            quantity=D(qty),
            limit_price=D(price),
            risk_decision_id="drill",
        )
        self.oms.register(intent)
        for event in self.broker.submit(intent):
            if isinstance(event, OrderUpdate):
                self.oms.apply_update(event)
        return coid

    # the drill ------------------------------------------------------------------------

    def run(self) -> DrillResult:
        for inst, price in self.prices.items():
            self.broker.on_bar(_bar(inst, self.clock.now(), price))
        self.limit_order(SleeveId.SHORT, BTC, "0.001", "90000")
        self.limit_order(SleeveId.MEDIUM, ETH, "0.01", "3500")
        self.tick()

        d = self.engine.evaluate(self.buy_target(), self.state(), RULES["BTCUSDT"])
        self.step(
            "Normal: compra nova aprovada pelo controle de risco",
            d.approved and self.switch.level is KillLevel.NORMAL,
            f"aprovada={d.approved}; 2 ordens abertas no livro",
        )

        self.tick()
        reply = self.telegram.handle(CHAT, "/parar cancelar 000000 teste") or ""
        self.step(
            "Telegram com PIN errado: recusado",
            self.switch.level is KillLevel.NORMAL and "PIN errado" in reply,
            f"resposta: {reply}",
        )
        stranger = self.telegram.handle(999, f"/parar zerar {DRILL_PIN}")
        self.step(
            "Telegram de outro chat: ignorado (sem resposta)",
            stranger is None and self.switch.level is KillLevel.NORMAL,
            "nenhuma resposta enviada",
        )

        self.tick()
        reply = self.telegram.handle(CHAT, f"/parar cancelar {DRILL_PIN} drill mensal") or ""
        self.step(
            "Telegram com PIN certo: nível 'cancelar'",
            self.switch.level is KillLevel.CANCEL_OPEN,
            f"resposta: {reply}",
        )

        self.tick()
        d = self.engine.evaluate(self.buy_target(), self.state(), RULES["BTCUSDT"])
        vetoed = {c.name for c in d.checks if not c.passed}
        self.step(
            "A mesma compra agora é vetada",
            not d.approved and "kill_switch" in vetoed,
            f"motivos: {', '.join(sorted(vetoed))}",
        )

        self.tick()
        now = self.clock.now()
        plan = plan_actions(self.switch.level, open_order_refs(self.oms), [])
        done = execute_plan(plan, self.oms, self.broker, now, reason="drill")
        self.step(
            "Ordens abertas canceladas (corretora e registro de ordens)",
            done.ok and len(done.cancelled) == 2 and not self.oms.open_orders(),
            f"canceladas: {len(done.cancelled)}; abertas agora: {len(self.oms.open_orders())}",
        )

        self.tick()
        self.switch.trigger(KillLevel.FLATTEN_SHORT, "drill: zerar curto prazo", "cli")
        positions = [PositionRef(s.value, i, q) for (s, i), q in self.positions.items()]
        plan = plan_actions(self.switch.level, open_order_refs(self.oms), positions)
        done = execute_plan(plan, self.oms, self.broker, self.clock.now(), reason="drill")
        sold = self._flatten(done.flatten_targets)
        medium_kept = self.positions[(SleeveId.MEDIUM, ETH)] == D("0.2")
        self.step(
            "Computador, nível 'zerar': curto prazo vendido, médio prazo mantido",
            sold and self.positions[(SleeveId.SHORT, BTC)] == 0 and medium_kept,
            f"BTC do curto prazo: {self.positions[(SleeveId.SHORT, BTC)]}; "
            f"ETH do médio prazo: {self.positions[(SleeveId.MEDIUM, ETH)]}",
        )

        self.tick()
        reloaded = KillSwitch(self.switch.directory, self.clock)
        self.step(
            "Reinício: o nível continua salvo no disco",
            reloaded.level is KillLevel.FLATTEN_SHORT,
            f"nível lido: {reloaded.level.label}",
        )

        broken_dir = self.dir / "state_quebrado"
        shutil.copytree(self.switch.directory, broken_dir)
        (broken_dir / "kill_switch.json").write_text("{corrompido", encoding="utf-8")
        broken = KillSwitch(broken_dir, self.clock)
        self.step(
            "Arquivo de estado estragado: carrega como 'bloquear' (falha fechada)",
            broken.level is KillLevel.BLOCK_NEW,
            f"nível lido: {broken.level.label}; motivo: {broken.state.reason}",
        )

        self.tick()
        reply = self.telegram.handle(CHAT, "/reset") or ""
        still = self.switch.level is KillLevel.FLATTEN_SHORT
        self.switch.reset("drill concluído", "drill")
        d = self.engine.evaluate(self.buy_target(), self.state(), RULES["BTCUSDT"])
        self.step(
            "Reset: recusado pelo Telegram; feito no computador, compra aprovada de novo",
            still and "computador" in reply and d.approved,
            f"Telegram: {reply} | depois do reset: aprovada={d.approved}",
        )
        self._write_report()
        return self.result

    def _flatten(self, targets: list[TargetPosition]) -> bool:
        ok = bool(targets)
        for target in targets:
            sleeve, inst = target.sleeve, target.instrument
            state = RiskState(
                price=self.prices[inst],
                current_qty=self.positions[(sleeve, inst)],
                sleeve_equity=D(4000),
                sleeve_equity_day_start=D(4000),
                scope_equity=D(8000),
                scope_peak_equity=D(8000),
                kill_level=self.switch.level,
            )
            decision = self.engine.evaluate(target, state, RULES[inst.split(":")[1]])
            if not decision.approved:
                return False
            coid = make_client_order_id(sleeve, "KILL", decision.event_id)
            now = self.clock.now()
            intent = OrderIntent(
                event_id=f"intent:{coid}",
                event_time=now,
                available_time=now,
                client_order_id=coid,
                sleeve=sleeve,
                instrument=inst,
                side=OrderSide.SELL,
                order_type=OrderType.MARKET,
                quantity=state.current_qty,
                risk_decision_id=decision.event_id,
            )
            self.oms.register(intent)
            events = self.broker.submit(intent)
            events += self.broker.on_bar(_bar(inst, self.tick(60), self.prices[inst]))
            for event in events:
                if isinstance(event, Fill):
                    self.oms.apply_fill(event)
                    self.positions[(sleeve, inst)] -= event.quantity
                elif isinstance(event, OrderUpdate):
                    self.oms.apply_update(event)
            ok = ok and not self.oms.orders[coid].is_open
        return ok

    def _write_report(self) -> None:
        lines = [
            "# Drill do botão de emergência (kill switch)",
            "",
            f"Resultado: {'APROVADO' if self.result.passed else 'FALHOU'}",
            "",
            "| # | Passo | Resultado | Detalhe |",
            "|---|---|---|---|",
        ]
        for s in self.result.steps:
            ok = "OK" if s.passed else "FALHOU"
            lines.append(f"| {s.number} | {s.title} | {ok} | {s.detail.replace('|', '/')} |")
        lines += ["", "## Registro do botão (kill_switch_log.jsonl)", "", "```"]
        lines += [json.dumps(r, ensure_ascii=False) for r in self.switch.history()]
        lines += ["```", "", "## Alertas que iriam para o Telegram", ""]
        lines += [f"- [{sev}] {text}" for sev, text in self.alerts.sent]
        (self.dir / "drill.md").write_text("\n".join(lines) + "\n", encoding="utf-8")


def run_drill(directory: Path, start: datetime) -> DrillResult:
    """Run the drill in ``directory`` (created; must be empty or new)."""
    directory.mkdir(parents=True, exist_ok=True)
    if any(directory.iterdir()):
        raise ValueError(f"a pasta do drill precisa estar vazia: {directory}")
    return _Drill(directory, start).run()
