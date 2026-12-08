from datetime import UTC, datetime, timedelta
from pathlib import Path

import polars as pl
import pytest

from crypto_intel.data.universe import (
    UniverseConfig,
    build_universe_history,
    check_renames,
    classify_candidates,
    lineage_map,
    live_check,
    load_universe_config,
    select_universe,
    split_symbol,
    suggest_renames,
)

DAY = timedelta(days=1)


def make_cfg(**overrides: object) -> UniverseConfig:
    base: dict[str, object] = {
        "exchange": "binance",
        "market": "spot",
        "quote_asset": "USDT",
        "max_assets": 2,
        "min_adv_usdt": 1_000.0,
        "adv_window_days": 30,
        "min_bars_in_window": 25,
        "min_history_days": 60,
        "continuity_break_days": 7,
        "max_staleness_days": 2,
        "rebalance": "monthly",
        "history_start": "2022-01",
        "exclude_stablecoins": ["USDC", "FDUSD"],
        "exclude_fiat": ["EUR", "BRL"],
        "exclude_derivative_tokens": ["WBTC"],
        "leveraged_token_suffixes": ["UP", "DOWN"],
    }
    base.update(overrides)
    return UniverseConfig.model_validate(base)


def daily(symbol: str, start: datetime, days: int, volume: float) -> pl.DataFrame:
    opens = [start + i * DAY for i in range(days)]
    return pl.DataFrame(
        {
            "instrument_id": [f"BINANCE:{symbol}"] * days,
            "open_time": opens,
            # a daily bar is only known after it closes (+2 s of publication latency)
            "available_time": [t + DAY + timedelta(seconds=2) for t in opens],
            "quote_volume": [volume] * days,
        },
        schema={
            "instrument_id": pl.String(),
            "open_time": pl.Datetime("us", "UTC"),
            "available_time": pl.Datetime("us", "UTC"),
            "quote_volume": pl.Float64(),
        },
    )


def test_real_config_is_valid(repo_root: Path) -> None:
    cfg = load_universe_config(repo_root / "configs" / "universe.yaml")
    assert cfg.max_assets == 15
    assert cfg.quote_asset == "USDT"


def test_split_symbol() -> None:
    assert split_symbol("BTCUSDT", "USDT") == "BTC"
    assert split_symbol("USDT", "USDT") is None
    assert split_symbol("ETHBTC", "USDT") is None


def test_classification_rules() -> None:
    symbols = [
        "BTCUSDT",
        "BTCUPUSDT",
        "BTCDOWNUSDT",
        "JUPUSDT",
        "USDCUSDT",
        "EURUSDT",
        "WBTCUSDT",
        "ETHBTC",
    ]
    candidates, excluded = classify_candidates(symbols, make_cfg())
    # JUP ends with "UP" but "J" is not a listed asset, so it is not a leveraged token
    assert candidates == ["BTCUSDT", "JUPUSDT"]
    reasons = {e.symbol: e.reason for e in excluded}
    assert reasons["BTCUPUSDT"] == "token alavancado"
    assert reasons["BTCDOWNUSDT"] == "token alavancado"
    assert reasons["USDCUSDT"] == "stablecoin"
    assert reasons["EURUSDT"] == "moeda fiduciária"
    assert "WBTCUSDT" in reasons
    assert "ETHBTC" not in reasons  # other quote assets are simply ignored


def test_ranks_by_adv_and_caps_at_max_assets() -> None:
    start = datetime(2024, 1, 1, tzinfo=UTC)
    bars = pl.concat(
        [
            daily("AAAUSDT", start, 120, 5_000),
            daily("BBBUSDT", start, 120, 9_000),
            daily("CCCUSDT", start, 120, 7_000),
            daily("DDDUSDT", start, 120, 500),  # below min_adv_usdt
        ]
    )
    at = datetime(2024, 4, 1, tzinfo=UTC)
    universe = select_universe(bars, at, make_cfg())
    assert universe["instrument_id"].to_list() == ["BINANCE:BBBUSDT", "BINANCE:CCCUSDT"]
    assert universe["rank"].to_list() == [1, 2]


def test_point_in_time_ignores_future_bars() -> None:
    start = datetime(2024, 1, 1, tzinfo=UTC)
    at = datetime(2024, 4, 1, tzinfo=UTC)
    old = daily("OLDUSDT", start, 120, 2_000)
    # a huge volume spike that only happens after ``at`` must not change the past decision
    spike = daily("NEWUSDT", start, 91, 1_500).vstack(daily("NEWUSDT", start + 91 * DAY, 30, 1e12))
    universe = select_universe(pl.concat([old, spike]), at, make_cfg(max_assets=1))
    assert universe["instrument_id"].to_list() == ["BINANCE:OLDUSDT"]
    # the bar opened on the day before ``at`` closes exactly at ``at``: not yet available
    cut = pl.concat([old, spike]).filter(pl.col("available_time") <= at)
    assert cut["open_time"].max() == at - 2 * DAY


def test_requires_minimum_history() -> None:
    at = datetime(2024, 4, 1, tzinfo=UTC)
    young = daily("YOUNGUSDT", at - 40 * DAY, 39, 1e9)  # only 40 days old
    universe = select_universe(young, at, make_cfg())
    assert universe.is_empty()


