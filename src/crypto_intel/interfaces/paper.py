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
   write ``status.json`` (equity, positions, days running, rounds per day);
6. drift monitor (F4.10): a strategy far outside the bands of its own backtest is
   paused from that moment (opens nothing new); the pause is kept as a time interval, so
   the next replays see it at the same instant and stay deterministic;
7. stress test (F4.09): what the whole paper portfolio would lose, right now, in each
   SPEC section 11 scenario (BTC -30%, altcoins -50%, all -30%, USDT depeg...);
8. on the first round of each new day (UTC, 21h in Brasília) send the daily summary;
9. append one line to ``history.jsonl`` (the final report of the 14 days reads it).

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
from zoneinfo import ZoneInfo

import polars as pl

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
from crypto_intel.execution.oms import (
    ManagedOrder,
    OrderManager,
    OrderStateError,
    make_client_order_id,
)
from crypto_intel.execution.order_journal import OrderJournal
from crypto_intel.portfolio.sizing import SizingConfig
from crypto_intel.risk.auto_kill import AutoKillMonitor
from crypto_intel.risk.drift import (
    MIN_BACKTEST_TRADES,
    DriftBands,
    Pauses,
    drift_reasons,
    load_bands,
)
from crypto_intel.risk.engine import RiskLimits
from crypto_intel.risk.kill_switch import KillLevel, KillSwitch, level_timeline
from crypto_intel.risk.stress import StressResult, stress_portfolio, worst
from crypto_intel.strategies.base import Strategy

EXCHANGE = "BINANCE"
SESSION_FILE = "session.json"
STATUS_FILE = "status.json"
ORDERS_FILE = "orders.json"
HISTORY_FILE = "history.jsonl"  # one line per round, only grows (final report)
BANDS_FILE = "bands.json"  # drift bands per strategy (ci paper faixas)
PAUSES_FILE = "paused.json"  # drift pauses per strategy (only grows; resume sets an end)
BAND_LOOKBACK = timedelta(days=365)  # backtest window for the bands, before the start
# The 14-day training (started 15/12) replays with the old behaviour: a signal that arrives
# while the coin has an order in flight is dropped. Changing it now would rewrite orders
# already recorded (a divergence). Switch to True when a new training starts (after 29/12).
PAPER_DEFER_PENDING = False
WARMUP_FACTOR = 2  # replay twice the strategy's warm-up before the start
DATA_GRACE = timedelta(minutes=10)  # a candle may arrive this late after closing
TRAINING_DAYS = 14  # DECISIONS_LOG #18
BRT = ZoneInfo("America/Sao_Paulo")
ROUNDS_KEPT = 7  # days of round counters kept in status.json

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
    paused: list[str] = field(default_factory=list[str])  # reasons, empty = not paused
    balances: dict[str, Decimal] = field(default_factory=dict[str, Decimal])  # ledger, nonzero


