"""C1 volatility breakout (F2.17) on synthetic 4-hour prices with a known breakout."""

import math
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import pytest

from crypto_intel.backtest.leakage import Trace, check_no_lookahead, spread_cutoffs
from crypto_intel.backtest.strategy_runner import run_strategy
from crypto_intel.core.config import load_config
from crypto_intel.core.costs import CostModel, load_fee_schedule
from crypto_intel.core.events import Direction, Signal
from crypto_intel.core.market import BarInterval
from crypto_intel.data.ingest.binance_market import latest_symbol_rules
from crypto_intel.data.ingest.live import merge_bars
from crypto_intel.data.normalize.klines import normalize_klines, raw_klines_frame
from crypto_intel.data.sources import HistoricalBarSource
from crypto_intel.portfolio.sizing import SizingConfig
from crypto_intel.risk.engine import RiskLimits
from crypto_intel.strategies.short.c1_breakout import C1Breakout, C1Params

from .test_m1 import ROOT, write_rules

H4 = BarInterval.H4
START = datetime(2024, 1, 1, tzinfo=UTC)
INSTS = ["BINANCE:BTCUSDT", "BINANCE:ETHUSDT"]
BREAK = 400  # index of the breakout bar
BARS = 560


def ms(t: datetime) -> int:
    return int(t.timestamp() * 1000)


def prices(base: float) -> list[float]:
    """Slow rise (300 bars), tight range (100), breakout and rally (60), then a fall."""
    out: list[float] = []
    level = base
    for i in range(BARS):
        if i < 300:
            level = base * (1 + 0.0008 * i) * (1 + 0.01 * math.sin(i / 3))
        elif i < BREAK:
            level = base * 1.24 * (1 + 0.001 * math.sin(i))
        elif i < BREAK + 60:
            level = base * 1.24 * (1 + 0.004 * (i - BREAK + 3))
        else:
            level = out[-1] * 0.99
        out.append(level)
    return out


def write(root: Path, symbol: str, closes: list[float], taker: float = 0.7) -> None:
    rows: list[list[object]] = []
    prev = closes[0]
    for i, c in enumerate(closes):
        t = START + timedelta(hours=4 * i)
        loud = i == BREAK or BREAK < i < BREAK + 5
        volume = 3000.0 if loud else 1000.0
        o = prev
        rows.append(
            [
                ms(t),
                f"{o:.2f}",
                f"{max(o, c) * 1.002:.2f}",
                f"{min(o, c) * 0.998:.2f}",
                f"{c:.2f}",
                f"{volume}",
                ms(t + timedelta(hours=4)) - 1,
                f"{volume * c:.2f}",
                100,
                f"{volume * (taker if loud else 0.5)}",
                f"{volume * (taker if loud else 0.5) * c:.2f}",
                "0",
            ]
        )
        prev = c
    bars = normalize_klines(
        raw_klines_frame(rows),
        source="test",
        instrument_id=f"BINANCE:{symbol}",
        interval=H4,
        ingest_time=START,
    )
    merge_bars(root, f"BINANCE:{symbol}", H4, bars)


def setup_c1(root: Path, taker: float = 0.7) -> HistoricalBarSource:
    write(root, "BTCUSDT", prices(40_000), taker)
    write(root, "ETHUSDT", prices(2_000), taker)
    write_rules(root)
    return HistoricalBarSource(INSTS, H4, START, START + timedelta(hours=4 * BARS), root=root)


def signals(source: HistoricalBarSource, params: C1Params | None = None) -> list[Signal]:
    strategy = C1Breakout(params or C1Params())
    return [s for bar in source.events() for s in strategy.on_bar(bar)]


def test_enters_on_the_breakout_and_leaves(tmp_path: Path) -> None:
    sigs = [s for s in signals(setup_c1(tmp_path)) if s.instrument == INSTS[0]]
    longs = [s for s in sigs if s.direction is Direction.LONG]
    assert longs, "the breakout must trigger an entry"
    first = longs[0]
    assert first.event_id.endswith(f"{START + timedelta(hours=4 * BREAK):%Y%m%d%H%M}")
    assert first.rationale["entry"] == 1.0
    assert first.invalidation_price is not None
    assert first.invalidation_price < Decimal(repr(prices(40_000)[BREAK]))
    stops = [s.invalidation_price for s in longs if s.invalidation_price is not None]
    assert stops == sorted(stops)  # the stop only rises
    assert sigs[-1].direction is Direction.FLAT  # out after the fall
    assert len(longs) <= C1Params().max_bars


def test_no_entry_without_buyers(tmp_path: Path) -> None:
    sigs = signals(setup_c1(tmp_path, taker=0.5))
    assert all(s.direction is Direction.FLAT for s in sigs)


