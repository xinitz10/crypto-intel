"""Paper robot (F4.11): the strategies trade with simulated money on live Binance data.

How it works, in one sentence: every tick replays the whole paper session through the
exact backtest chain (bar -> strategy -> sizing -> risk -> order -> simulated fill ->
ledger), from a fixed start, with the bars that have arrived so far. Because the chain is
deterministic, a restart (PC turned off, crash) simply replays again and lands on the same
state: there is no in-memory state to lose (DECISIONS_LOG #17).

Each tick:

1. fetch the closed candles still missing (public REST API); failures feed the
   "exchange errors" trigger of the emergency button;
2. check that the newest candle arrived (the "late data" trigger);
3. replay each strategy from ``start - warm-up``; signals before ``start`` only warm the
   strategy up, and the emergency-button level at each moment comes from its log;
4. compare the replay with the order journal: an order recorded earlier must come out
   identical; anything else is a divergence (the reconciliation trigger, level 2);
5. record the new orders and fills (journal + file), tell Telegram about new fills, and
   write ``status.json`` (equity, positions, days running).

Fills are simulated (SimBroker: next candle's open, half the spread, slippage, taker fee).
Nothing is sent to any exchange here.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

from crypto_intel.backtest.strategy_runner import Replay, StrategyResult, run_strategy
from crypto_intel.core.clock import Clock, ensure_utc
from crypto_intel.core.config import ProjectConfig
from crypto_intel.core.costs import CostModel
from crypto_intel.core.events import BarInterval, Fill, OrderStatus, OrderUpdate
from crypto_intel.core.market import instrument_id
from crypto_intel.core.symbol_rules import SymbolRules
from crypto_intel.data.connectors.binance_market import BinanceMarketClient
from crypto_intel.data.ingest.binance_vision import load_bars
from crypto_intel.data.ingest.live import repair_gaps
from crypto_intel.data.sources import HistoricalBarSource
from crypto_intel.data.storage import atomic_write
from crypto_intel.execution.oms import ManagedOrder, OrderManager, OrderStateError
from crypto_intel.execution.order_journal import OrderJournal
from crypto_intel.portfolio.sizing import SizingConfig
from crypto_intel.risk.auto_kill import AutoKillMonitor
from crypto_intel.risk.engine import RiskLimits
from crypto_intel.risk.kill_switch import KillSwitch, level_timeline
from crypto_intel.strategies.base import Strategy

EXCHANGE = "BINANCE"
SESSION_FILE = "session.json"
STATUS_FILE = "status.json"
ORDERS_FILE = "orders.json"
WARMUP_FACTOR = 2  # replay twice the strategy's warm-up before the start
DATA_GRACE = timedelta(minutes=10)  # a candle may arrive this late after closing

Notifier = Callable[[str], None]


@dataclass(frozen=True)
class PaperStrategy:
    key: str
    make: Callable[[], Strategy]
    interval: BarInterval
    symbols: tuple[str, ...]
    capital: Decimal
    warmup_bars: int

    @property
    def instruments(self) -> list[str]:
        return [instrument_id(EXCHANGE, s) for s in self.symbols]


@dataclass
class StrategyStatus:
    key: str
    equity: Decimal
    capital: Decimal
    positions: dict[str, Decimal]
    trades: int
    fills: int
    last_bar: datetime | None


@dataclass
class TickReport:
    at: datetime
    statuses: list[StrategyStatus] = field(default_factory=list[StrategyStatus])
    new_fills: list[Fill] = field(default_factory=list[Fill])
    new_orders: int = 0
    data_errors: list[str] = field(default_factory=list[str])
    divergences: list[str] = field(default_factory=list[str])
    kill_level: int = 0

    @property
    def ok(self) -> bool:
        return not self.data_errors and not self.divergences


@dataclass(frozen=True)
class Session:
    start: datetime
    created: datetime

    def to_json(self) -> dict[str, str]:
        return {"start": self.start.isoformat(), "created": self.created.isoformat()}

    @classmethod
    def from_json(cls, raw: dict[str, Any]) -> Session:
        return cls(
            start=ensure_utc(datetime.fromisoformat(str(raw["start"]))),
            created=ensure_utc(datetime.fromisoformat(str(raw["created"]))),
        )


def session_dir(root: Path) -> Path:
    return root / "paper"


def load_session(root: Path) -> Session | None:
    path = session_dir(root) / SESSION_FILE
    if not path.is_file():
        return None
    return Session.from_json(json.loads(path.read_text(encoding="utf-8")))


def start_session(root: Path, clock: Clock) -> tuple[Session, bool]:
    """Create the session once (start = the current hour). Returns (session, created)."""
    existing = load_session(root)
    if existing is not None:
        return existing, False
    now = clock.now()
    session = Session(start=now.replace(minute=0, second=0, microsecond=0), created=now)
    path = session_dir(root) / SESSION_FILE
    atomic_write(path, lambda p: p.write_text(json.dumps(session.to_json()), encoding="utf-8"))
    return session, True


@dataclass
class PaperRobot:
    root: Path
    clock: Clock
    market: BinanceMarketClient
    switch: KillSwitch
    monitor: AutoKillMonitor
    strategies: Sequence[PaperStrategy]
    project: ProjectConfig
    costs: CostModel
    rules: dict[str, SymbolRules]
    journal: OrderJournal | None = None
    notify: Notifier | None = None
    download: bool = True

    # -- public ----------------------------------------------------------------------

    def tick(self) -> TickReport:
        session = load_session(self.root)
        if session is None:
            raise RuntimeError("treino não iniciado: rode antes  ci paper iniciar")
        now = self.clock.now()
        report = TickReport(at=now)
        if self.download:
            self._refresh_data(report)
        self._check_freshness(report)
        oms = self._load_book()
        timeline = level_timeline(self.switch.history())
        for strat in self.strategies:
            try:
                result = self._replay(strat, session, now, timeline)
            except Exception as exc:
                report.data_errors.append(f"{strat.key}: {exc}")
                continue
            report.statuses.append(self._status(strat, result))
            self._sync(oms, result, report)
        if report.divergences:
            self.monitor.check_reconciliation(report.divergences)
        report.kill_level = int(self.switch.level)
        self._save_book(oms)
        self._write_status(session, report)
        self._tell(report)
        return report

    # -- steps -----------------------------------------------------------------------

    def _refresh_data(self, report: TickReport) -> None:
        for strat in self.strategies:
            lookback = strat.interval.duration * (strat.warmup_bars * WARMUP_FACTOR + 2)
            for symbol in strat.symbols:
                try:
                    repair_gaps(
                        self.market,
                        self.clock,
                        symbol,
                        interval=strat.interval,
                        lookback=lookback,
                        root=self.root,
                    )
                except Exception as exc:
                    report.data_errors.append(f"{symbol} {strat.interval.value}: {exc}")
                    self.monitor.record_exchange_call(ok=False, detail=type(exc).__name__)
                else:
                    self.monitor.record_exchange_call(ok=True)

    def _check_freshness(self, report: TickReport) -> None:
        now = self.clock.now()
        for strat in self.strategies:
            step = strat.interval.duration
            expected_open = _floor(now, strat.interval) - step
            expected_close = expected_open + step
            if now - expected_close < DATA_GRACE:
                expected_open -= step  # the newest candle may still be on its way
                expected_close -= step
            for inst in strat.instruments:
                bars = load_bars(inst, strat.interval, self.root)
                newest = bars["open_time"].max() if bars.height else None
                if isinstance(newest, datetime) and newest >= expected_open:
                    continue
                trig = self.monitor.check_data(f"{inst} {strat.interval.value}", expected_close)
                if trig is not None:
                    report.data_errors.append(trig.reason)

    def _replay(
        self,
        strat: PaperStrategy,
        session: Session,
        now: datetime,
        timeline: Callable[[datetime], Any],
    ) -> StrategyResult:
        warm = strat.interval.duration * (strat.warmup_bars * WARMUP_FACTOR)
        # only candles that have closed: open_time < start of the candle in progress
        source = HistoricalBarSource(
            strat.instruments,
            strat.interval,
            session.start - warm,
            _floor(now, strat.interval),
            self.root,
        )
        risk = Decimal(str(self.project.capital.risco_maximo_por_trade))
        return run_strategy(
            strat.make(),
            source=source,
            rules=self.rules,
            costs=self.costs,
            sizing=SizingConfig.from_project(self.project, risk_per_trade=risk),
            limits=RiskLimits.from_project(self.project, max_trade_risk=risk),
            capital=strat.capital,
            replay=Replay(trade_from=session.start, kill_level_at=timeline),
        )

    def _sync(self, oms: OrderManager, result: StrategyResult, report: TickReport) -> None:
        """Make the journal match the replay; anything that does not fit is a divergence."""
        replayed = {i.client_order_id for i in result.intents}
        sleeve = result.ledger.sleeve
        for coid, order in oms.orders.items():
            if order.intent.sleeve is sleeve and coid not in replayed:
                report.divergences.append(f"{coid}: registrada antes, não aparece mais")
        fills_by_order: dict[str, list[Fill]] = {}
        for f in result.fills:
            fills_by_order.setdefault(f.client_order_id, []).append(f)
        rejected = {r.split(":", 1)[0] for r in result.rejections}
        for intent in result.intents:
            try:
                order, created = oms.register(intent)
            except OrderStateError as exc:
                report.divergences.append(str(exc))
                continue
            if created:
                report.new_orders += 1
                self._record(order, "simulada: registrada")
            try:
                applied = self._apply(oms, order, fills_by_order.get(intent.client_order_id, []))
                if intent.client_order_id in rejected and order.status is OrderStatus.NEW:
                    oms.apply_update(self._update(order, OrderStatus.REJECTED))
                    self._record(order, "simulada: recusada")
            except OrderStateError as exc:
                report.divergences.append(str(exc))
                continue
            if applied:
                report.new_fills += applied
                self._record(order, "simulada: executada")

    def _apply(self, oms: OrderManager, order: ManagedOrder, fills: list[Fill]) -> list[Fill]:
        """Apply the fills not counted yet; returns them."""
        applied: list[Fill] = []
        for f in fills:
            if f.trade_id in order.trade_ids:
                continue
            if order.status is OrderStatus.NEW:
                oms.apply_update(self._update(order, OrderStatus.ACCEPTED))
            oms.apply_fill(f)
            done = order.filled_qty == order.intent.quantity
            status = OrderStatus.FILLED if done else OrderStatus.PARTIALLY_FILLED
            oms.apply_update(self._update(order, status))
            applied.append(f)
        return applied

    def _update(self, order: ManagedOrder, status: OrderStatus) -> OrderUpdate:
        now = self.clock.now()
        coid = order.intent.client_order_id
        return OrderUpdate(
            event_id=f"paper:{coid}:{status.value}:{order.filled_qty}",
            event_time=now,
            available_time=now,
            client_order_id=coid,
            status=status,
            filled_qty=order.filled_qty,
        )

    def _status(self, strat: PaperStrategy, result: StrategyResult) -> StrategyStatus:
        positions: dict[str, Decimal] = {}
        for inst in strat.instruments:
            qty = result.ledger.balance(result.ledger.base_asset(inst))
            if qty:
                positions[inst] = qty
        last = result.curve[-1] if result.curve else None
        return StrategyStatus(
            key=strat.key,
            equity=Decimal(str(last.equity)) if last else strat.capital,
            capital=strat.capital,
            positions=positions,
            trades=len(result.trades),
            fills=len(result.fills),
            last_bar=last.time if last else None,
        )

    # -- persistence -----------------------------------------------------------------

    def _orders_path(self) -> Path:
        return session_dir(self.root) / ORDERS_FILE

    def _load_book(self) -> OrderManager:
        if self.journal is not None:
            return self.journal.load()
        path = self._orders_path()
        return OrderManager.load(path) if path.is_file() else OrderManager()

    def _save_book(self, oms: OrderManager) -> None:
        oms.save(self._orders_path())

    def _record(self, order: ManagedOrder, event: str) -> None:
        if self.journal is not None:
            self.journal.record(order, self.clock.now(), event)

    def _write_status(self, session: Session, report: TickReport) -> None:
        path = session_dir(self.root) / STATUS_FILE
        previous: dict[str, Any] = {}
        if path.is_file():
            previous = json.loads(path.read_text(encoding="utf-8"))
        days = set(previous.get("days_running", []))
        if report.ok:
            days.add(report.at.date().isoformat())
        status = {
            "updated": report.at.isoformat(),
            "start": session.start.isoformat(),
            "ok": report.ok,
            "kill_level": report.kill_level,
            "days_running": sorted(days),
            "strategies": [
                {
                    "key": s.key,
                    "equity": str(s.equity),
                    "capital": str(s.capital),
                    "positions": {k: str(v) for k, v in s.positions.items()},
                    "trades": s.trades,
                    "fills": s.fills,
                    "last_bar": s.last_bar.isoformat() if s.last_bar else None,
                }
                for s in report.statuses
            ],
            "problems": report.data_errors + report.divergences,
        }
        atomic_write(
            path,
            lambda p: p.write_text(json.dumps(status, ensure_ascii=False, indent=1), "utf-8"),
        )

    def _tell(self, report: TickReport) -> None:
        if self.notify is None or not report.new_fills:
            return
        lines = ["🤖 Treino (dinheiro de mentira): novas operações simuladas"]
        for f in report.new_fills:
            side = "compra" if f.side.value == "BUY" else "venda"
            lines.append(f"• {side} de {f.quantity} {f.instrument.split(':')[-1]} a {f.price}")
        try:
            self.notify("\n".join(lines))
        except Exception:  # a failed message never stops the robot
            return


def _floor(t: datetime, interval: BarInterval) -> datetime:
    """Open time of the candle in progress at ``t`` (candles are aligned to UTC epoch)."""
    step = int(interval.duration.total_seconds())
    epoch = int(t.timestamp())
    return datetime.fromtimestamp(epoch - epoch % step, tz=t.tzinfo)
