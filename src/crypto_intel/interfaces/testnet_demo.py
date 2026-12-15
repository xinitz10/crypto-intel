"""First real orders on the Binance spot **testnet** (F4.06), end to end.

One small purchase of BTC and its sale, through the same path the robot will use:
kill switch -> risk engine (``strict``: a missing input is a veto) -> OMS -> broker.
Play money only: the broker refuses any host but ``testnet.binance.vision``.

The testnet account starts with toy balances of hundreds of coins, so it is not a
picture of a sleeve. The demo uses a *virtual* short sleeve: ``sleeve_equity`` USDT of
cash and no position, and only checks that the real USDT balance can pay for the order.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from decimal import Decimal
from pathlib import Path

from crypto_intel.core.clock import Clock
from crypto_intel.core.config import AutoKillConfig
from crypto_intel.core.events import (
    Fill,
    OrderIntent,
    OrderSide,
    OrderType,
    OrderUpdate,
    RiskDecision,
    SleeveId,
    TargetPosition,
)
from crypto_intel.core.symbol_rules import SymbolRules, floor_to_step, parse_exchange_info
from crypto_intel.data.connectors.binance_market import BinanceMarketClient
from crypto_intel.execution.adapters.binance_broker import (
    BinanceTestnetBroker,
    exchange_snapshot,
    symbol_of,
)
from crypto_intel.execution.adapters.binance_testnet import BinanceTestnetClient
from crypto_intel.execution.oms import ManagedOrder, OrderManager, make_client_order_id
from crypto_intel.execution.order_journal import OrderJournal
from crypto_intel.execution.reconciler import reconcile
from crypto_intel.execution.recovery import recover_open_orders
from crypto_intel.risk.auto_kill import AutoKillMonitor
from crypto_intel.risk.engine import RiskEngine, RiskState, StrategyRiskState
from crypto_intel.risk.kill_switch import KillSwitch

D = Decimal
INSTRUMENT = "BINANCE:BTCUSDT"
STRATEGY = "TESTNET"
SLEEVE = SleeveId.SHORT
ZERO = D(0)
DEFAULT_SLEEVE_EQUITY = D(4000)  # virtual short sleeve: 40% of the 10.000 test USDT
DEFAULT_STOP = D("0.03")


@dataclass
class DemoStep:
    title: str
    ok: bool
    detail: str


@dataclass
class DemoReport:
    steps: list[DemoStep] = field(default_factory=list[DemoStep])
    bought: Decimal = ZERO
    sold: Decimal = ZERO
    buy_price: Decimal | None = None
    sell_price: Decimal | None = None
    fees: dict[str, Decimal] = field(default_factory=dict[str, Decimal])

    @property
    def ok(self) -> bool:
        return bool(self.steps) and all(s.ok for s in self.steps)

    def add(self, title: str, ok: bool, detail: str) -> bool:
        self.steps.append(DemoStep(title, ok, detail))
        return ok


def _failed(decision: RiskDecision) -> str:
    return "; ".join(f"{c.name}: {c.detail}" for c in decision.checks if not c.passed)


class TestnetDemo:
    __test__ = False  # not a pytest class

    def __init__(
        self,
        client: BinanceTestnetClient,
        market: BinanceMarketClient,
        switch: KillSwitch,
        engine: RiskEngine,
        clock: Clock,
        oms_path: Path,
        sleeve_equity: Decimal = DEFAULT_SLEEVE_EQUITY,
        journal: OrderJournal | None = None,
    ) -> None:
        self.client = client
        self.market = market
        self.switch = switch
        self.engine = engine
        self.clock = clock
        self.broker = BinanceTestnetBroker(client, clock)
        self.oms_path = oms_path
        self.journal = journal
        if journal is not None:
            self.oms = journal.load()  # the database is the source of truth when configured
        else:
            self.oms = OrderManager.load(oms_path) if oms_path.is_file() else OrderManager()
        self.sleeve_equity = sleeve_equity
        self.report = DemoReport()
        self.seq = 0

    def _book(self) -> tuple[Decimal, Decimal]:
        book = self.market.depth(symbol_of(INSTRUMENT), 5)
        bid, ask = D(book["bids"][0][0]), D(book["asks"][0][0])
        return (bid + ask) / 2, ask

    def _target(self, qty: Decimal, stop: Decimal | None) -> TargetPosition:
        self.seq += 1
        now = self.clock.now()
        key = f"{now.isoformat()}-{self.seq}"
        return TargetPosition(
            event_id=f"testnet-target-{key}",
            event_time=now,
            available_time=now,
            sleeve=SLEEVE,
            strategy_id=STRATEGY,
            instrument=INSTRUMENT,
            target_qty=qty,
            signal_id=f"testnet-demo-{key}",
            stop_price=stop,
        )

    def _state(self, price: Decimal, mid: Decimal, held: Decimal, cash: Decimal) -> RiskState:
        return RiskState(
            price=price,
            current_qty=held,
            sleeve_equity=self.sleeve_equity,
            sleeve_equity_day_start=self.sleeve_equity,
            scope_equity=self.sleeve_equity,
            scope_peak_equity=self.sleeve_equity,
            kill_level=self.switch.level,
            mid_price=mid,
            available_cash=cash,
            orders_last_minute=0,
            has_open_order=bool(self.oms.open_orders(SLEEVE)),
            sleeve_positions_value=held * price,
            strategy=StrategyRiskState(equity=self.sleeve_equity, peak_equity=self.sleeve_equity),
            stablecoin_usd=D(1),
            exchange_healthy=True,
        )

    def _send(self, decision: RiskDecision, side: OrderSide, qty: Decimal) -> list[Fill]:
        now = self.clock.now()
        coid = make_client_order_id(SLEEVE, STRATEGY, decision.event_id)
        intent = OrderIntent(
            event_id=f"intent:{coid}",
            event_time=now,
            available_time=now,
            client_order_id=coid,
            sleeve=SLEEVE,
            instrument=INSTRUMENT,
            side=side,
            order_type=OrderType.MARKET,
            quantity=qty,
            risk_decision_id=decision.event_id,
        )
        order, created = self.oms.register(intent)
        if not created:
            raise RuntimeError(f"{coid} já foi enviada; não reenvio")
        self._persist(order, "registrada")  # recorded before sending: a crash cannot hide it
        fills: list[Fill] = []
        for event in self.broker.submit(intent):
            if isinstance(event, OrderUpdate):
                self.oms.apply_update(event)
            elif isinstance(event, Fill) and self.oms.apply_fill(event):
                fills.append(event)
                self.report.fees[event.fee_asset] = (
                    self.report.fees.get(event.fee_asset, D(0)) + event.fee
                )
        self._persist(order, "resposta da corretora")
        return fills

    def _persist(self, order: ManagedOrder, event: str) -> None:
        """File and database (when configured). A database failure raises: nothing is sent."""
        if self.journal is not None:
            self.journal.record(order, self.clock.now(), event)
        self.oms.save(self.oms_path)

    def recover(self) -> bool:
        """Check orders left open by a previous run before any new order (F4.04)."""
        rec = recover_open_orders(self.oms, self.broker, self.clock, self.journal)
        if rec.checked or rec.updated or rec.not_sent:
            self.oms.save(self.oms_path)
        if not rec.ok:
            AutoKillMonitor(self.switch, AutoKillConfig(), self.clock).check_reconciliation(
                rec.divergences
            )
            return self.report.add("Ordens pendentes conferidas", False, "; ".join(rec.divergences))
        diffs = reconcile(self.oms, {}, exchange_snapshot(self.client, [INSTRUMENT]))
        if diffs:
            AutoKillMonitor(self.switch, AutoKillConfig(), self.clock).check_reconciliation(diffs)
            return self.report.add("Conferência com a corretora", False, "; ".join(diffs))
        detail = (
            f"{rec.checked} pendente(s): {len(rec.updated)} atualizada(s),"
            f" {len(rec.not_sent)} não chegou(aram) à corretora"
            if rec.checked
            else "nenhuma ordem pendente"
        )
        return self.report.add(
            "Ordens pendentes conferidas", True, detail + "; conferência com a corretora ok"
        )

    def run(self, notional: Decimal, stop_fraction: Decimal = DEFAULT_STOP) -> DemoReport:
        r = self.report
        if not self.recover():
            return r
        account = self.client.account()
        usdt = next(
            (D(b["free"]) for b in account.get("balances", []) if b["asset"] == "USDT"), D(0)
        )
        if not r.add("Conta de teste", bool(account.get("canTrade")), f"{usdt} USDT livres"):
            return r
        info = self.market.exchange_info_raw([symbol_of(INSTRUMENT)])
        rules: SymbolRules = parse_exchange_info(json.loads(info))[0]
        mid, ask = self._book()
        r.add("Preço na testnet", True, f"meio do livro {mid:.2f} USDT")

        qty = floor_to_step(notional / ask, rules.market_step_size or rules.step_size)
        stop = (mid * (1 - stop_fraction)).quantize(rules.tick_size)
        decision = self.engine.evaluate(
            self._target(qty, stop),
            self._state(ask, mid, D(0), min(usdt, self.sleeve_equity)),
            rules,
        )
        level = self.switch.level
        if not decision.approved or decision.adjusted_qty is None:
            r.add("Controle de risco (compra)", False, f"vetada: {_failed(decision)}")
            if level.blocks_new_risk:
                r.add(
                    "Botão de emergência",
                    True,
                    f"nível {level.label}: compra bloqueada, como esperado",
                )
            return r
        buy_qty = decision.adjusted_qty
        r.add("Controle de risco (compra)", True, f"aprovada: {buy_qty} BTC, stop {stop}")
        fills = self._send(decision, OrderSide.BUY, buy_qty)
        r.bought = sum((f.quantity for f in fills), D(0))
        if r.bought:
            r.buy_price = sum((f.notional for f in fills), D(0)) / r.bought
        if not r.add("Compra executada", r.bought > 0, f"{r.bought} BTC a {r.buy_price} USDT"):
            return r

        held = r.bought - sum((f.fee for f in fills if f.fee_asset == rules.base_asset), D(0))
        sell_qty = floor_to_step(held, rules.market_step_size or rules.step_size)
        mid, _ = self._book()
        exit_decision = self.engine.evaluate(
            self._target(held - sell_qty, None), self._state(mid, mid, held, D(0)), rules
        )
        if not r.add(
            "Controle de risco (venda)",
            exit_decision.approved,
            "aprovada: reduzir é sempre permitido"
            if exit_decision.approved
            else _failed(exit_decision),
        ):
            return r
        sells = self._send(exit_decision, OrderSide.SELL, sell_qty)
        r.sold = sum((f.quantity for f in sells), D(0))
        if r.sold:
            r.sell_price = sum((f.notional for f in sells), D(0)) / r.sold
        r.add("Venda executada", r.sold == sell_qty, f"{r.sold} BTC a {r.sell_price} USDT")
        return r
