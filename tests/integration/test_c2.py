"""C2 through the full chain: 4-hour prices with one leverage flush on BTC, stored futures
positioning read point-in-time, the CLI backtest and validation."""

from __future__ import annotations

import math
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import polars as pl
import pytest
from typer.testing import CliRunner

from crypto_intel.backtest.leakage import Trace
from crypto_intel.backtest.positioning import StoredPositioning
from crypto_intel.backtest.strategy_runner import StrategyResult, run_strategy
from crypto_intel.core.config import load_config
from crypto_intel.core.costs import CostModel, load_fee_schedule
from crypto_intel.core.events import Direction
from crypto_intel.core.market import BarInterval, instrument_id
from crypto_intel.data.ingest.binance_market import latest_symbol_rules
from crypto_intel.data.ingest.binance_vision import USDM_EXCHANGE, normalized_dataset_dir
from crypto_intel.data.ingest.universe import universe_dir
from crypto_intel.data.sources import HistoricalBarSource
from crypto_intel.data.universe import UNIVERSE_SCHEMA
from crypto_intel.interfaces import cli
from crypto_intel.portfolio.sizing import SizingConfig
from crypto_intel.risk.engine import RiskLimits
from crypto_intel.strategies.medium.m2_momentum import UniverseMonth
from crypto_intel.strategies.short.c2_reversion import C2Reversion

from .test_c1 import write
from .test_m1 import ROOT, write_rules

H4 = timedelta(hours=4)
START = datetime(2024, 1, 1, tzinfo=UTC)
BARS = 420
FLUSH = 300  # BTC falls 10% in this 4-hour candle; the next one closes up
INSTS = ["BINANCE:BTCUSDT", "BINANCE:ETHUSDT"]
MONTHS = [START.replace(month=m) for m in (1, 2, 3, 4)]
LAG = timedelta(minutes=5, seconds=2)


def closes(base: float, flush: bool) -> list[float]:
    out: list[float] = []
    for i in range(BARS):
        calm = base * (1 + 0.01 * math.sin(i / 3))
        if not flush or i < FLUSH:
            out.append(calm)
        elif i == FLUSH:
            out.append(base * 0.90)
        else:  # first green candle, then back up 1% a candle until the calm level
            out.append(min(base * 0.905 * (1.01 ** (i - FLUSH - 1)), calm))
    return out


def flush_close() -> datetime:
    """When the flush candle closes (its open + 4 hours)."""
    return START + (FLUSH + 1) * H4