def test_no_entry_without_squeeze(tmp_path: Path) -> None:
    strict = C1Params(squeeze_pct=0.0001)
    assert all(s.direction is Direction.FLAT for s in signals(setup_c1(tmp_path), strict))


def test_warmup(tmp_path: Path) -> None:
    sigs = [s for s in signals(setup_c1(tmp_path)) if s.instrument == INSTS[0]]
    assert len(sigs) == BARS - C1Params().warmup + 1


def run(src: HistoricalBarSource, root: Path) -> Trace:
    project = load_config(ROOT / "configs" / "base.yaml")
    res = run_strategy(
        C1Breakout(),
        source=src,
        rules=latest_symbol_rules(root),
        costs=CostModel(load_fee_schedule(ROOT / "configs" / "fees" / "binance.yaml")),
        sizing=SizingConfig.from_project(project),
        limits=RiskLimits.from_project(project),
        capital=Decimal(4000),
    )
    assert res.same_bar_fills == 0
    assert not res.ledger.reconcile()
    return Trace(res.intents, res.fills, res.curve)


def test_full_chain_trades(tmp_path: Path) -> None:
    source = setup_c1(tmp_path)
    trace = run(source, tmp_path)
    assert len(trace.fills) >= 2  # in and out
    project = load_config(ROOT / "configs" / "base.yaml")
    res = run_strategy(
        C1Breakout(),
        source=source,
        rules=latest_symbol_rules(tmp_path),
        costs=CostModel(load_fee_schedule(ROOT / "configs" / "fees" / "binance.yaml")),
        sizing=SizingConfig.from_project(project),
        limits=RiskLimits.from_project(project),
        capital=Decimal(4000),
    )
    # sized once at entry: one buy and one sell per trade, no adjustments in between
    assert len(res.fills) == 2 * len(res.trades)
    for t in res.trades:
        assert t.risk_amount is not None and t.risk_amount > 0
        # R is measured against the risk planned for that entry (0,25% of 4000 = 10)
        assert t.risk_amount == pytest.approx(10, rel=0.3)


@pytest.mark.parametrize("cuts", [3])
def test_no_lookahead(tmp_path: Path, cuts: int) -> None:
    source = setup_c1(tmp_path)
    results = check_no_lookahead(lambda s: run(s, tmp_path), source, spread_cutoffs(source, cuts))
    assert all(r.same_past for r in results), [r.detail for r in results]


def test_cli_c1(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from typer.testing import CliRunner  # noqa: PLC0415

    from crypto_intel.interfaces import cli  # noqa: PLC0415

    monkeypatch.setenv("CI_DATA_DIR", str(tmp_path))
    monkeypatch.chdir(ROOT)
    setup_c1(tmp_path)
    run = CliRunner()
    args = ["backtest", "strategy", "--strategy", "c1", "--start", "2024-01", "--end", "2024-03"]
    result = run.invoke(cli.app, args)
    assert result.exit_code == 0, result.output
    assert "Estratégia c1-breakout v1 em BTCUSDT, ETHUSDT" in result.output
    assert "C1 (esta estratégia)" in result.output
    assert "C1_breakout.md" in result.output
    leak = run.invoke(
        cli.app,
        [
            "backtest",
            "leakage",
            "--start",
            "2024-01",
            "--end",
            "2024-03",
            "--cutoffs",
            "3",
            "--cases",
            "c1",
        ],
    )
    assert leak.exit_code == 0, leak.output
    assert "C1 rompimento de volatilidade (velas de 4h)" in leak.output


def test_cli_validate_c1(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from typer.testing import CliRunner  # noqa: PLC0415

    from crypto_intel.interfaces import cli  # noqa: PLC0415

    monkeypatch.setenv("CI_DATA_DIR", str(tmp_path))
    monkeypatch.chdir(ROOT)
    setup_c1(tmp_path)
    run = CliRunner()
    args = ["research", "validate", "--strategy", "c1", "--start", "2024-01", "--end", "2024-03"]
    result = run.invoke(cli.app, args)
    assert result.exit_code == 0, result.output
    out = result.output
    assert "Rodando as 27 variações" in out
    assert "Validação da C1, 2024-01-01 a 2024-03-31 UTC" in out
    assert "velas de 4h" in out
    for title in ("Deflated Sharpe", "(PBO)", "Walk-forward", "Monte Carlo"):
        assert title in out
    assert (
        "27 variações" in out and "Tentativas consideradas: 180" in out
    )  # 27 + the other grids (18 + 5 x 27)
    assert "período curto demais" in out
    assert "Conclusão: a C1" in out
    bad = run.invoke(cli.app, ["research", "validate", "--strategy", "x9"])
    assert bad.exit_code == 1 and "Disponíveis: m1, c1" in bad.output
