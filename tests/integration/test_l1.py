"""L1 core BTC/ETH holding with tolerance bands, on synthetic daily prices."""

from datetime import timedelta
from decimal import Decimal
from pathlib import Path

import pytest
from typer.testing import CliRunner

from crypto_intel.backtest.l1_core import L1Params, L1Run, run_l1, run_monthly
from crypto_intel.backtest.leakage import Trace, check_no_lookahead, spread_cutoffs
from crypto_intel.core.costs import CostModel, load_fee_schedule
from crypto_intel.core.events import OrderSide
from crypto_intel.data.ingest.binance_market import latest_symbol_rules
from crypto_intel.data.sources import HistoricalBarSource
from crypto_intel.interfaces import cli

from .test_m1 import D1, END, FEES, INSTS, ROOT, START, setup_data

CAPITAL = Decimal(400)


def source(root: Path) -> HistoricalBarSource:
    setup_data(root)
    return HistoricalBarSource(INSTS, D1, START, END, root=root)


def run(src: HistoricalBarSource, root: Path, params: L1Params | None = None) -> L1Run:
    return run_l1(
        source=src,
        rules=latest_symbol_rules(root),
        costs=CostModel(load_fee_schedule(FEES)),
        capital=CAPITAL,
        params=params,
    )


def test_rebalances_only_out_of_band(tmp_path: Path) -> None:
    src = source(tmp_path)
    l1 = run(src, tmp_path)
    monthly = run_monthly(
        source=src,
        rules=latest_symbol_rules(tmp_path),
        costs=CostModel(load_fee_schedule(FEES)),
        capital=CAPITAL,
    )
    res = l1.result
    assert l1.stats.triggers  # the rally pushes the weights past 20%
    assert len(res.fills) < len(monthly.result.fills)
    assert res.same_bar_fills == 0
    assert not res.rejections
    assert not res.ledger.reconcile()
    assert res.ledger.cash >= 0
    assert l1.stats.max_weight > Decimal("0.20")  # seen at a close, fixed at the next open
    assert l1.stats.days_above_cap < l1.stats.days // 10


def test_first_buy_hits_the_target(tmp_path: Path) -> None:
    res = run(source(tmp_path), tmp_path).result
    first = res.fills[0].event_time
    bought = sum(
        (f.notional for f in res.fills if f.event_time == first and f.side is OrderSide.BUY),
        Decimal(0),
    )
    assert Decimal("0.33") * CAPITAL < bought <= Decimal("0.35") * CAPITAL


def test_sells_before_buying(tmp_path: Path) -> None:
    res = run(source(tmp_path), tmp_path).result
    sells = [f for f in res.fills if f.side is OrderSide.SELL]
    assert sells
    first_sell = sells[0].event_time
    same_day_buys = [f for f in res.fills if f.side is OrderSide.BUY and f.event_time == first_sell]
    assert not same_day_buys  # the buys wait until the sells filled


def test_params_respect_the_cap() -> None:
    with pytest.raises(ValueError, match="20%"):
        L1Params(target=Decimal("0.25"), upper=Decimal("0.25"))
    with pytest.raises(ValueError, match="banda inferior"):
        L1Params(lower=Decimal("0.18"))


def test_needs_both_pairs(tmp_path: Path) -> None:
    setup_data(tmp_path)
    src = HistoricalBarSource(INSTS[:1], D1, START, END, root=tmp_path)
    with pytest.raises(ValueError, match="BTCUSDT e ETHUSDT"):
        run(src, tmp_path)


def test_no_lookahead(tmp_path: Path) -> None:
    src = source(tmp_path)

    def trace(s: HistoricalBarSource) -> Trace:
        r = run(s, tmp_path).result
        return Trace(r.intents, r.fills, r.curve)

    results = check_no_lookahead(trace, src, spread_cutoffs(src, 3))
    assert all(r.same_past for r in results), [r.detail for r in results]
    assert any(r.future_changed for r in results)


def test_cli_l1(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("CI_DATA_DIR", str(tmp_path))
    monkeypatch.chdir(ROOT)
    run_cli = CliRunner()
    end = START + timedelta(days=455)
    args = ["backtest", "l1", "--start", "2024-01", "--end", f"{end:%Y-%m}", "--metade", "2024-09"]
    assert run_cli.invoke(cli.app, args).exit_code == 1  # no data
    source(tmp_path)
    result = run_cli.invoke(cli.app, args)
    assert result.exit_code == 0, result.output
    out = result.output
    assert "Período inteiro" in out and "Metade final" in out
    assert "Mesmos pesos, todo mês" in out and "Comprar e segurar BTC" in out
    assert "Sensibilidade" in out
    assert "Conclusão:" in out
    assert "'l1-core' soma 9 tentativas" in out
    again = run_cli.invoke(cli.app, args)
    assert "'l1-core' soma 9 tentativas" in again.output  # same runs, same attempts
    leak = run_cli.invoke(
        cli.app,
        [*("backtest", "leakage", "--start", "2024-01", "--end", "2025-03"), "--cases", "l1"],
    )
    assert leak.exit_code == 0, leak.output
