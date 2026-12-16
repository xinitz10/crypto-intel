"""A signal that arrives while the coin's order is still in flight is not lost (simulator fix).

Bars of one day arrive in instrument order, so a decision taken on the BTC candle can
come before the ETH fill of the same instant. Before the fix, an exit decided then saw a
zero position (the buy not filled yet) and was dropped for good.
"""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from datetime import timedelta
from decimal import Decimal
from pathlib import Path

from crypto_intel.backtest.strategy_runner import StrategyResult, run_strategy
from crypto_intel.core.config import load_config
from crypto_intel.core.costs import CostModel, load_fee_schedule
from crypto_intel.core.events import Bar, BarInterval, Direction, Signal, SleeveId
from crypto_intel.core.symbol_rules import for_history
from crypto_intel.data.ingest.binance_market import latest_symbol_rules
from crypto_intel.data.sources import HistoricalBarSource
from crypto_intel.portfolio.sizing import SizingConfig
from crypto_intel.risk.engine import RiskLimits
from tests.integration.test_m1 import END, FEES, ROOT, START, setup_data

ETH = "BINANCE:ETHUSDT"
BTC = "BINANCE:BTCUSDT"


@dataclass
class BuyThenExitOnBtc:
    """Buys ETH on its candle of day 10; decides to leave on the BTC candle of day 11."""

    strategy_id: str = "scripted"
    version: str = "1"
    sleeve: SleeveId = SleeveId.MEDIUM
    sent: list[str] = field(default_factory=list[str])

    def _signal(self, bar: Bar, direction: Direction) -> Signal:
        t = bar.available_time
        close = bar.close
        return Signal(
            event_id=f"s:{direction.value}:{t:%Y%m%d}",
            event_time=t,
            available_time=t,
            correlation_id="c",
            causation_id=bar.event_id,
            sleeve=self.sleeve,
            strategy_id=self.strategy_id,
            strategy_version=self.version,
            instrument=ETH,
            direction=direction,
            strength=1.0,
            confidence=1.0,
            horizon=timedelta(days=1),
            valid_until=t + timedelta(days=1, hours=1),
            invalidation_price=close * Decimal("0.9") if direction is Direction.LONG else None,
            rationale={"resize": 0.0},
        )

    def on_bar(self, bar: Bar) -> list[Signal]:
        day = (bar.open_time - START).days
        if bar.instrument == ETH and day == 10:
            self.sent.append("long")
            return [self._signal(bar, Direction.LONG)]
        if bar.instrument == BTC and day == 11:
            # its candle comes before ETH's candle of day 11, whose open fills the buy
            self.sent.append("flat")
            return [self._signal(bar, Direction.FLAT)]
        return []


def _run(root: Path, defer: bool) -> StrategyResult:
    project = load_config(ROOT / "configs" / "base.yaml")
    return run_strategy(
        BuyThenExitOnBtc(),
        source=HistoricalBarSource(
            [BTC, ETH], BarInterval.D1, START, START + timedelta(days=20), root
        ),
        rules=for_history(latest_symbol_rules(root)),
        costs=CostModel(load_fee_schedule(FEES)),
        sizing=SizingConfig.from_project(project),
        limits=RiskLimits.from_project(project),
        capital=Decimal(4000),
        defer_pending=defer,
    )


def test_exit_while_the_buy_is_in_flight_is_kept(tmp_path: Path) -> None:
    setup_data(tmp_path)
    assert END > START
    fixed = _run(tmp_path, defer=True)
    assert [f.side.value for f in fixed.fills] == ["BUY", "SELL"]
    assert fixed.ledger.balance("ETH") == 0
    assert fixed.same_bar_fills == 0
    old = _run(tmp_path, defer=False)  # the behaviour the 14-day training still replays
    assert [f.side.value for f in old.fills] == ["BUY"]
    assert old.ledger.balance("ETH") > 0


def test_history_rules_make_delisted_pairs_tradable(tmp_path: Path) -> None:
    setup_data(tmp_path)
    rules = latest_symbol_rules(tmp_path)
    broken = {k: replace(r, status="BREAK") for k, r in rules.items()}
    assert not any(r.tradable for r in broken.values())
    assert all(r.tradable for r in for_history(broken).values())
    assert all(for_history(broken)[k].step_size == r.step_size for k, r in broken.items())
