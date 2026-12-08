"""M1 trend following through the full chain (F2.16), on synthetic daily prices."""

import json
import math
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import pytest
from typer.testing import CliRunner

from crypto_intel.backtest.leakage import Trace, check_no_lookahead, spread_cutoffs
from crypto_intel.backtest.strategy_runner import StrategyResult, run_strategy
from crypto_intel.core.config import load_config
from crypto_intel.core.costs import CostModel, load_fee_schedule
from crypto_intel.core.events import Direction
from crypto_intel.core.market import BarInterval
from crypto_intel.data.ingest.binance_market import latest_symbol_rules
from crypto_intel.data.ingest.live import merge_bars
from crypto_intel.data.normalize.klines import normalize_klines, raw_klines_frame
from crypto_intel.data.sources import HistoricalBarSource
from crypto_intel.interfaces import cli
from crypto_intel.portfolio.sizing import SizingConfig
from crypto_intel.risk.engine import RiskLimits
from crypto_intel.strategies.medium.m1_trend import M1Params, M1Trend

ROOT = Path(__file__).resolve().parents[2]
FIXTURE = ROOT / "tests" / "fixtures" / "binance_api"
FEES = ROOT / "configs" / "fees" / "binance.yaml"
D1 = BarInterval.D1
START = datetime(2024, 1, 1, tzinfo=UTC)
DAYS = 480
END = START + timedelta(days=DAYS)
INSTS = ["BINANCE:BTCUSDT", "BINANCE:ETHUSDT"]


def ms(t: datetime) -> int:
    return int(t.timestamp() * 1000)


def path(base: float, wiggle: float) -> list[float]:
    """Up for 240 days, then down for 240 days, with a small daily wiggle."""
    out: list[float] = []
    for i in range(DAYS):
        trend = 1 + 0.004 * i if i < 240 else (1 + 0.004 * 240) * (1 - 0.003 * (i - 240))
        out.append(base * trend * (1 + wiggle * math.sin(i)))
    return out


def write(root: Path, symbol: str, prices: list[float]) -> None:
    rows: list[list[object]] = []
    for i, p in enumerate(prices):
        t = START + timedelta(days=i)
        nxt = prices[i + 1] if i + 1 < len(prices) else p
        rows.append(
            [
                ms(t),
                f"{p:.2f}",
                f"{max(p, nxt) * 1.01:.2f}",
                f"{min(p, nxt) * 0.99:.2f}",
                f"{nxt:.2f}",
                "1000",
                ms(t + timedelta(days=1)) - 1,
                "90000000",
                9,
                "1",
                "1",
                "0",
            ]
        )
    bars = normalize_klines(
        raw_klines_frame(rows),
        source="test",
        instrument_id=f"BINANCE:{symbol}",
        interval=D1,
        ingest_time=START,
    )
    merge_bars(root, f"BINANCE:{symbol}", D1, bars)


def setup_data(root: Path) -> None:
    write(root, "BTCUSDT", path(40_000, 0.01))
    write(root, "ETHUSDT", path(2_000, 0.015))
    write_rules(root)


def write_rules(root: Path) -> None:
    info = json.loads((FIXTURE / "exchange_info_btc_pepe.json").read_text())
    btc = next(s for s in info["symbols"] if s["symbol"] == "BTCUSDT")
    eth = json.loads(json.dumps(btc))
    eth["symbol"], eth["baseAsset"] = "ETHUSDT", "ETH"
    info["symbols"].append(eth)
    folder = root / "raw" / "binance_api" / "exchange_info" / "2026" / "12" / "08"
    folder.mkdir(parents=True)
    (folder / "20261208T060000Z_all_abcdefabcdef.json").write_text(json.dumps(info))


def runner(root: Path) -> Callable[[HistoricalBarSource], StrategyResult]:
    project = load_config(ROOT / "configs" / "base.yaml")
    rules = latest_symbol_rules(root)

    def run(src: HistoricalBarSource) -> StrategyResult:
        return run_strategy(
            M1Trend(),
            source=src,
            rules=rules,
            costs=CostModel(load_fee_schedule(FEES)),
            sizing=SizingConfig.from_project(project),
            limits=RiskLimits.from_project(project),
            capital=Decimal(4000),
        )

    return run