@dataclass
class TickReport:
    at: datetime
    statuses: list[StrategyStatus] = field(default_factory=list[StrategyStatus])
    new_fills: list[Fill] = field(default_factory=list[Fill])
    new_orders: int = 0
    data_errors: list[str] = field(default_factory=list[str])
    divergences: list[str] = field(default_factory=list[str])
    new_pauses: list[str] = field(default_factory=list[str])
    stress: list[StressResult] = field(default_factory=list[StressResult])
    stress_error: str | None = None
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
        bands = load_bands(session_dir(self.root) / BANDS_FILE)
        pauses = Pauses(session_dir(self.root) / PAUSES_FILE)
        for strat in self.strategies:
            try:
                result = self._replay(strat, session, now, pauses.timeline(strat.key, timeline))
            except Exception as exc:
                report.data_errors.append(f"{strat.key}: {exc}")
                continue
            self._sync(oms, result, report, owner_prefix(strat))
            self._check_drift(strat, result, session, now, bands.get(strat.key), pauses, report)
            report.statuses.append(self._status(strat, result, pauses.reasons(strat.key)))
        if report.divergences:
            self.monitor.check_reconciliation(report.divergences)
        self._stress(report)
        report.kill_level = int(self.switch.level)
        self._save_book(oms)
        status = self._write_status(session, report)
        self._append_history(report)
        self._tell(report)
        self._daily(status)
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

    def _stress(self, report: TickReport) -> None:
        """Stress test of all strategies together, with the newest close of each coin."""
        quote = "USDT"
        cash = sum((s.balances.get(quote, Decimal(0)) for s in report.statuses), Decimal(0))
        holdings: dict[str, Decimal] = {}
        for s in report.statuses:
            for asset, qty in s.balances.items():
                if asset != quote:
                    holdings[asset] = holdings.get(asset, Decimal(0)) + qty
        prices: dict[str, Decimal] = {}
        for asset in holdings:
            price = latest_close(self.root, instrument_id(EXCHANGE, f"{asset}{quote}"), report.at)
            if price is not None:
                prices[asset] = price
        try:
            report.stress = stress_portfolio(cash, holdings, prices)
        except ValueError as exc:  # a coin without price: say so, never guess
            report.stress_error = str(exc)

    def _check_drift(
        self,
        strat: PaperStrategy,
        result: StrategyResult,
        session: Session,
        now: datetime,
        bands: DriftBands | None,
        pauses: Pauses,
        report: TickReport,
    ) -> None:
        """Pause the strategy from ``now`` on if it left its bands (since start or resume)."""
        if bands is None or pauses.is_paused(strat.key):
            return
        resumed = pauses.last_end(strat.key)
        since = max(session.start, resumed) if resumed is not None else session.start
        equity = [p.equity for p in result.curve if p.time >= since]
        pnls = [t.pnl for t in result.trades if t.entry_time >= since]
        days = (now - since).total_seconds() / 86400
        reasons = drift_reasons(bands, equity, pnls, days)
        if reasons and pauses.pause(strat.key, now, reasons):
            report.new_pauses.append(f"{strat.key}: " + "; ".join(reasons))

    def history_bands(self, strat: PaperStrategy, session: Session) -> DriftBands | str:
        """Bands from a backtest of the year before the start (F4.10), or why there are none.

        Same chain as the paper replay, on local candles only (``ci paper faixas`` fetches
        the missing ones first); nothing after the start is used.
        """
        begin = session.start - BAND_LOOKBACK
        warm = strat.interval.duration * (strat.warmup_bars * WARMUP_FACTOR)
        source = HistoricalBarSource(
            strat.instruments, strat.interval, begin - warm, session.start, self.root
        )
        risk = Decimal(str(self.project.capital.risco_maximo_por_trade))
        result = run_strategy(
            strat.make(),
            source=source,
            rules=self.rules,
            costs=self.costs,
            sizing=SizingConfig.from_project(self.project, risk_per_trade=risk),
            limits=RiskLimits.from_project(self.project, max_trade_risk=risk),
            capital=strat.capital,
            replay=Replay(trade_from=begin),
        )
        curve = [p for p in result.curve if p.time >= begin]
        if not curve:
            return "sem velas guardadas no ano antes do início"
        days = (curve[-1].time - curve[0].time).total_seconds() / 86400
        if days < BAND_LOOKBACK.days * 0.9:
            return f"só {days:.0f} dias de velas no ano antes do início (precisa de 329)"
        pnls = [t.pnl for t in result.trades if t.entry_time >= begin]
        if len(pnls) < MIN_BACKTEST_TRADES:
            return (
                f"só {len(pnls)} operações no backtest de um ano (precisa de"
                f" {MIN_BACKTEST_TRADES}): pouco para tirar faixas"
            )
        return DriftBands.from_backtest([p.equity for p in curve], pnls, days)

    def fetch_history(self, strat: PaperStrategy, session: Session) -> list[str]:
        """Download the candles the band backtest needs (public API). Returns failures."""
        warm = strat.interval.duration * (strat.warmup_bars * WARMUP_FACTOR)
        lookback = self.clock.now() - (session.start - BAND_LOOKBACK - warm)
        errors: list[str] = []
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
                errors.append(f"{symbol} {strat.interval.value}: {type(exc).__name__}")
        return errors

    def _replay(
        self,
        strat: PaperStrategy,
        session: Session,
        now: datetime,
        timeline: Callable[[datetime], KillLevel],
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
            # keeps the replay identical to the orders already recorded in this training;
            # the fix of signals lost while an order is in flight comes after it (29/12)
            defer_pending=PAPER_DEFER_PENDING,
        )

    def _sync(
        self, oms: OrderManager, result: StrategyResult, report: TickReport, prefix: str
    ) -> None:
        """Make the journal match the replay; anything that does not fit is a divergence."""
        replayed = {i.client_order_id for i in result.intents}
        for coid in oms.orders:
            if coid.startswith(prefix) and coid not in replayed:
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
        report.divergences.extend(check_fills(oms, result, prefix))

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

    def _status(
        self, strat: PaperStrategy, result: StrategyResult, paused: list[str]
    ) -> StrategyStatus:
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
            paused=paused,
            balances={a: q for a, q in result.ledger.balances.items() if q},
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

    def _status_path(self) -> Path:
        return session_dir(self.root) / STATUS_FILE

    def _save_status(self, status: dict[str, Any]) -> None:
        atomic_write(
            self._status_path(),
            lambda p: p.write_text(json.dumps(status, ensure_ascii=False, indent=1), "utf-8"),
        )

    def _write_status(self, session: Session, report: TickReport) -> dict[str, Any]:
        path = self._status_path()
        previous: dict[str, Any] = {}
        if path.is_file():
            previous = json.loads(path.read_text(encoding="utf-8"))
        today = report.at.date().isoformat()
        days = set(previous.get("days_running", []))
        if report.ok:
            days.add(today)
        rounds: dict[str, dict[str, int]] = dict(previous.get("rounds", {}))
        count = dict(rounds.get(today, {"ok": 0, "problems": 0}))
        count["ok" if report.ok else "problems"] += 1
        rounds[today] = count
        rounds = {d: rounds[d] for d in sorted(rounds)[-ROUNDS_KEPT:]}
        status: dict[str, Any] = {
            "updated": report.at.isoformat(),
            "start": session.start.isoformat(),
            "ok": report.ok,
            "kill_level": report.kill_level,
            "days_running": sorted(days),
            "rounds": rounds,
            # divergences ever seen (the serious failure of DECISIONS_LOG #17)
            "serious_failures": int(previous.get("serious_failures", 0)) + len(report.divergences),
            # the first round ever only marks the day; summaries start on the next day
            "last_summary": previous.get("last_summary", today),
            "strategies": [
                {
                    "key": s.key,
                    "equity": str(s.equity),
                    "capital": str(s.capital),
                    "positions": {k: str(v) for k, v in s.positions.items()},
                    "trades": s.trades,
                    "fills": s.fills,
                    "last_bar": s.last_bar.isoformat() if s.last_bar else None,
                    "paused": s.paused,
                }
                for s in report.statuses
            ],
            "problems": report.data_errors + report.divergences,
            "stress": [
                {
                    "key": r.key,
                    "label": r.label,
                    "loss": str(r.loss),
                    "share": str(r.share),
                    "market": r.market,
                }
                for r in report.stress
            ],
            "stress_error": report.stress_error,
        }
        self._save_status(status)
        return status

    def _append_history(self, report: TickReport) -> None:
        line = {
            "at": report.at.isoformat(),
            "ok": report.ok,
            "kill_level": report.kill_level,
            "new_orders": report.new_orders,
            "new_fills": len(report.new_fills),
            "data_errors": report.data_errors,
            "divergences": report.divergences,
            "new_pauses": report.new_pauses,
            "stress_worst": _worst_line(report.stress),
            "equity": {s.key: str(s.equity) for s in report.statuses},
            "trades": {s.key: s.trades for s in report.statuses},
        }
        path = session_dir(self.root) / HISTORY_FILE
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(line, ensure_ascii=False) + "\n")

    def _daily(self, status: dict[str, Any]) -> None:
        """Send the daily summary on the first round of a new (UTC) day, once."""
        today = datetime.fromisoformat(status["updated"]).date().isoformat()
        if self.notify is None or status["last_summary"] >= today:
            return
        text = daily_summary(status, since=status["last_summary"], until=today)
        try:
            self.notify(text)
        except Exception:  # a failed message never stops the robot; try next round
            return
        status["last_summary"] = today
        self._save_status(status)

    def _tell(self, report: TickReport) -> None:
        if self.notify is None:
            return
        for pause in report.new_pauses:
            key, why = pause.split(": ", 1)
            try:
                self.notify(
                    f"⏸️ Treino: estratégia {key} pausada pelo monitor de desvio ({why})."
                    " Ela não abre nada novo; o que já tem continua sendo cuidado."
                    f" Para voltar: uv run ci paper retomar {key}"
                )
            except Exception:  # a failed message never stops the robot
                break
        if not report.new_fills:
            return
        lines = ["🤖 Treino (dinheiro de mentira): novas operações simuladas"]
        for f in report.new_fills:
            side = "compra" if f.side.value == "BUY" else "venda"
            lines.append(f"• {side} de {f.quantity} {f.instrument.split(':')[-1]} a {f.price}")
        try:
            self.notify("\n".join(lines))
        except Exception:  # a failed message never stops the robot
            return


