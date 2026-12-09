"""L2 smart DCA (F2.19) on synthetic daily prices with cheap and euphoric phases."""

from datetime import timedelta
from decimal import Decimal
from pathlib import Path

import pytest
from typer.testing import CliRunner

from crypto_intel.backtest.benchmarks import Benchmark, run_benchmark
from crypto_intel.backtest.l2_dca import L2Params, L2Result, run_l2
from crypto_intel.backtest.leakage import Trace, check_no_lookahead, spread_cutoffs
from crypto_intel.core.costs import CostModel, load_fee_schedule
from crypto_intel.core.events import Fill, OrderSide
from crypto_intel.data.ingest.binance_market import latest_symbol_rules
from crypto_intel.data.sources import HistoricalBarSource
from crypto_intel.interfaces import cli
from crypto_intel.reporting.metrics import investor_cashflows, xirr

from .test_m1 import D1, DAYS, FEES, ROOT, START, write, write_rules

BTC = ["BINANCE:BTCUSDT"]
INVEST = START + timedelta(days=210)


def prices() -> list[float]:
    """Flat at 40k for 200 days, a crash to 24k, a rally to 150k, then flat."""
    out: list[float] = []
    for i in range(DAYS):
        if i < 200:
            p = 40_000.0
        elif i < 260:
            p = 40_000 - (i - 200) * 270  # down to ~24k: Mayer well below 0.8
        elif i < 320:
            p = 24_000 + (i - 260) * 2100  # up to ~150k: Mayer above 2.4
        else:
            p = 150_000.0
        out.append(p)
    return out


def setup(root: Path) -> HistoricalBarSource:
    write(root, "BTCUSDT", prices())
    write_rules(root)
    return HistoricalBarSource(BTC, D1, START, START + timedelta(days=DAYS), root=root)


def run(src: HistoricalBarSource, root: Path) -> L2Result:
    return run_l2(
        source=src,
        rules=latest_symbol_rules(root),
        costs=CostModel(load_fee_schedule(FEES)),
        capital=Decimal(1000),
        invest_from=INVEST,
    )


def test_buys_more_when_cheap_and_sells_in_euphoria(tmp_path: Path) -> None:
    res = run(setup(tmp_path), tmp_path)
    mults = [d.multiplier for d in res.decisions]
    assert Decimal(2) in mults  # the crash
    assert Decimal(0) in mults  # the euphoria
    euphoric = [d for d in res.decisions if d.multiplier == 0]
    assert all(d.sell_fraction == Decimal("0.10") for d in euphoric)
    assert all(d.mayer is not None and d.mayer >= 2.4 for d in euphoric)
    sells = [f for f in res.result.fills if f.side is OrderSide.SELL]
    assert sells
    assert res.result.same_bar_fills == 0
    assert not res.result.rejections
    assert not res.result.ledger.reconcile()


def avg_cost(fills: list[Fill]) -> Decimal:
    buys = [f for f in fills if f.side is OrderSide.BUY]
    return sum((f.notional for f in buys), Decimal(0)) / sum((f.quantity for f in buys), Decimal(0))


def test_same_money_as_dca_and_cheaper_average_cost(tmp_path: Path) -> None:
    source = setup(tmp_path)
    l2 = run(source, tmp_path).result
    dca_source = HistoricalBarSource(BTC, D1, INVEST, START + timedelta(days=DAYS), root=tmp_path)
    dca = run_benchmark(
        Benchmark.DCA_BTC,
        source=dca_source,
        rules=latest_symbol_rules(tmp_path),
        costs=CostModel(load_fee_schedule(FEES)),
        capital=Decimal(1000),
    )
    assert l2.deposited == dca.deposited == Decimal(1000)
    assert avg_cost(l2.fills) < avg_cost(dca.fills)  # bought more of the crash
    assert xirr(investor_cashflows(l2.curve)) is not None


def test_never_spends_money_it_does_not_have(tmp_path: Path) -> None:
    res = run(setup(tmp_path), tmp_path)
    assert res.result.ledger.cash >= 0
    assert sum(d.buy_usdt for d in res.decisions) <= Decimal(1000)


def test_multiplier_bands() -> None:
    p = L2Params()
    assert [p.multiplier(m) for m in (0.5, 0.9, 1.2, 2.0, 3.0)] == [
        Decimal(2),
        Decimal("1.5"),
        Decimal(1),
        Decimal("0.5"),
        Decimal(0),
    ]


def test_only_btc(tmp_path: Path) -> None:
    setup(tmp_path)
    src = HistoricalBarSource([*BTC, "BINANCE:ETHUSDT"], D1, START, INVEST, root=tmp_path)
    with pytest.raises(ValueError, match="só BTCUSDT"):
        run(src, tmp_path)


def test_no_lookahead(tmp_path: Path) -> None:
    source = setup(tmp_path)

    def trace(src: HistoricalBarSource) -> Trace:
        r = run(src, tmp_path).result
        return Trace(r.intents, r.fills, r.curve)

    results = check_no_lookahead(trace, source, spread_cutoffs(source, 3))
    assert all(r.same_past for r in results), [r.detail for r in results]
    assert any(r.future_changed for r in results)


def test_cli_l2(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("CI_DATA_DIR", str(tmp_path))
    monkeypatch.chdir(ROOT)
    run_cli = CliRunner()
    args = ["backtest", "l2", "--start", "2024-08", "--end", "2025-04"]
    assert run_cli.invoke(cli.app, args).exit_code == 1  # no data
    setup(tmp_path)
    result = run_cli.invoke(cli.app, args)
    assert result.exit_code == 0, result.output
    out = result.output
    assert "L2 (DCA inteligente)" in out and "DCA comum" in out
    assert "2,0x" in out  # the crash month
    assert "Total comprado:" in out
    assert "faltou caixa" in out
    assert "10% do BTC" in out  # the euphoria
    assert "tentativa nº 1 de 'l2-smart-dca'" in out
    leak = run_cli.invoke(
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
            "l2",
        ],
    )
    assert leak.exit_code == 0, leak.output
