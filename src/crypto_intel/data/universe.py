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

import math
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any

import polars as pl
import yaml
from pydantic import BaseModel, ConfigDict, Field

from crypto_intel.core.clock import ensure_utc


class Rename(BaseModel):
    """A token migration: ``old`` stopped trading and continued as ``new``.

    ``ratio`` = units of the new token received per unit of the old one (MKR→SKY: 24000),
    so the price relation is ``old_price ≈ new_price * ratio``.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    old: str
    new: str
    ratio: float = Field(gt=0)
    evidence: str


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
    renames: tuple[Rename, ...] = ()
    max_spread_bps: float = Field(default=10.0, gt=0)
    min_depth_usdt_1pct: float = Field(default=50_000.0, ge=0)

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
    known = with_lineage(daily_bars.filter(pl.col("available_time") <= at), cfg)
    if known.is_empty():
        return pl.DataFrame(schema=UNIVERSE_SCHEMA)
    window_start = at - timedelta(days=cfg.adv_window_days)
    stale_limit = at - timedelta(days=cfg.max_staleness_days + 1)
    brk = timedelta(days=cfg.continuity_break_days)

    # Everything is grouped by lineage, so a renamed token keeps its history (MATIC→POL).
    segments = known.sort("lineage", "open_time").with_columns(
        ((pl.col("open_time") - pl.col("open_time").shift(1).over("lineage")) > brk)
        .fill_null(value=False)
        .cum_sum()
        .over("lineage")
        .alias("segment")
    )
    last_segment = segments.filter(pl.col("segment") == pl.col("segment").max().over("lineage"))
    stats = last_segment.group_by("lineage").agg(
        # the symbol that was trading at ``at`` (the latest one in the lineage)
        pl.col("instrument_id").sort_by("open_time").last().alias("instrument_id"),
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


def lineage_map(cfg: UniverseConfig) -> dict[str, str]:
    """instrument_id -> instrument_id of the latest symbol in its rename chain."""
    exchange = "BINANCE"
    parent = {
        f"{exchange}:{r.old}{cfg.quote_asset}": f"{exchange}:{r.new}{cfg.quote_asset}"
        for r in cfg.renames
    }
    resolved: dict[str, str] = {}
    for start in parent:
        current, seen = start, {start}
        while current in parent:
            current = parent[current]
            if current in seen:
                raise ValueError(f"rename cycle involving {start}")
            seen.add(current)
        resolved[start] = current
    return resolved


def with_lineage(bars: pl.DataFrame, cfg: UniverseConfig) -> pl.DataFrame:
    mapping = lineage_map(cfg)
    if bars.is_empty():
        return bars.with_columns(pl.lit(None, dtype=pl.String()).alias("lineage"))
    return bars.with_columns(pl.col("instrument_id").replace(mapping).alias("lineage"))


@dataclass(frozen=True)
class RenameCheck:
    rename: Rename
    old_last_day: date | None
    new_first_day: date | None
    implied_ratio: float | None
    ok: bool


def check_renames(
    daily_bars: pl.DataFrame, cfg: UniverseConfig, tolerance: float = 0.01
) -> list[RenameCheck]:
    """Confirm each configured rename with the data: the old pair stops, the new one starts
    within ``continuity_break_days`` and its first open ≈ the old last close / ratio."""
    checks: list[RenameCheck] = []
    for r in cfg.renames:
        old = daily_bars.filter(pl.col("instrument_id") == f"BINANCE:{r.old}{cfg.quote_asset}")
        new = daily_bars.filter(pl.col("instrument_id") == f"BINANCE:{r.new}{cfg.quote_asset}")
        if old.is_empty() or new.is_empty():
            checks.append(RenameCheck(r, None, None, None, ok=False))
            continue
        last = old.sort("open_time").tail(1)
        first = new.sort("open_time").head(1)
        last_day: datetime = last.item(0, "open_time")
        first_day: datetime = first.item(0, "open_time")
        implied = float(last.item(0, "close")) / float(first.item(0, "open"))
        gap_ok = timedelta(0) < first_day - last_day <= timedelta(days=cfg.continuity_break_days)
        checks.append(
            RenameCheck(
                r,
                last_day.date(),
                first_day.date(),
                implied,
                ok=gap_ok and abs(implied / r.ratio - 1) <= tolerance,
            )
        )
    return checks


@dataclass(frozen=True)
class RenameSuggestion:
    old: str
    new: str
    old_last_day: date
    new_first_day: date
    implied_ratio: float


def _round_ratio(value: float) -> float:
    """Nearest number with two significant digits (1, 100, 24000...)."""
    exponent = math.floor(math.log10(value)) - 1
    return round(value / 10**exponent) * 10**exponent


def suggest_renames(
    daily_bars: pl.DataFrame, cfg: UniverseConfig, tolerance: float = 0.001
) -> list[RenameSuggestion]:
    """Pairs that look like a migration but are not configured: one pair stops, another starts
    within ``continuity_break_days`` and opens at the old close divided by a round ratio.

    Suggestions only: a person confirms them before they go into ``configs/universe.yaml``.
    """
    if daily_bars.is_empty():
        return []
    ends = (
        daily_bars.sort("open_time")
        .group_by("instrument_id")
        .agg(
            pl.col("open_time").first().alias("first"),
            pl.col("open_time").last().alias("last"),
            pl.col("open").first().alias("first_open"),
            pl.col("close").last().alias("last_close"),
        )
    )
    stale = pl.duration(days=cfg.max_staleness_days + 1)
    stopped = ends.filter(pl.col("last") < pl.col("last").max() - stale)
    started = ends.filter(pl.col("first") > pl.col("first").min())
    pairs = stopped.join(started, how="cross", suffix="_new").filter(
        (pl.col("first_new") > pl.col("last"))
        & (pl.col("first_new") <= pl.col("last") + pl.duration(days=cfg.continuity_break_days))
        & (pl.col("first_open_new") > 0)
    )
    configured = {r.old for r in cfg.renames} | {r.new for r in cfg.renames}
    found: list[RenameSuggestion] = []
    for row in pairs.iter_rows(named=True):
        implied = float(row["last_close"]) / float(row["first_open_new"])
        if implied < 1:  # migrations hand out as many or more new tokens per old one
            continue
        target = _round_ratio(implied)
        if abs(implied / target - 1) > tolerance:
            continue
        old = split_symbol(str(row["instrument_id"]).split(":", 1)[1], cfg.quote_asset)
        new = split_symbol(str(row["instrument_id_new"]).split(":", 1)[1], cfg.quote_asset)
        if old and new and old not in configured and new not in configured:
            found.append(
                RenameSuggestion(old, new, row["last"].date(), row["first_new"].date(), implied)
            )
    return sorted(found, key=lambda x: x.old_last_day)


def build_universe_history(
    daily_bars: pl.DataFrame, rebalance_times: list[datetime], cfg: UniverseConfig
) -> pl.DataFrame:
    frames = [select_universe(daily_bars, t, cfg) for t in rebalance_times]
    return pl.concat(frames) if frames else pl.DataFrame(schema=UNIVERSE_SCHEMA)


@dataclass(frozen=True)
class LiveCheck:
    symbol: str
    spread_bps: float | None
    depth_usdt_1pct: float | None
    reasons: tuple[str, ...]

    @property
    def passes(self) -> bool:
        return not self.reasons


def live_check(
    symbol: str,
    *,
    tradable: bool | None,
    spread_bps: float | None,
    depth_usdt_1pct: float | None,
    error: str | None,
    cfg: UniverseConfig,
) -> LiveCheck:
    """Live filters on top of the point-in-time selection (fail closed: unknown = reject)."""
    reasons: list[str] = []
    if tradable is None:
        reasons.append("sem regras do par na Binance")
    elif not tradable:
        reasons.append("par não está negociando no spot")
    if error:
        reasons.append(f"livro de ofertas indisponível ({error})")
    elif spread_bps is None or depth_usdt_1pct is None:
        reasons.append("sem medição de liquidez")
    else:
        if spread_bps > cfg.max_spread_bps:
            reasons.append(f"spread {spread_bps:.1f} bps > {cfg.max_spread_bps:g}")
        if depth_usdt_1pct < cfg.min_depth_usdt_1pct:
            reasons.append(
                f"profundidade ±1% {depth_usdt_1pct:,.0f} < {cfg.min_depth_usdt_1pct:,.0f} USDT"
            )
    return LiveCheck(symbol, spread_bps, depth_usdt_1pct, tuple(reasons))