def latest_close(root: Path, instrument: str, now: datetime) -> Decimal | None:
    """Close of the newest candle of ``instrument`` closed by ``now`` (1h, 4h or 1d)."""
    found: list[tuple[datetime, float]] = []
    for interval in (BarInterval.H1, BarInterval.H4, BarInterval.D1):
        bars = load_bars(instrument, interval, root)
        if bars.height:
            bars = bars.filter(pl.col("open_time") + interval.duration <= now)
        if bars.height:
            row = bars.sort("open_time").tail(1).row(0, named=True)
            found.append((row["open_time"] + interval.duration, float(row["close"])))
    return Decimal(str(max(found)[1])) if found else None


def _worst_line(results: list[StressResult]) -> dict[str, str] | None:
    w = worst(results)
    return {"key": w.key, "loss": str(w.loss), "share": str(w.share)} if w else None


def stress_lines(status: dict[str, Any]) -> list[str]:
    """Plain pt-BR lines of the stress test kept in ``status.json`` (summary and status)."""
    if status.get("stress_error"):
        return [f"⚠️ Teste de estresse não calculado: {status['stress_error']}"]
    rows: list[dict[str, Any]] = status.get("stress", [])
    if not rows:
        return []
    market = [r for r in rows if r.get("market", True)]
    lines = ["Teste de estresse (quanto o treino perderia se acontecesse agora):"]
    for r in market:
        loss, share = Decimal(r["loss"]), Decimal(r["share"]) * 100
        lines.append(f"  • {r['label']}: -{loss:.2f} USDT ({share:.1f}%)")
    for r in rows:
        if not r.get("market", True):
            lines.append(f"  • {r['label']}")
    if market:
        w = max(market, key=lambda r: Decimal(r["loss"]))
        lines.append(
            f"  Pior caso: {w['label']}, -{Decimal(w['loss']):.2f} USDT"
            f" ({Decimal(w['share']) * 100:.1f}%)"
        )
    return lines


