"""Benchmarks (F2.13) through the real simulator, on synthetic prices checked by hand."""

import json
import math
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path

import pytest
from typer.testing import CliRunner

from crypto_intel.backtest.benchmarks import (
    Benchmark,
    BenchmarkResult,
    instruments_for,
    months_in,
    run_benchmark,
)
from crypto_intel.core.costs import CostModel, load_fee_schedule
from crypto_intel.core.market import BarInterval
from crypto_intel.data.ingest.binance_market import latest_symbol_rules
from crypto_intel.data.ingest.live import merge_bars
from crypto_intel.data.normalize.klines import normalize_klines, raw_klines_frame
from crypto_intel.data.sources import HistoricalBarSource
from crypto_intel.interfaces import cli
from crypto_intel.reporting.metrics import equity_metrics, investor_cashflows, xirr

FIXTURE = Path(__file__).resolve().parents[1] / "fixtures" / "binance_api"
H1 = BarInterval.H1
START = datetime(2026, 10, 1, tzinfo=UTC)
END = datetime(2026, 12, 1, tzinfo=UTC)
HOURS = int((END - START).total_seconds() // 3600)
FEES = Path(__file__).resolve().parents[2] / "configs" / "fees" / "binance.yaml"


def ms(t: datetime) -> int:
    return int(t.timestamp() * 1000)


def write_bars(root: Path, symbol: str, price_at: list[float]) -> None:
    rows: list[list[object]] = []
    for i, price in enumerate(price_at):
        t = START + i * H1.duration
        nxt = price_at[i + 1] if i + 1 < len(price_at) else price
        o, c = f"{price:.2f}", f"{nxt:.2f}"
        hi, lo = f"{max(price, nxt) * 1.001:.2f}", f"{min(price, nxt) * 0.999:.2f}"
        rows.append(
            [ms(t), o, hi, lo, c, "50", ms(t + H1.duration) - 1, "5000000", 9, "1", "1", "0"]
        )
    bars = normalize_klines(
        raw_klines_frame(rows),
        source="test",
        instrument_id=f"BINANCE:{symbol}",
        interval=H1,
        ingest_time=START,
    )
    merge_bars(root, f"BINANCE:{symbol}", H1, bars)


def setup_data(root: Path) -> None:
    # BTC goes up 20% in a straight line; ETH goes down 20% then back.
    btc = [50_000 * (1 + 0.2 * i / HOURS) for i in range(HOURS)]
    eth = [2_000 * (1 - 0.2 * math.sin(math.pi * i / HOURS)) for i in range(HOURS)]
    write_bars(root, "BTCUSDT", btc)
    write_bars(root, "ETHUSDT", eth)
    info = json.loads((FIXTURE / "exchange_info_btc_pepe.json").read_text())
    btc_rules = next(s for s in info["symbols"] if s["symbol"] == "BTCUSDT")
    eth_rules = json.loads(json.dumps(btc_rules))
    eth_rules["symbol"], eth_rules["baseAsset"] = "ETHUSDT", "ETH"
    info["symbols"].append(eth_rules)
    folder = root / "raw" / "binance_api" / "exchange_info" / "2026" / "12" / "08"
    folder.mkdir(parents=True)
    (folder / "20261208T060000Z_all_abcdefabcdef.json").write_text(json.dumps(info))


def run(root: Path, bench: Benchmark) -> BenchmarkResult:
    source = HistoricalBarSource(list(instruments_for(bench, "BINANCE")), H1, START, END, root)
    return run_benchmark(
        bench,
        source=source,
        rules=latest_symbol_rules(root),
        costs=CostModel(load_fee_schedule(FEES)),
        capital=Decimal(10_000),
    )


def test_months_in() -> None:
    assert months_in(START, END) == 2
    assert months_in(START, datetime(2026, 11, 15, tzinfo=UTC)) == 2
    assert months_in(START, START) == 1


def test_buy_and_hold(tmp_path: Path) -> None:
    setup_data(tmp_path)
    res = run(tmp_path, Benchmark.BUY_AND_HOLD_BTC)
    assert len(res.fills) == 1
    fill = res.fills[0]
    assert fill.side.value == "BUY"
    # bought 98% of the capital at the second bar's open (a bit worse, with costs)
    assert float(fill.notional) == pytest.approx(9_800, rel=0.01)
    assert res.same_bar_fills == 0
    assert res.rejections == []
    # final value = cash left + BTC at the last close
    btc = res.ledger.balance("BTC")
    last_close = 50_000 * (1 + 0.2 * (HOURS - 1) / HOURS) * (1 + 0.2 / HOURS / 1.2)
    expected = float(res.ledger.cash) + float(btc) * last_close
    assert res.curve[-1].equity == pytest.approx(expected, rel=1e-3)
    assert res.ledger.reconcile() == {}
    assert run(tmp_path, Benchmark.BUY_AND_HOLD_BTC).log_hash == res.log_hash


def test_dca_deposits_monthly_and_twr_ignores_them(tmp_path: Path) -> None:
    setup_data(tmp_path)
    res = run(tmp_path, Benchmark.DCA_BTC)
    assert res.deposited == Decimal(10_000)
    buys = [f for f in res.fills if f.side.value == "BUY"]
    assert len({(f.event_time.year, f.event_time.month) for f in buys}) == 2
    assert res.curve[0].flow == 0.0  # the first deposit is the starting value
    assert sum(p.flow for p in res.curve) == pytest.approx(5_000)  # the second one
    assert res.curve[0].equity == pytest.approx(5_000)
    eq = equity_metrics(res.curve)
    # equity ends above 10,000 only because of the price, not because of the deposit
    assert eq.total_return < 0.2
    assert eq.total_return > 0.05
    money = xirr(investor_cashflows(res.curve))
    assert money is not None
    assert money > 0


def test_fifty_fifty_rebalances_every_month(tmp_path: Path) -> None:
    setup_data(tmp_path)
    res = run(tmp_path, Benchmark.FIFTY_FIFTY)
    assert res.rebalances == 2
    assert res.same_bar_fills == 0
    assert res.rejections == []
    assert res.ledger.reconcile() == {}
    # one month in, ETH fell and BTC rose: the rebalance sells BTC and buys ETH
    nov = [f for f in res.fills if f.event_time.month == 11]
    assert {(f.instrument, f.side.value) for f in nov} == {
        ("BINANCE:BTCUSDT", "SELL"),
        ("BINANCE:ETHUSDT", "BUY"),
    }
    sell = next(f for f in nov if f.side.value == "SELL")
    buy = next(f for f in nov if f.side.value == "BUY")
    assert buy.event_time > sell.event_time  # buys only after the sale was booked
    btc = float(res.ledger.balance("BTC")) * 60_000
    eth = float(res.ledger.balance("ETH")) * 2_000
    assert btc / (btc + eth) == pytest.approx(0.5, abs=0.06)


def test_wrong_inputs(tmp_path: Path) -> None:
    setup_data(tmp_path)
    source = HistoricalBarSource(["BINANCE:BTCUSDT"], H1, START, END, tmp_path)
    with pytest.raises(ValueError, match="precisa de"):
        run_benchmark(
            Benchmark.FIFTY_FIFTY,
            source=source,
            rules=latest_symbol_rules(tmp_path),
            costs=CostModel(load_fee_schedule(FEES)),
            capital=Decimal(1000),
        )
    with pytest.raises(ValueError, match="sem regras"):
        run_benchmark(
            Benchmark.BUY_AND_HOLD_BTC,
            source=source,
            rules={},
            costs=CostModel(load_fee_schedule(FEES)),
            capital=Decimal(1000),
        )


def test_cli_benchmarks(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("CI_DATA_DIR", str(tmp_path))
    monkeypatch.chdir(Path(__file__).resolve().parents[2])
    runner = CliRunner()
    args = ["backtest", "benchmarks", "--start", "2026-10", "--end", "2026-11"]
    missing = runner.invoke(cli.app, args)
    assert missing.exit_code == 1
    assert "ERRO em" in missing.output
    setup_data(tmp_path)
    result = runner.invoke(cli.app, [*args, "--capital", "10000"])
    assert result.exit_code == 0, result.output
    out = result.output
    for label in (
        "Comprar e segurar BTC",
        "Aportes mensais em BTC (DCA)",
        "50/50 BTC/ETH rebalanceado todo mês",
    ):
        assert label in out
    assert "2 rebalanceamentos" in out
    assert "NÃO" not in out
    listing = runner.invoke(cli.app, ["research", "registry"])
    assert "Tentativas distintas de 'benchmark-dca-btc': 1" in listing.output
    pages = list((tmp_path / "reports" / "backtests").glob("*.html"))
    assert len(pages) == 3
    dca = next(p for p in pages if "Aportes mensais" in p.read_text(encoding="utf-8"))
    text = dca.read_text(encoding="utf-8")
    assert "Você colocou 10.000,00 USDT e terminou com" in text
    assert 'class="ref"' in text  # dashed line with the money deposited so far
    assert "1 execução," in out
