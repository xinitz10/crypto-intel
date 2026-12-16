"""Token migration (TON -> GRAM): a held old coin is settled at the swap value, not frozen.

Before the fix the old coin's bars simply stopped and the position stayed open, valued
at its last price, for the rest of the backtest.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import timedelta
from decimal import Decimal
from pathlib import Path

from crypto_intel.backtest.migrations import migrations_for
from crypto_intel.backtest.strategy_runner import Migration, StrategyResult, run_strategy
from crypto_intel.core.config import load_config
from crypto_intel.core.costs import CostModel, load_fee_schedule
from crypto_intel.core.events import Bar, BarInterval, Direction, OrderSide, Signal, SleeveId
from crypto_intel.core.symbol_rules import for_history
from crypto_intel.data.ingest.binance_market import latest_symbol_rules
from crypto_intel.data.sources import HistoricalBarSource
from crypto_intel.data.universe import Rename, load_universe_config
from crypto_intel.portfolio.sizing import SizingConfig
from crypto_intel.risk.engine import RiskLimits
from tests.integration.test_m1 import FEES, ROOT, START, setup_data

ETH = "BINANCE:ETHUSDT"  # plays the old coin
BTC = "BINANCE:BTCUSDT"  # plays the new coin
DAYS = 20


@dataclass
class BuyOldOnce:
    strategy_id: str = "scripted"
    version: str = "1"
    sleeve: SleeveId = SleeveId.MEDIUM
    sent: list[str] = field(default_factory=list[str])

    def on_bar(self, bar: Bar) -> list[Signal]:
        if bar.instrument != ETH or (bar.open_time - START).days != 3:
            return []
        t = bar.available_time
        return [
            Signal(
                event_id=f"s:{t:%Y%m%d}",
                event_time=t,
                available_time=t,
                correlation_id="c",
                causation_id=bar.event_id,
                sleeve=self.sleeve,
                strategy_id=self.strategy_id,
                strategy_version=self.version,
                instrument=ETH,
                direction=Direction.LONG,
                strength=1.0,
                confidence=1.0,
                horizon=timedelta(days=1),
                valid_until=t + timedelta(days=1, hours=1),
                invalidation_price=bar.close * Decimal("0.9"),
                rationale={"resize": 0.0},
            )
        ]


def _run(root: Path, migrations: dict[str, Migration] | None) -> StrategyResult:
    project = load_config(ROOT / "configs" / "base.yaml")
    return run_strategy(
        BuyOldOnce(),
        source=HistoricalBarSource(
            [BTC, ETH], BarInterval.D1, START, START + timedelta(days=DAYS), root
        ),
        rules=for_history(latest_symbol_rules(root)),
        costs=CostModel(load_fee_schedule(FEES)),
        sizing=SizingConfig.from_project(project),
        limits=RiskLimits.from_project(project),
        capital=Decimal(4000),
        migrations=migrations,
    )


def test_held_old_coin_is_settled_at_the_swap_value(tmp_path: Path) -> None:
    setup_data(tmp_path)
    ratio = Decimal("0.05")
    frozen = _run(tmp_path, None)
    assert [f.side for f in frozen.fills] == [OrderSide.BUY]
    assert frozen.ledger.balance("ETH") > 0  # the old behaviour: stuck forever

    fixed = _run(tmp_path, {ETH: Migration(old=ETH, new=BTC, ratio=ratio)})
    buy, settle = fixed.fills
    assert settle.side is OrderSide.SELL and settle.instrument == ETH
    assert settle.quantity == buy.quantity
    assert settle.event_time > buy.event_time  # the first new-coin bar after the buy
    assert fixed.migrations == [settle]
    assert fixed.ledger.balance("ETH") == 0
    btc_close = next(
        b.close
        for b in HistoricalBarSource(
            [BTC], BarInterval.D1, START, START + timedelta(days=DAYS), tmp_path
        ).events()
        if b.event_time == settle.event_time
    )
    assert settle.price == btc_close * ratio
    assert settle.fee > 0 and settle.fee_asset == "USDT"
    assert len(fixed.trades) == 1  # the round trip is closed and counted
    assert fixed.ledger.reconcile() == {}


def test_migrations_for_adds_the_new_coin_only_with_bars(tmp_path: Path) -> None:
    setup_data(tmp_path)
    cfg = load_universe_config(ROOT / "configs" / "universe.yaml")
    cfg = cfg.model_copy(
        update={
            "renames": (
                Rename(old="ETH", new="BTC", ratio=0.05, evidence="teste"),
                Rename(old="XRP", new="NOPE", ratio=1, evidence="teste"),
            )
        }
    )
    end = START + timedelta(days=DAYS)
    insts, migrations, missing = migrations_for(
        [ETH, "BINANCE:XRPUSDT"], cfg, BarInterval.D1, START, end, tmp_path
    )
    assert insts == [ETH, "BINANCE:XRPUSDT", BTC]
    assert migrations == {ETH: Migration(old=ETH, new=BTC, ratio=Decimal("0.05"))}
    assert missing == ["XRP→NOPE"]