def owner_prefix(strat: PaperStrategy) -> str:
    """Start of the client order ids of one strategy (``{sleeve}-{strategy}-``): two
    strategies may share a sleeve, so orders are told apart by strategy, not sleeve."""
    made = strat.make()
    coid = make_client_order_id(made.sleeve, made.strategy_id, "owner")
    return coid.rsplit("-", 1)[0] + "-"


def check_fills(oms: OrderManager, result: StrategyResult, prefix: str) -> list[str]:
    """Hourly check: the order journal must hold exactly the replay's fills and position.

    Per order, the executions recorded (ids and quantity) must be the replay's. Per pair,
    the journal's buys minus sells, minus fees paid in the coin itself, must equal what the
    replay's ledger holds. Anything else is a divergence (emergency button, level 2).
    """
    diffs: list[str] = []
    by_order: dict[str, list[Fill]] = {}
    for f in result.fills:
        by_order.setdefault(f.client_order_id, []).append(f)
    net: dict[str, Decimal] = {}
    for coid, order in sorted(oms.orders.items()):
        if not coid.startswith(prefix):
            continue
        fills = by_order.get(coid, [])
        ids = {f.trade_id for f in fills}
        qty = sum((f.quantity for f in fills), Decimal(0))
        if order.trade_ids != ids or order.filled_qty != qty:
            diffs.append(
                f"{coid}: registro com {order.filled_qty} executado"
                f" ({len(order.trade_ids)} execuções), recálculo com {qty} ({len(ids)})"
            )
        inst = order.intent.instrument
        sign = 1 if order.intent.side.value == "BUY" else -1
        net[inst] = net.get(inst, Decimal(0)) + sign * order.filled_qty
    for f in result.fills:
        if f.fee_asset == result.ledger.base_asset(f.instrument):
            net[f.instrument] = net.get(f.instrument, Decimal(0)) - f.fee
    for inst, qty in sorted(net.items()):
        held = result.ledger.balance(result.ledger.base_asset(inst))
        if qty != held:
            diffs.append(f"posição em {inst.split(':')[-1]}: registro {qty}, recálculo {held}")
    return diffs


