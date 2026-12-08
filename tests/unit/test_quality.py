from datetime import UTC, datetime, timedelta
from pathlib import Path

import polars as pl

from crypto_intel.core.clock import SimulatedClock
from crypto_intel.core.market import BarInterval
from crypto_intel.data.normalize.klines import BAR_SCHEMA
from crypto_intel.data.quality import (
    CHECK_BAD_TICK,
    CHECK_FROZEN,
    CHECK_GAP,
    CHECK_HALT,
    CHECK_MARKET_MOVE,
    CHECK_SPIKE,
    CHECK_VOLUME,
    QualityConfig,
    check_bars,
    classify_shared_events,
)
from crypto_intel.data.quality_report import build_quality_report

H = timedelta(hours=1)
START = datetime(2024, 1, 1, tzinfo=UTC)
CFG = QualityConfig(window_bars=24)


def bars(symbol: str, closes: list[float], quote_volume: list[float] | None = None) -> pl.DataFrame:
    """Hourly bars that wiggle ±0.5% around ``closes`` (synthetic, for tests only)."""
    n = len(closes)
    opens = [closes[0], *closes[:-1]]
    data: dict[str, object] = {
        "source": ["test"] * n,
        "instrument_id": [f"BINANCE:{symbol}"] * n,
        "interval": ["1h"] * n,
        "open_time": [START + i * H for i in range(n)],
        "event_time": [START + (i + 1) * H for i in range(n)],
        "available_time": [START + (i + 1) * H for i in range(n)],
        "ingest_time": [START] * n,
        "open": opens,
        "high": [max(o, c) * 1.005 for o, c in zip(opens, closes, strict=True)],
        "low": [min(o, c) * 0.995 for o, c in zip(opens, closes, strict=True)],
        "close": closes,
        "volume": [10.0] * n,
        "quote_volume": quote_volume or [1000.0] * n,
        "trades": [50] * n,
        "taker_buy_base_volume": [5.0] * n,
        "taker_buy_quote_volume": [500.0] * n,
    }
    return pl.DataFrame(data, schema=BAR_SCHEMA)


def wiggle(n: int, base: float = 100.0) -> list[float]:
    return [base * (1.003 if i % 2 else 0.997) for i in range(n)]


def checks(df: pl.DataFrame) -> list[str]:
    return check_bars(df, BarInterval.H1, CFG)["check"].to_list()


def test_clean_series_has_no_findings() -> None:
    assert checks(bars("AUSDT", wiggle(100))) == []


def test_spike_that_stays_is_a_spike() -> None:
    closes = wiggle(60) + [130.0] * 40
    assert checks(bars("AUSDT", closes)) == [CHECK_SPIKE]


def test_spike_that_reverts_is_a_possible_bad_tick() -> None:
    closes = wiggle(60)
    closes[50] = 140.0  # one absurd close, back to normal on the next bar
    found = checks(bars("AUSDT", closes))
    assert found[0] == CHECK_BAD_TICK


def test_gap_and_frozen_feed() -> None:
    df = bars("AUSDT", wiggle(60)).filter(pl.col("open_time") != START + 30 * H)
    assert checks(df) == [CHECK_GAP]
    flat = bars("BUSDT", [100.0] * 60)
    flat = flat.with_columns(
        pl.when(pl.col("open_time").is_between(START + 10 * H, START + 14 * H))
        .then(pl.lit(0, dtype=pl.Int64))
        .otherwise(pl.col("trades"))
        .alias("trades"),
        pl.col("close").alias("high"),
        pl.col("close").alias("low"),
    )
    frozen = check_bars(flat, BarInterval.H1, CFG).filter(pl.col("check") == CHECK_FROZEN)
    assert frozen["bars"].to_list() == [5]


def test_volume_without_price_move() -> None:
    n = 60
    quote = [1000.0] * n
    quote[40] = 100_000.0
    closes = [100.0] * n
    df = bars("AUSDT", closes, quote_volume=quote).with_columns(
        pl.when(pl.col("open_time") == START + 40 * H)
        .then(pl.col("close"))
        .otherwise(pl.col("high"))
        .alias("high"),
        pl.when(pl.col("open_time") == START + 40 * H)
        .then(pl.col("close"))
        .otherwise(pl.col("low"))
        .alias("low"),
    )
    assert checks(df) == [CHECK_VOLUME]


def test_shared_events_are_market_events() -> None:
    frames: list[pl.DataFrame] = []
    for i in range(6):
        closes = wiggle(60) + [80.0] * 40  # everybody drops 20% in the same hour
        df = bars(f"C{i}USDT", closes).filter(pl.col("open_time") != START + 20 * H)
        frames.append(check_bars(df, BarInterval.H1, CFG))
    lonely = bars("ZUSDT", wiggle(60)).filter(pl.col("open_time") != START + 33 * H)
    frames.append(check_bars(lonely, BarInterval.H1, CFG))
    classified = classify_shared_events(pl.concat(frames), CFG)
    by_check = dict(classified.group_by("check").len().iter_rows())
    assert by_check == {CHECK_HALT: 6, CHECK_MARKET_MOVE: 6, CHECK_GAP: 1}
    assert "mesma lacuna em 6 moedas" in classified["detail"].to_list()


def test_report_is_written_in_portuguese(tmp_path: Path) -> None:
    folder = tmp_path / "normalized" / "bars" / "BINANCE_AUSDT" / "1h"
    folder.mkdir(parents=True)
    closes = wiggle(60)
    closes[50] = 140.0
    bars("AUSDT", closes).write_parquet(folder / "2024-01.parquet")
    clock = SimulatedClock(datetime(2024, 1, 10, tzinfo=UTC))
    report = build_quality_report(["AUSDT", "MISSINGUSDT"], clock, cfg=CFG, root=tmp_path)
    assert report.symbols == 1
    assert report.candles == 60
    assert report.path is not None and report.path.exists()
    text = report.path.read_text(encoding="utf-8")
    assert "# Relatório de qualidade dos dados" in text
    assert "## Picos que voltam logo depois" in text
    assert "AUSDT, 2024-01-03 02:00 UTC" in text