def test_relisting_restarts_history_like_luna() -> None:
    first = datetime(2023, 1, 1, tzinfo=UTC)
    old_life = daily("LUNAUSDT", first, 100, 1e9)
    relisted = daily("LUNAUSDT", first + 200 * DAY, 45, 1e9)  # 100-day hole, then relisted
    at = first + 246 * DAY
    universe = select_universe(pl.concat([old_life, relisted]), at, make_cfg())
    # the history before the hole does not count: 46 days < 60 days minimum
    assert universe.is_empty()


def test_delisted_asset_leaves_universe() -> None:
    start = datetime(2024, 1, 1, tzinfo=UTC)
    gone = daily("GONEUSDT", start, 100, 1e9)  # last bar ~ 2024-04-09
    history = build_universe_history(
        gone,
        [datetime(2024, 4, 1, tzinfo=UTC), datetime(2024, 5, 1, tzinfo=UTC)],
        make_cfg(),
    )
    assert history["rebalance_time"].dt.month().to_list() == [4]


def test_config_rejects_unknown_keys() -> None:
    with pytest.raises(ValueError, match="extra"):
        make_cfg(unexpected=1)


def priced(symbol: str, start: datetime, days: int, price: float, volume: float) -> pl.DataFrame:
    return daily(symbol, start, days, volume).with_columns(
        pl.lit(price).alias("open"), pl.lit(price).alias("close")
    )


RENAME = {"old": "OLD", "new": "NEW", "ratio": 100, "evidence": "teste"}


def test_rename_keeps_history_and_reports_current_symbol() -> None:
    first = datetime(2024, 1, 1, tzinfo=UTC)
    old = priced("OLDUSDT", first, 100, 5.0, 1e9)
    new = priced("NEWUSDT", first + 103 * DAY, 30, 0.05, 1e9)  # 3-day pause, 1 OLD = 100 NEW
    bars = pl.concat([old, new])
    at = first + 134 * DAY
    cfg = make_cfg(renames=[RENAME])
    universe = select_universe(bars, at, cfg)
    # history counts from the OLD listing; the tradable symbol today is NEW
    assert universe["instrument_id"].to_list() == ["BINANCE:NEWUSDT"]
    assert universe["history_days"].item() == 134
    # without the rename NEW is only ~31 days old and is rejected
    assert select_universe(bars, at, make_cfg()).is_empty()
    # before the migration the universe names the symbol that was trading then
    before = select_universe(bars, first + 90 * DAY, cfg)
    assert before["instrument_id"].to_list() == ["BINANCE:OLDUSDT"]


def test_check_renames_against_data() -> None:
    first = datetime(2024, 1, 1, tzinfo=UTC)
    bars = pl.concat(
        [
            priced("OLDUSDT", first, 100, 5.0, 1e9),
            priced("NEWUSDT", first + 103 * DAY, 30, 0.05, 1e9),
        ]
    )
    good = check_renames(bars, make_cfg(renames=[RENAME]))
    assert [c.ok for c in good] == [True]
    wrong_ratio = check_renames(bars, make_cfg(renames=[{**RENAME, "ratio": 1}]))
    assert [c.ok for c in wrong_ratio] == [False]
    missing = check_renames(bars, make_cfg(renames=[{**RENAME, "new": "NOPE"}]))
    assert [c.ok for c in missing] == [False]


def test_suggest_renames_finds_unconfigured_migration() -> None:
    first = datetime(2024, 1, 1, tzinfo=UTC)
    bars = pl.concat(
        [
            priced("OLDUSDT", first, 100, 5.0, 1e9),
            priced("NEWUSDT", first + 103 * DAY, 30, 0.05, 1e9),
            priced("RANDUSDT", first + 102 * DAY, 30, 0.0371, 1e9),  # unrelated listing
            priced("BTCUSDT", first, 133, 50_000.0, 1e9),
        ]
    )
    found = suggest_renames(bars, make_cfg())
    assert [(s.old, s.new) for s in found] == [("OLD", "NEW")]
    assert suggest_renames(bars, make_cfg(renames=[RENAME])) == []


def test_rename_cycle_is_rejected() -> None:
    cycle = [RENAME, {**RENAME, "old": "NEW", "new": "OLD"}]
    with pytest.raises(ValueError, match="cycle"):
        lineage_map(make_cfg(renames=cycle))


def test_real_config_renames_are_unique(repo_root: Path) -> None:
    cfg = load_universe_config(repo_root / "configs" / "universe.yaml")
    olds = [r.old for r in cfg.renames]
    assert len(olds) == len(set(olds))
    assert {"MATIC", "FTM", "RNDR", "MKR"} <= set(olds)


def test_live_check_fails_closed() -> None:
    cfg = make_cfg()
    ok = live_check(
        "BTCUSDT", tradable=True, spread_bps=0.01, depth_usdt_1pct=1e7, error=None, cfg=cfg
    )
    assert ok.passes
    unknown = live_check(
        "XUSDT", tradable=None, spread_bps=None, depth_usdt_1pct=None, error=None, cfg=cfg
    )
    assert unknown.reasons == ("sem regras do par na Binance", "sem medição de liquidez")
    thin = live_check(
        "YUSDT", tradable=True, spread_bps=25.0, depth_usdt_1pct=1_000.0, error=None, cfg=cfg
    )
    assert len(thin.reasons) == 2
    broken = live_check(
        "ZUSDT", tradable=False, spread_bps=None, depth_usdt_1pct=None, error="Empty", cfg=cfg
    )
    assert not broken.passes
