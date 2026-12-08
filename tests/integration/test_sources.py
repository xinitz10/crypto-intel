"""Historical bars replayed as events (F2.03), from stored Parquet files."""

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import pytest
from typer.testing import CliRunner

from crypto_intel.backtest.event_loop import EventLoop
from crypto_intel.core.clock import SimulatedClock
from crypto_intel.core.events import Bar, Event
from crypto_intel.core.market import BarInterval
from crypto_intel.data.ingest.live import merge_bars
from crypto_intel.data.normalize.klines import normalize_klines, raw_klines_frame
from crypto_intel.data.sources import HistoricalBarSource, MissingDataError
from crypto_intel.interfaces import cli

H1 = BarInterval.H1
T0 = datetime(2026, 11, 30, 22, 0, tzinfo=UTC)


def ms(t: datetime) -> int:
    return int(t.timestamp() * 1000)


def store(root: Path, symbol: str, closes: list[str]) -> None:
    rows: list[list[object]] = []
    for i, c in enumerate(closes):
        t = T0 + i * H1.duration
        end = ms(t + H1.duration) - 1
        rows.append([ms(t), c, c, c, c, "2.5", end, "250.0", 7, "1", "100", "0"])
    bars = normalize_klines(
        raw_klines_frame(rows),
        source="test",
        instrument_id=f"BINANCE:{symbol}",
        interval=H1,
        ingest_time=T0,
    )
    merge_bars(root, f"BINANCE:{symbol}", H1, bars)


def test_replays_bars_in_point_in_time_order(tmp_path: Path) -> None:
    store(tmp_path, "BTCUSDT", ["90000.01", "90100.5", "90200", "90300"])
    store(tmp_path, "ETHUSDT", ["3000.1", "3001.2", "3002.3", "3003.4"])
    source = HistoricalBarSource(
        ["BINANCE:ETHUSDT", "BINANCE:BTCUSDT"],
        H1,
        start=T0,
        end=T0 + timedelta(hours=3),  # crosses the month boundary, excludes the 4th bar
        root=tmp_path,
    )
    events = list(source.events())
    assert len(events) == 6
    assert [e.instrument for e in events[:2]] == ["BINANCE:BTCUSDT", "BINANCE:ETHUSDT"]
    first = events[0]
    assert first.close == Decimal("90000.01")  # no float noise
    assert first.event_time == T0 + timedelta(hours=1)
    assert first.available_time > first.event_time
    assert first.event_id == "bar:BINANCE:BTCUSDT:1h:20261130T2200"

    clock = SimulatedClock(T0)
    loop = EventLoop(clock)
    seen: list[Bar] = []

    def on_bar(event: Event) -> None:
        assert isinstance(event, Bar)
        assert clock.now() >= event.available_time
        seen.append(event)

    loop.subscribe(Bar, on_bar)
    loop.add_source(source)
    assert loop.run() == 6
    assert [b.close for b in seen if b.instrument.endswith("ETHUSDT")] == [
        Decimal("3000.1"),
        Decimal("3001.2"),
        Decimal("3002.3"),
    ]


def test_missing_instrument_fails_closed(tmp_path: Path) -> None:
    store(tmp_path, "BTCUSDT", ["90000"])
    source = HistoricalBarSource(
        ["BINANCE:BTCUSDT", "BINANCE:XYZUSDT"], H1, T0, T0 + timedelta(days=1), tmp_path
    )
    with pytest.raises(MissingDataError, match="XYZUSDT"):
        source.frame()
    empty_window = HistoricalBarSource(
        ["BINANCE:BTCUSDT"], H1, T0 - timedelta(days=9), T0, tmp_path
    )
    with pytest.raises(MissingDataError):
        list(empty_window.events())


def test_cli_backtest_replay(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("CI_DATA_DIR", str(tmp_path))
    store(tmp_path, "BTCUSDT", ["90000", "90100", "90200", "90300"])
    store(tmp_path, "ETHUSDT", ["3000", "3001", "3002", "3003"])
    runner = CliRunner()
    result = runner.invoke(
        cli.app, ["backtest", "replay", "--start", "2026-11", "--end", "2026-12"]
    )
    assert result.exit_code == 0, result.output
    assert "Candles reproduzidos: 8 (2 pares, 1h)" in result.output
    assert "Entregues antes da hora: 0" in result.output
    assert "Rodadas idênticas: sim" in result.output
    missing = runner.invoke(
        cli.app,
        ["backtest", "replay", "--start", "2026-11", "--end", "2026-12", "--symbols", "XYZUSDT"],
    )
    assert missing.exit_code == 1
    assert "XYZUSDT" in missing.output


def test_cli_ledger_demo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("CI_DATA_DIR", str(tmp_path))
    rows: list[list[object]] = []
    start = datetime(2026, 10, 1, tzinfo=UTC)
    for i, c in enumerate(["50000", "60000"]):
        t = start + timedelta(days=30 * i)
        end = ms(t + timedelta(days=1)) - 1
        rows.append([ms(t), c, c, c, c, "2.5", end, "250.0", 7, "1", "100", "0"])
    bars = normalize_klines(
        raw_klines_frame(rows),
        source="test",
        instrument_id="BINANCE:BTCUSDT",
        interval=BarInterval.D1,
        ingest_time=start,
    )
    merge_bars(tmp_path, "BINANCE:BTCUSDT", BarInterval.D1, bars)
    result = CliRunner().invoke(
        cli.app,
        [
            "backtest",
            "ledger-demo",
            "--start",
            "2026-10",
            "--end",
            "2026-11",
            "--fee-rate",
            "0.001",
        ],
    )
    assert result.exit_code == 0, result.output
    # 1000 / (50000 * 1.001) = 0.01998 BTC; buy 999 + fee 0,999; sell 1.198,80 - fee 1,1988
    assert "Compra: 0.01998 BTCUSDT a 50.000,00 em 2026-10-01" in result.output
    assert "Caixa final:       1.197,60 USDT" in result.output
    assert "Taxas pagas:       2,20 USDT" in result.output
    assert "Resultado:         197,60 USDT" in result.output
    assert "Contas fecham (caixa - capital = resultado; diário confere): sim" in result.output
    monkeypatch.chdir(Path(__file__).resolve().parents[2])
    default_fee = CliRunner().invoke(
        cli.app, ["backtest", "ledger-demo", "--start", "2026-10", "--end", "2026-11"]
    )
    assert "Taxa por operação: 0,075%" in default_fee.output  # same table as the cost model
    missing = CliRunner().invoke(cli.app, ["backtest", "ledger-demo", "--symbol", "XYZUSDT"])
    assert missing.exit_code == 1