def _floor(t: datetime, interval: BarInterval) -> datetime:
    """Open time of the candle in progress at ``t`` (candles are aligned to UTC epoch)."""
    step = int(interval.duration.total_seconds())
    epoch = int(t.timestamp())
    return datetime.fromtimestamp(epoch - epoch % step, tz=t.tzinfo)


def daily_summary(
    status: dict[str, Any], since: str | None = None, until: str | None = None
) -> str:
    """Plain-language summary of the training, from ``status.json`` (sent to Telegram).

    Rounds are counted for the UTC days in ``[since, until)``: the automatic summary goes
    out on the first round of a new day and covers the whole days before it, so each
    round lands in exactly one summary (the sending round belongs to the next one).
    """
    days = len(status.get("days_running", []))
    lines = [
        "📊 Treino (dinheiro de mentira): resumo do dia",
        f"Dias com o robô rodando sem problema: {days} de {TRAINING_DAYS}",
    ]
    rounds: dict[str, dict[str, int]] = status.get("rounds", {})
    counted = [
        c
        for d, c in rounds.items()
        if (since is None or d >= since) and (until is None or d < until)
    ]
    ok = sum(c.get("ok", 0) for c in counted)
    bad = sum(c.get("problems", 0) for c in counted)
    if counted:
        label = "Rodadas no dia" if until is not None else "Rodadas desde o último resumo"
        lines.append(f"{label}: {ok + bad} ({ok} ok, {bad} com problema)")
    for s in status.get("strategies", []):
        equity, capital = Decimal(s["equity"]), Decimal(s["capital"])
        change = (equity / capital - 1) * 100 if capital else Decimal(0)
        pos = ", ".join(f"{k.split(':')[-1]} {v}" for k, v in s["positions"].items()) or "nenhuma"
        lines.append(
            f"• {s['key']}: {equity:.2f} USDT ({change:+.2f}%), posições: {pos},"
            f" operações fechadas: {s['trades']}"
        )
        if s.get("paused"):
            lines.append(f"  ⏸️ pausada pelo monitor de desvio: {'; '.join(s['paused'])}")
    serious = int(status.get("serious_failures", 0))
    if "start" in status:
        end = datetime.fromisoformat(str(status["start"])) + timedelta(days=TRAINING_DAYS)
        lines.append(
            f"Critério: {days} de {TRAINING_DAYS} dias contados; falhas graves desde o início:"
            f" {serious}; 14 dias completos em {end.astimezone(BRT):%d/%m %H:%M}"
        )
    lines.extend(stress_lines(status))
    level = int(status.get("kill_level", 0))
    lines.append(
        "Botão de emergência: normal (nível 0)"
        if level == 0
        else f"⚠️ Botão de emergência no nível {level}: nada de risco novo"
    )
    problems: list[str] = status.get("problems", [])
    lines.append(
        "Última rodada: sem problemas"
        if not problems
        else "⚠️ Problemas na última rodada: " + "; ".join(problems[:3])
    )
    return "\n".join(lines)
