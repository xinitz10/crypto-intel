"""Anti-leakage test (F2.14): scrambling the future must not change the past."""

from collections.abc import Callable
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path

import polars as pl
import pytest
from typer.testing import CliRunner

from crypto_intel.backtest import leakage
from crypto_intel.backtest.benchmarks import Benchmark, instruments_for, run_benchmark
from crypto_intel.backtest.leakage import (
    FrameBarSource,
    Trace,
    check_no_lookahead,
    scramble_after,
    spread_cutoffs,
)
from crypto_intel.core.costs import CostModel, load_fee_schedule
from crypto_intel.core.market import BarInterval
from crypto_intel.data.ingest.binance_market import latest_symbol_rules
from crypto_intel.data.sources import HistoricalBarSource
from crypto_intel.interfaces import cli
from crypto_intel.reporting.metrics import EquityPoint
from tests.integration.test_benchmarks import END, FEES, START, setup_data
from tests.integration.test_m1 import path as m1_path
from tests.integration.test_m1 import write as m1_write

H1 = BarInterval.H1


def source(root: Path, bench: Benchmark = Benchmark.FIFTY_FIFTY) -> HistoricalBarSource:
    return HistoricalBarSource(list(instruments_for(bench, "BINANCE")), H1, START, END, root)


def bench_run(root: Path, bench: Benchmark) -> Callable[[HistoricalBarSource], Trace]:
    rules = latest_symbol_rules(root)
    costs = CostModel(load_fee_schedule(FEES))

    def run(src: HistoricalBarSource) -> Trace:
        res = run_benchmark(bench, source=src, rules=rules, costs=costs, capital=Decimal(10_000))
        return Trace(res.intents, res.fills, res.curve)

    return run


def test_scramble_only_touches_the_future(tmp_path: Path) -> None:
    setup_data(tmp_path)
    table = source(tmp_path).frame()
    cutoff = datetime(2026, 11, 1, tzinfo=UTC)
    fake = scramble_after(table, cutoff, seed=1)
    past = pl.col("open_time") < cutoff
    assert fake.filter(past).equals(table.filter(past))
    assert not fake.filter(~past)["close"].equals(table.filter(~past)["close"])
    assert (fake["high"] >= fake["low"]).all()
    assert fake.columns == table.columns
    again = FrameBarSource(source(tmp_path), fake)
    assert again.frame() is fake
    assert next(iter(again.events())).instrument.startswith("BINANCE:")


@pytest.mark.parametrize("bench", list(Benchmark))
def test_benchmarks_do_not_look_ahead(tmp_path: Path, bench: Benchmark) -> None:
    setup_data(tmp_path)
    src = source(tmp_path, bench)
    results = check_no_lookahead(bench_run(tmp_path, bench), src, spread_cutoffs(src, 4))
    assert len(results) == 4
    for r in results:
        assert r.same_past, r.detail
        assert r.future_changed
        assert r.ok


def test_a_leaky_strategy_is_caught(tmp_path: Path) -> None:
    """A cheater that looks at the last close of the whole period is flagged."""
    setup_data(tmp_path)

    def cheater(src: HistoricalBarSource) -> Trace:
        table = src.frame().filter(pl.col("instrument_id") == "BINANCE:BTCUSDT")
        final = table["close"].to_list()[-1]  # the future!
        curve = [
            EquityPoint(t, 1000.0 * (final if i % 2 else 1.0))
            for i, t in enumerate(table["event_time"].to_list())
        ]
        return Trace([], [], curve)

    src = source(tmp_path, Benchmark.BUY_AND_HOLD_BTC)
    results = check_no_lookahead(cheater, src, spread_cutoffs(src, 2))
    assert not any(r.ok for r in results)
    assert all(not r.same_past for r in results)
    assert results[0].detail.startswith("ponto do patrimônio nº 2 diferente (2026-10-01 02:00)")


def test_a_run_that_ignores_the_data_is_an_invalid_test(tmp_path: Path) -> None:
    setup_data(tmp_path)

    def blind(src: HistoricalBarSource) -> Trace:
        return Trace([], [], [EquityPoint(START, 1.0), EquityPoint(END, 1.0)])

    src = source(tmp_path, Benchmark.BUY_AND_HOLD_BTC)
    (result,) = check_no_lookahead(blind, src, spread_cutoffs(src, 1))
    assert result.same_past
    assert not result.future_changed
    assert not result.ok


def test_difference_names_the_time() -> None:
    assert leakage._first_difference([1], [2], "x") == "x nº 1 diferente"  # pyright: ignore[reportPrivateUsage]
    order = '{"available_time":"2026-10-01T05:00:02Z"}'
    assert leakage._first_difference([order], ["{}"], "ordem") == (  # pyright: ignore[reportPrivateUsage]
        "ordem nº 1 diferente (2026-10-01 05:00)"
    )
    assert leakage._first_difference([1], [1, 2], "x") == "x: 1 contra 2"  # pyright: ignore[reportPrivateUsage]


def test_spread_cutoffs(tmp_path: Path) -> None:
    setup_data(tmp_path)
    src = source(tmp_path, Benchmark.BUY_AND_HOLD_BTC)
    cuts = spread_cutoffs(src, 3)
    assert cuts == sorted(cuts)
    assert START < cuts[0] < cuts[-1] < END
    with pytest.raises(ValueError, match="poucos candles"):
        spread_cutoffs(src, 10_000)


def m1_data(root: Path) -> None:
    m1_write(root, "BTCUSDT", m1_path(40_000, 0.01))
    m1_write(root, "ETHUSDT", m1_path(2_000, 0.015))


def test_cli_leakage(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("CI_DATA_DIR", str(tmp_path))
    monkeypatch.chdir(Path(__file__).resolve().parents[2])
    runner = CliRunner()
    args = ["backtest", "leakage", "--start", "2026-10", "--end", "2026-11", "--cutoffs", "2"]
    args += ["--cases", "demo,bh-btc,dca-btc,5050-btc-eth"]
    missing = runner.invoke(cli.app, args)
    assert missing.exit_code == 1
    setup_data(tmp_path)
    result = runner.invoke(cli.app, args)
    assert result.exit_code == 0, result.output
    assert result.output.count(": OK") == 8  # 4 cases x 2 cutoffs
    assert "Nenhum vazamento" in result.output
    assert runner.invoke(cli.app, [*args[:-1], "nada"]).exit_code == 1
    # M1 needs daily candles over a longer period
    m1_data(tmp_path)
    m1 = runner.invoke(
        cli.app,
        [
            "backtest",
            "leakage",
            "--start",
            "2024-01",
            "--end",
            "2025-04",
            "--cutoffs",
            "3",
            "--cases",
            "m1",
        ],
    )
    assert m1.exit_code == 0, m1.output
    assert "Estratégia M1" in m1.output
    assert "VAZAMENTO" not in m1.output