def test_m1_follows_the_trend_with_small_risk(tmp_path: Path) -> None:
    setup_data(tmp_path)
    res = runner(tmp_path)(HistoricalBarSource(INSTS, D1, START, END, tmp_path))
    longs = [s for s in res.signals if s.direction is Direction.LONG]
    flats = [s for s in res.signals if s.direction is Direction.FLAT]
    assert longs
    assert flats
    # no signal during the 121-day warm-up
    assert min(s.available_time for s in res.signals) >= START + timedelta(days=120)
    # bought in the up-trend, out after the turn
    assert res.fills[0].side.value == "BUY"
    assert all(res.ledger.balance(a) == 0 for a in ("BTC", "ETH"))
    assert len(res.trades) >= 2
    assert res.same_bar_fills == 0
    assert res.rejections == []
    assert res.sizing_errors == []
    assert res.ledger.reconcile() == {}
    # risk per trade: at most 0.25% of the equity at the time if the stop is hit
    top = max(p.equity for p in res.curve)
    for t in res.trades:
        assert t.risk_amount is not None
        assert t.risk_amount <= 0.0025 * top * 1.001
    # each position stays small (risk-based sizing), never above the 20% cap
    assert 0 < res.average_exposure < 0.2


def test_m1_params_and_rationale() -> None:
    params = M1Params()
    assert params.warmup == 121
    strategy = M1Trend()
    assert strategy.strategy_id == "m1-trend"


def test_m1_does_not_look_ahead(tmp_path: Path) -> None:
    setup_data(tmp_path)
    run = runner(tmp_path)

    def trace(src: HistoricalBarSource) -> Trace:
        res = run(src)
        return Trace(res.intents, res.fills, res.curve)

    src = HistoricalBarSource(INSTS, D1, START, END, tmp_path)
    results = check_no_lookahead(trace, src, spread_cutoffs(src, 3))
    for r in results:
        assert r.same_past, r.detail
    # while flat in a long down-trend a scrambled future may not flip the signal;
    # at least the cutoffs inside the trade must show the scramble was used
    assert any(r.future_changed for r in results)


def test_missing_rules(tmp_path: Path) -> None:
    setup_data(tmp_path)
    project = load_config(ROOT / "configs" / "base.yaml")
    with pytest.raises(ValueError, match="sem regras"):
        run_strategy(
            M1Trend(),
            source=HistoricalBarSource(INSTS, D1, START, END, tmp_path),
            rules={},
            costs=CostModel(load_fee_schedule(FEES)),
            sizing=SizingConfig.from_project(project),
            limits=RiskLimits.from_project(project),
            capital=Decimal(1000),
        )


def test_cli_strategy(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("CI_DATA_DIR", str(tmp_path))
    monkeypatch.chdir(ROOT)
    run = CliRunner()
    args = ["backtest", "strategy", "--start", "2024-01", "--end", "2025-04"]
    assert run.invoke(cli.app, [*args, "--strategy", "x"]).exit_code == 1
    missing = run.invoke(cli.app, args)
    assert missing.exit_code == 1
    setup_data(tmp_path)
    result = run.invoke(cli.app, args)
    assert result.exit_code == 0, result.output
    out = result.output
    assert "Estratégia m1-trend v1 em BTCUSDT, ETHUSDT" in out
    assert "Execuções no candle da decisão: 0 (tem de ser 0)" in out
    assert "Comparação com os benchmarks" in out
    assert "M1 (esta estratégia)" in out
    assert "Registro de experimentos: tentativa nº 2 de 'm1-trend'" in out  # the failure counted
    assert "Parte do capital investida, em média:" in out


def _invested(out: str) -> float:
    line = next(x for x in out.splitlines() if x.startswith("Parte do capital investida"))
    return float(line.split(":")[1].split("%")[0].strip().replace(".", "").replace(",", "."))


def test_cli_strategy_risk_simulation(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("CI_DATA_DIR", str(tmp_path))
    monkeypatch.chdir(ROOT)
    setup_data(tmp_path)
    config_before = (ROOT / "configs" / "base.yaml").read_bytes()
    run = CliRunner()
    args = ["backtest", "strategy", "--start", "2024-01", "--end", "2025-04"]
    base = run.invoke(cli.app, args)
    assert base.exit_code == 0, base.output
    assert "SIMULAÇÃO" not in base.output
    bigger = run.invoke(cli.app, [*args, "--risco-por-operacao", "1"])
    assert bigger.exit_code == 0, bigger.output
    assert "SIMULAÇÃO: risco por operação de 1,00%" in bigger.output
    assert _invested(bigger.output) > _invested(base.output)
    assert "tentativa nº 2 de 'm1-trend'" in bigger.output  # a new trial, not a repeat
    assert run.invoke(cli.app, [*args, "--risco-por-operacao", "7"]).exit_code == 1
    assert (ROOT / "configs" / "base.yaml").read_bytes() == config_before