def write_positioning(root: Path, scramble_after: datetime | None = None) -> None:
    """BTC: open interest 1000 contracts, 10% lower from the flush on; funding negative."""
    oi_times = [START + timedelta(minutes=5 * k) for k in range(BARS * 48)]
    oi = [900.0 if t >= flush_close() - timedelta(hours=2) else 1000.0 for t in oi_times]
    fund_times = [START + timedelta(hours=8 * k) for k in range(BARS // 2)]
    funding = [-0.0001 for _ in fund_times]
    if scramble_after is not None:  # a different future must not change the past
        oi = [
            v if t + LAG < scramble_after else 5000.0 + k
            for k, (t, v) in enumerate(zip(oi_times, oi, strict=True))
        ]
        funding = [
            v if t + LAG < scramble_after else 0.01
            for t, v in zip(fund_times, funding, strict=True)
        ]
    for dataset, column, times, values in (
        ("metrics", "open_interest", oi_times, oi),
        ("funding", "funding_rate", fund_times, funding),
    ):
        folder = normalized_dataset_dir(root, dataset, instrument_id(USDM_EXCHANGE, "BTCUSDT"))
        folder.mkdir(parents=True, exist_ok=True)
        pl.DataFrame(
            {"event_time": times, "available_time": [t + LAG for t in times], column: values},
            schema={
                "event_time": pl.Datetime("us", "UTC"),
                "available_time": pl.Datetime("us", "UTC"),
                column: pl.Float64,
            },
        ).write_parquet(folder / "2024.parquet")


def write_universe(root: Path) -> None:
    rows = [
        {
            "rebalance_time": m,
            "available_time": m,
            "rank": rank,
            "instrument_id": inst,
            "adv_usdt": 1e9,
            "history_days": 400,
        }
        for m in MONTHS
        for rank, inst in enumerate(INSTS, 1)
    ]
    folder = universe_dir(root)
    folder.mkdir(parents=True, exist_ok=True)
    pl.DataFrame(rows, schema=UNIVERSE_SCHEMA).write_parquet(folder / "history.parquet")


def setup(root: Path, positioning: bool = True) -> HistoricalBarSource:
    write(root, "BTCUSDT", closes(40_000, flush=True))
    write(root, "ETHUSDT", closes(2_000, flush=False))
    write_rules(root)
    write_universe(root)
    if positioning:
        write_positioning(root)
    return HistoricalBarSource(INSTS, BarInterval.H4, START, START + BARS * H4, root=root)


def run(source: HistoricalBarSource, root: Path) -> StrategyResult:
    project = load_config(ROOT / "configs" / "base.yaml")
    strategy = C2Reversion(
        positioning=StoredPositioning(root),
        universe=[UniverseMonth(m, frozenset(INSTS)) for m in MONTHS],
    )
    res = run_strategy(
        strategy,
        source=source,
        rules=latest_symbol_rules(root),
        costs=CostModel(load_fee_schedule(ROOT / "configs" / "fees" / "binance.yaml")),
        sizing=SizingConfig.from_project(project),
        limits=RiskLimits.from_project(project),
        capital=Decimal(4000),
    )
    assert res.same_bar_fills == 0
    assert not res.ledger.reconcile()
    return res


def test_buys_after_the_flush_and_leaves_at_the_mean(tmp_path: Path) -> None:
    res = run(setup(tmp_path), tmp_path)
    assert [(s.instrument, s.direction) for s in res.signals] == [
        ("BINANCE:BTCUSDT", Direction.LONG),
        ("BINANCE:BTCUSDT", Direction.FLAT),
    ]
    entry, leave = res.signals
    assert entry.available_time == START + (FLUSH + 2) * H4 + timedelta(seconds=2)
    assert leave.rationale["reason"] == "média"
    assert len(res.trades) == 1
    trade = res.trades[0]
    assert trade.risk_amount is not None
    assert trade.risk_amount == pytest.approx(10, rel=0.3)  # 0.25% of 4000
    assert trade.pnl > 0


def test_future_positioning_does_not_change_the_past(tmp_path: Path) -> None:
    source = setup(tmp_path)
    real = run(source, tmp_path)
    cutoff = START + (FLUSH + 6) * H4
    write_positioning(tmp_path, scramble_after=cutoff)
    fake = run(source, tmp_path)
    for a, b in zip(
        Trace(real.intents, real.fills, real.curve).until(cutoff),
        Trace(fake.intents, fake.fills, fake.curve).until(cutoff),
        strict=True,
    ):
        assert a == b


@pytest.fixture
def env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("CI_DATA_DIR", str(tmp_path))
    monkeypatch.chdir(ROOT)
    return tmp_path


def test_cli_c2_needs_positioning(env: Path) -> None:
    setup(env, positioning=False)
    args = ["backtest", "strategy", "--strategy", "c2", "--start", "2024-01", "--end", "2024-03"]
    out = CliRunner().invoke(cli.app, args)
    assert out.exit_code == 1, out.output
    assert "ci data posicionamento" in out.output


def test_cli_c2_backtest(env: Path) -> None:
    setup(env)
    args = ["backtest", "strategy", "--strategy", "c2", "--start", "2024-01", "--end", "2024-03"]
    result = CliRunner().invoke(cli.app, args)
    assert result.exit_code == 0, result.output
    out = result.output
    assert "Moedas com dados do mercado futuro guardados: 1 de 2" in out
    assert "c2-reversion v1 em universo point-in-time (2 moedas" in out
    assert "Comprar e segurar BTC" in out
    assert "Cesta igual do universo" in out
    assert "C1 (BTC e ETH, mesmo período)" in out
    assert "Execuções no candle da decisão: 0" in out
    assert "tentativa nº 1 de 'c2-reversion'" in out


def test_cli_validate_c2(env: Path) -> None:
    setup(env)
    args = ["research", "validate", "--strategy", "c2", "--start", "2024-01", "--end", "2024-03"]
    result = CliRunner().invoke(cli.app, args)
    assert result.exit_code == 0, result.output
    out = result.output
    assert "Rodando as 27 variações da C2" in out
    assert "Validação da C2" in out and "velas de 4h" in out
    for title in ("Deflated Sharpe", "(PBO)", "Walk-forward", "Monte Carlo"):
        assert title in out
    assert "Conclusão: a C2" in out
