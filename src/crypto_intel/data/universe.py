"""Point-in-time trading universe (SPEC §6.2).

At each rebalance time ``t`` (1st of the month, 00:00 UTC) the universe is chosen using
only daily bars with ``available_time <= t``:

1. drop excluded bases (stablecoins, fiat, wrapped/staking/tokenized, leveraged tokens);
2. require continuous trading history of at least ``min_history_days`` (a hole longer than
   ``continuity_break_days`` restarts the clock, which handles relistings such as LUNA);
3. require a recent bar (still trading) and enough bars in the ADV window;
4. rank by ADV (median daily quote volume over ``adv_window_days``) and keep the top
   ``max_assets`` above ``min_adv_usdt``.

Delisted symbols are part of the candidate set, so there is no survivorship bias.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any

import polars as pl
import yaml
from pydantic import BaseModel, ConfigDict, Field

from crypto_intel.core.clock import ensure_utc


class UniverseConfig(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    exchange: str
    market: str
    quote_asset: str
    max_assets: int = Field(gt=0, le=100)
    min_adv_usdt: float = Field(ge=0)
    adv_window_days: int = Field(gt=0)
    min_bars_in_window: int = Field(gt=0)
    min_history_days: int = Field(ge=0)
    continuity_break_days: int = Field(gt=1)
    max_staleness_days: int = Field(gt=0)
    rebalance: str = Field(pattern="^monthly$")
    history_start: str = Field(pattern=r"^\d{4}-\d{2}$")
    exclude_stablecoins: tuple[str, ...]
    exclude_fiat: tuple[str, ...]
    exclude_derivative_tokens: tuple[str, ...]
    leveraged_token_suffixes: tuple[str, ...]

    @property
    def history_start_date(self) -> date:
        year, month = self.history_start.split("-")
        return date(int(year), int(month), 1)


def load_universe_config(path: Path) -> UniverseConfig:
    raw: Any = yaml.safe_load(path.read_text(encoding="utf-8"))
    return UniverseConfig.model_validate(raw)


@dataclass(frozen=True)
class Exclusion:
    symbol: str
    base: str
    reason: str


def split_symbol(symbol: str, quote: str) -> str | None:
    """Return the base asset if ``symbol`` is quoted in ``quote``; otherwise None."""
    if symbol.endswith(quote) and len(symbol) > len(quote):
        return symbol[: -len(quote)]
    return None


def classify_candidates(
    symbols: list[str], cfg: UniverseConfig
) -> tuple[list[str], list[Exclusion]]:
    """Split symbols into candidates and exclusions (with the reason, in pt-BR)."""
    bases = {b for s in symbols if (b := split_symbol(s, cfg.quote_asset))}
    candidates: list[str] = []
    excluded: list[Exclusion] = []
    for symbol in symbols:
        base = split_symbol(symbol, cfg.quote_asset)
        if base is None:
            continue
        reason: str | None = None
        if base in cfg.exclude_stablecoins:
            reason = "stablecoin"
        elif base in cfg.exclude_fiat:
            reason = "moeda fiduciária"
        elif base in cfg.exclude_derivative_tokens:
            reason = "wrapped/staking/tokenizado (duplica outro ativo)"
        else:
            for suffix in cfg.leveraged_token_suffixes:
                # BTCUP is leveraged because BTC exists; JUP is not because J does not.
                if base.endswith(suffix) and base[: -len(suffix)] in bases:
                    reason = "token alavancado"
                    break
        if reason:
            excluded.append(Exclusion(symbol, base, reason))
        else:
            candidates.append(symbol)
    return candidates, excluded


UNIVERSE_SCHEMA: dict[str, pl.DataType] = {
    "rebalance_time": pl.Datetime("us", "UTC"),
    "available_time": pl.Datetime("us", "UTC"),
    "rank": pl.Int64(),
    "instrument_id": pl.String(),
    "adv_usdt": pl.Float64(),
    "history_days": pl.Int64(),
}


def select_universe(daily_bars: pl.DataFrame, at: datetime, cfg: UniverseConfig) -> pl.DataFrame:
    """Universe at ``at`` using only bars with ``available_time <= at`` (point-in-time)."""
    at = ensure_utc(at)
    known = daily_bars.filter(pl.col("available_time") <= at)
    if known.is_empty():
        return pl.DataFrame(schema=UNIVERSE_SCHEMA)
    window_start = at - timedelta(days=cfg.adv_window_days)
    stale_limit = at - timedelta(days=cfg.max_staleness_days + 1)
    brk = timedelta(days=cfg.continuity_break_days)

    segments = known.sort("instrument_id", "open_time").with_columns(
        ((pl.col("open_time") - pl.col("open_time").shift(1).over("instrument_id")) > brk)
        .fill_null(value=False)
        .cum_sum()
        .over("instrument_id")
        .alias("segment")
    )
    last_segment = segments.filter(
        pl.col("segment") == pl.col("segment").max().over("instrument_id")
    )
    stats = last_segment.group_by("instrument_id").agg(
        pl.col("open_time").min().alias("segment_start"),
        pl.col("open_time").max().alias("last_bar"),
        pl.col("quote_volume")
        .filter(pl.col("open_time") >= window_start)
        .median()
        .alias("adv_usdt"),
        (pl.col("open_time") >= window_start).sum().alias("bars_in_window"),
    )
    eligible = (
        stats.with_columns(
            ((pl.lit(at) - pl.col("segment_start")).dt.total_days())
            .cast(pl.Int64)
            .alias("history_days")
        )
        .filter(
            (pl.col("history_days") >= cfg.min_history_days)
            & (pl.col("last_bar") >= stale_limit)
            & (pl.col("bars_in_window") >= cfg.min_bars_in_window)
            & (pl.col("adv_usdt") >= cfg.min_adv_usdt)
        )
        .sort(["adv_usdt", "instrument_id"], descending=[True, False])
        .head(cfg.max_assets)
    )
    return eligible.select(
        pl.lit(at).cast(pl.Datetime("us", "UTC")).alias("rebalance_time"),
        pl.lit(at).cast(pl.Datetime("us", "UTC")).alias("available_time"),
        pl.int_range(1, pl.len() + 1, dtype=pl.Int64).alias("rank"),
        pl.col("instrument_id"),
        pl.col("adv_usdt").cast(pl.Float64),
        pl.col("history_days"),
    )


def build_universe_history(
    daily_bars: pl.DataFrame, rebalance_times: list[datetime], cfg: UniverseConfig
) -> pl.DataFrame:
    frames = [select_universe(daily_bars, t, cfg) for t in rebalance_times]
    return pl.concat(frames) if frames else pl.DataFrame(schema=UNIVERSE_SCHEMA)
