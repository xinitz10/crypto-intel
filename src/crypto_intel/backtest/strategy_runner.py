"""Backtest of any Strategy through the full chain (the same chain paper and live use).

    Bar -> Strategy -> Signal -> sizing -> TargetPosition -> RiskEngine -> RiskDecision
        -> OrderIntent -> SimBroker -> Fill -> Ledger

Every step is an event in the deterministic loop, so the order of things and the
time each one becomes known are the same as in real life. The strategy only sees
bars; sizing and risk are applied by the engine, identically for every strategy.
A position that is already open is only adjusted when the new size differs by more
than ``band`` (strategy card parameter), so tiny daily changes do not churn.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal

from crypto_intel.backtest.event_loop import EventLoop
from crypto_intel.core.clock import SimulatedClock
from crypto_intel.core.costs import CostModel
from crypto_intel.core.events import (
    Bar,
    Event,
    Fill,
    OrderIntent,
    OrderSide,
    OrderStatus,
    OrderType,
    OrderUpdate,
    RiskDecision,
    Signal,
    TargetPosition,
)
from crypto_intel.core.ledger import Ledger
from crypto_intel.core.symbol_rules import SymbolRules, floor_to_step
from crypto_intel.data.sources import HistoricalBarSource
from crypto_intel.execution.adapters.sim_broker import SimBroker
from crypto_intel.execution.oms import make_client_order_id
from crypto_intel.portfolio.sizing import SizingConfig, SizingError, size_signal
from crypto_intel.reporting.metrics import EquityPoint, TradeRecord
from crypto_intel.risk.engine import RiskEngine, RiskLimits, RiskState
from crypto_intel.risk.kill_switch import KillLevel
from crypto_intel.strategies.base import Strategy

ZERO = Decimal(0)


@dataclass(frozen=True)
class Migration:
    """``old`` stopped trading and continued as ``new``; ``ratio`` new coins per old coin."""

    old: str
    new: str
    ratio: Decimal


@dataclass
class _Trip:
    """One round trip in an instrument: from flat to flat."""

    entry_time: datetime
    risk_amount: float | None
    bought: Decimal = ZERO
    sold: Decimal = ZERO
    fees: Decimal = ZERO


@dataclass(frozen=True)
class Replay:
    """How the paper robot reuses the backtest chain (F4.11).

    * ``trade_from``: signals before it only warm the strategy up; nothing is traded;
    * ``kill_level_at``: the emergency-button level at each moment, so the risk engine
      blocks new risk exactly while the switch was on (read from the switch's log).
    """

    trade_from: datetime | None = None
    kill_level_at: Callable[[datetime], KillLevel] | None = None

    def trades_at(self, t: datetime) -> bool:
        return self.trade_from is None or t >= self.trade_from

    def kill_level(self, t: datetime) -> KillLevel:
        return self.kill_level_at(t) if self.kill_level_at is not None else KillLevel.NORMAL


@dataclass
class StrategyResult:
    ledger: Ledger
    curve: list[EquityPoint]
    signals: list[Signal]
    intents: list[OrderIntent]
    fills: list[Fill]
    trades: list[TradeRecord]
    vetoes: list[str]
    rejections: list[str]
    sizing_errors: list[str]
    log_hash: str
    same_bar_fills: int = 0
    exposure_sum: float = 0.0
    traded_notional: Decimal = field(default=ZERO)
    migrations: list[Fill] = field(default_factory=list[Fill])

    @property
    def average_exposure(self) -> float:
        """Average fraction of equity held in assets (0.03 = 3%)."""
        return self.exposure_sum / len(self.curve) if self.curve else 0.0


class _Runner:
    def __init__(  # noqa: PLR0913 - explicit dependencies, keyword-only
        self,
        *,
        strategy: Strategy,
        source: HistoricalBarSource,
        rules: Mapping[str, SymbolRules],
        costs: CostModel,
        sizing: SizingConfig,
        limits: RiskLimits,
        capital: Decimal,
        band: Decimal,
        replay: Replay | None = None,
        defer_pending: bool = True,
        migrations: Mapping[str, Migration] | None = None,
    ) -> None:
        self.strategy = strategy
        # new instrument -> the token migration that turns the old one into it
        self.migrations = {m.new: m for m in (migrations or {}).values()}
        self.migrated: list[Fill] = []
        self.defer_pending = defer_pending
        # latest signal that arrived while the instrument had an order in flight
        self.deferred: dict[str, Signal] = {}
        self.replay = replay or Replay()
        self.source = source
        self.rules = rules
        self.sizing = sizing
        self.band = band
        self.broker = SimBroker(costs, rules)
        self.costs = costs
        self.risk = RiskEngine(limits, costs)
        self.ledger = Ledger(strategy.sleeve)
        self.ledger.deposit(source.start, "USDT", capital)
        self.symbols = {inst: inst.split(":", 1)[1] for inst in source.instruments}
        self.closes: dict[str, Decimal] = {}
        self.time: datetime | None = None
        self.curve: list[EquityPoint] = []
        self.exposure_sum = 0.0
        self.day: date | None = None
        self.day_start = capital
        self.peak = capital
        self.outstanding: dict[str, str] = {}  # client order id -> instrument
        self.target_inst: dict[str, str] = {}  # target event id -> instrument
        self.decided_at: dict[str, datetime] = {}
        self.signals: list[Signal] = []
        self.intents: list[OrderIntent] = []
        self.fills: list[Fill] = []
        self.trades: list[TradeRecord] = []
        self.trips: dict[str, _Trip] = {}
        self.stops: dict[str, tuple[Decimal | None, Decimal]] = {}
        self.order_stops: dict[str, tuple[Decimal | None, Decimal]] = {}
        self.vetoes: list[str] = []
        self.rejections: list[str] = []
        self.sizing_errors: list[str] = []
        self.same_bar = 0
        self.traded = ZERO

    # -- state -----------------------------------------------------------------------

    def _prices(self) -> dict[str, Decimal]:
        return {self.ledger.base_asset(i): p for i, p in self.closes.items()}

    def _held(self, inst: str) -> Decimal:
        return self.ledger.balance(self.ledger.base_asset(inst))

    def _equity(self) -> Decimal:
        return self.ledger.equity(self._prices())

    def _mark(self) -> None:
        if self.time is None:
            return
        equity = self._equity()
        held = sum((self._held(i) * p for i, p in self.closes.items()), ZERO)
        invested = held > 0
        self.curve.append(EquityPoint(self.time, float(equity), invested=invested))
        self.exposure_sum += float(held / equity) if equity > 0 else 0.0
        self.peak = max(self.peak, equity)

    # -- handlers --------------------------------------------------------------------

    def on_bar(self, event: Event) -> list[Event]:
        if not isinstance(event, Bar):
            return []
        if self.time is not None and event.event_time != self.time:
            self._mark()
        self.time = event.event_time
        today = event.event_time.date()
        if today != self.day:
            self.day = today
            self.day_start = self._equity() if self.closes else self.day_start
        out: list[Event] = list(self.broker.on_bar(event))
        migration = self._migrate(event)
        if migration is not None:
            out.insert(0, migration)
        self.closes[event.instrument] = event.close
        signals = self.strategy.on_bar(event)
        self.signals += signals
        return [*out, *signals]

    def _migrate(self, bar: Bar) -> Fill | None:
        """A token migration (TON -> GRAM): the exchange swaps the old coin for the new one.

        Held old coins are settled at the first bar of the new coin, at the value the swap
        gives (new close x ratio) and with a market-sale fee (conservative), so the position
        never stays frozen at the old coin's last price.
        """
        m = self.migrations.get(bar.instrument)
        if m is None:
            return None
        held = self._held(m.old)
        if held <= 0:
            return None
        price = bar.close * m.ratio
        order_id = f"migration-{self.symbols.get(m.old, m.old)}-{len(self.migrated) + 1}"
        fill = Fill(
            event_id=f"fill:{order_id}",
            event_time=bar.event_time,
            available_time=bar.available_time,
            correlation_id=order_id,
            causation_id=bar.event_id,
            client_order_id=order_id,
            trade_id=order_id,
            sleeve=self.strategy.sleeve,
            instrument=m.old,
            side=OrderSide.SELL,
            quantity=held,
            price=price,
            fee=(held * price * self.costs.fees.taker).quantize(Decimal("1e-8")),
            fee_asset="USDT",
            is_maker=False,
        )
        self.decided_at[order_id] = bar.event_time
        self.closes.pop(m.old, None)
        self.migrated.append(fill)
        return fill

    def on_signal(self, event: Event) -> list[Event]:
        if (
            not isinstance(event, Signal)
            or event.instrument not in self.symbols
            or not self.replay.trades_at(event.available_time)
        ):
            return []
        if self.defer_pending and event.instrument in self.outstanding.values():
            # an order of this coin is still in flight (e.g. a buy waiting for the next
            # candle): judge the signal when it finishes, against the real position
            self.deferred[event.instrument] = event
            return []
        return self._size(event)

    def _size(self, event: Signal) -> list[Event]:
        rules = self.rules[self.symbols[event.instrument]]
        vol = event.rationale.get("vol")
        realized = Decimal(str(vol)) if isinstance(vol, float) and vol > 0 else None
        try:
            sized = size_signal(
                event,
                sleeve=self.strategy.sleeve,
                cfg=self.sizing,
                price=self.closes[event.instrument],
                equity=self._equity(),
                step_size=rules.step_size,
                realized_vol=realized,
            )
        except SizingError as exc:
            self.sizing_errors.append(f"{event.event_id}: {exc}")
            return []
        target = sized.target
        current = self._held(event.instrument)
        if target.target_qty == current:
            return []
        if current > 0 and target.target_qty > 0 and event.rationale.get("resize") == 0.0:
            return []  # the strategy keeps the size it entered with (e.g. a trailing stop)
        if target.target_qty > 0 and current > 0:
            change = abs(target.target_qty - current) / max(target.target_qty, current)
            if change <= self.band:
                return []
        self.stops[event.instrument] = (target.stop_price, self.closes[event.instrument])
        return [target]

    def on_target(self, event: Event) -> list[Event]:
        if not isinstance(event, TargetPosition):
            return []
        if event.instrument in self.outstanding.values():
            return []  # one order at a time per instrument
        self.target_inst[event.event_id] = event.instrument
        equity = self._equity()
        state = RiskState(
            price=self.closes[event.instrument],
            current_qty=self._held(event.instrument),
            sleeve_equity=equity,
            sleeve_equity_day_start=self.day_start,
            scope_equity=equity,
            scope_peak_equity=self.peak,
            kill_level=self.replay.kill_level(event.available_time),
        )
        return [self.risk.evaluate(event, state, self.rules.get(self.symbols[event.instrument]))]

    def on_decision(self, event: Event) -> list[Event]:
        if not isinstance(event, RiskDecision):
            return []
        inst = self.target_inst.pop(event.target_id)
        if not event.approved or event.adjusted_qty is None:
            reasons = "; ".join(f"{c.name}: {c.detail}" for c in event.checks if not c.passed)
            self.vetoes.append(f"{event.available_time:%Y-%m-%d} {self.symbols[inst]}: {reasons}")
            return []
        current = self._held(inst)
        rules = self.rules[self.symbols[inst]]
        delta = event.adjusted_qty - current
        side = OrderSide.BUY if delta > 0 else OrderSide.SELL
        qty = floor_to_step(abs(delta), rules.step_size)
        if qty <= 0:
            return []
        coid = make_client_order_id(self.strategy.sleeve, self.strategy.strategy_id, event.event_id)
        intent = OrderIntent(
            event_id=f"intent:{coid}",
            event_time=event.available_time,
            available_time=event.available_time,
            correlation_id=event.correlation_id,
            causation_id=event.event_id,
            client_order_id=coid,
            sleeve=self.strategy.sleeve,
            instrument=inst,
            side=side,
            order_type=OrderType.MARKET,
            quantity=qty,
            risk_decision_id=event.event_id,
        )
        self.outstanding[coid] = inst
        self.order_stops[coid] = self.stops.get(inst, (None, ZERO))
        self.decided_at[coid] = event.available_time
        self.intents.append(intent)
        return [intent]

    def on_intent(self, event: Event) -> list[Event]:
        return self.broker.submit(event) if isinstance(event, OrderIntent) else []

    def on_fill(self, event: Event) -> None:
        if not isinstance(event, Fill):
            return
        if event.event_time <= self.decided_at[event.client_order_id]:
            self.same_bar += 1
        was_flat = self._held(event.instrument) == 0
        self.ledger.apply_fill(event)
        self.fills.append(event)
        self.traded += event.notional
        self._track_trip(event, was_flat)

    def _track_trip(self, fill: Fill, was_flat: bool) -> None:
        inst = fill.instrument
        if was_flat and fill.side is OrderSide.BUY:
            # the stop that sized *this* order, not a later one
            stop, price = self.order_stops.get(fill.client_order_id, (None, ZERO))
            risk = float((price - stop) * fill.quantity) if stop is not None else None
            self.trips[inst] = _Trip(fill.event_time, risk)
        trip = self.trips.get(inst)
        if trip is None:
            return
        fee = fill.fee if fill.fee_asset == "USDT" else fill.fee * fill.price
        trip.fees += fee
        if fill.side is OrderSide.BUY:
            trip.bought += fill.notional
        else:
            trip.sold += fill.notional
        if self._held(inst) == 0:
            self.trades.append(
                TradeRecord(
                    entry_time=trip.entry_time,
                    exit_time=fill.event_time,
                    pnl=float(trip.sold - trip.bought - trip.fees),
                    entry_notional=float(trip.bought),
                    exit_notional=float(trip.sold),
                    costs=float(trip.fees),
                    risk_amount=trip.risk_amount,
                )
            )
            del self.trips[inst]

    def on_update(self, event: Event) -> list[Event]:
        if not isinstance(event, OrderUpdate):
            return []
        if event.status is OrderStatus.REJECTED:
            self.rejections.append(f"{event.client_order_id}: {event.reason or '?'}")
        if not event.status.is_final:
            return []
        inst = self.outstanding.pop(event.client_order_id, None)
        if inst is None or inst in self.outstanding.values() or inst not in self.deferred:
            return []
        signal = self.deferred.pop(inst)
        now = event.available_time
        if now >= signal.valid_until:
            return []  # it expired while the order was in flight
        # the decision is taken now, so the signal is dated now (never in the past)
        return self.on_signal(signal.model_copy(update={"event_time": now, "available_time": now}))

    def run(self) -> StrategyResult:
        loop = EventLoop(SimulatedClock(self.source.start))
        loop.subscribe(Bar, self.on_bar)
        loop.subscribe(Signal, self.on_signal)
        loop.subscribe(TargetPosition, self.on_target)
        loop.subscribe(RiskDecision, self.on_decision)
        loop.subscribe(OrderIntent, self.on_intent)
        loop.subscribe(Fill, self.on_fill)
        loop.subscribe(OrderUpdate, self.on_update)
        loop.add_source(self.source)
        loop.run()
        self._mark()
        return StrategyResult(
            ledger=self.ledger,
            curve=self.curve,
            signals=self.signals,
            intents=self.intents,
            fills=self.fills,
            trades=self.trades,
            vetoes=self.vetoes,
            rejections=self.rejections,
            sizing_errors=self.sizing_errors,
            log_hash=loop.log_hash(),
            same_bar_fills=self.same_bar,
            exposure_sum=self.exposure_sum,
            traded_notional=self.traded,
            migrations=self.migrated,
        )


def run_strategy(  # noqa: PLR0913 - explicit dependencies, keyword-only
    strategy: Strategy,
    *,
    source: HistoricalBarSource,
    rules: Mapping[str, SymbolRules],
    costs: CostModel,
    sizing: SizingConfig,
    limits: RiskLimits,
    capital: Decimal,
    band: Decimal = Decimal("0.25"),
    replay: Replay | None = None,
    defer_pending: bool = True,
    migrations: Mapping[str, Migration] | None = None,
) -> StrategyResult:
    missing = sorted(s for s in (i.split(":", 1)[1] for i in source.instruments) if s not in rules)
    if missing:
        raise ValueError(f"sem regras de negociação para {missing}")
    return _Runner(
        strategy=strategy,
        source=source,
        rules=rules,
        costs=costs,
        sizing=sizing,
        limits=limits,
        capital=capital,
        band=band,
        replay=replay,
        defer_pending=defer_pending,
        migrations=migrations,
    ).run()
