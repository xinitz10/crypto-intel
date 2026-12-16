"""Token migrations (renames) to settle in a backtest: ``old`` held -> sold as ``new``."""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from pathlib import Path

from crypto_intel.backtest.strategy_runner import Migration
from crypto_intel.core.market import BarInterval
from crypto_intel.data.ingest.binance_vision import load_bars
from crypto_intel.data.universe import UniverseConfig


def migrations_for(
    instruments: list[str],
    cfg: UniverseConfig,
    interval: BarInterval,
    start: datetime,
    end: datetime,
    root: Path | None = None,
    exchange: str = "BINANCE",
) -> tuple[list[str], dict[str, Migration], list[str]]:
    """Instruments to load (the run's plus the new coins), the migrations, and the renames
    left out because the new coin has no stored bars in the window (position stays frozen
    there, as before; reported, never hidden)."""
    quote = cfg.quote_asset
    by_old = {f"{exchange}:{r.old}{quote}": r for r in cfg.renames}
    loaded = list(instruments)
    migrations: dict[str, Migration] = {}
    missing: list[str] = []
    queue = [i for i in instruments if i in by_old]
    while queue:
        old = queue.pop(0)
        if old in migrations:
            continue
        r = by_old[old]
        new = f"{exchange}:{r.new}{quote}"
        bars = load_bars(new, interval, root)
        if bars.height:
            bars = bars.filter((bars["open_time"] >= start) & (bars["open_time"] < end))
        if not bars.height:
            missing.append(f"{r.old}→{r.new}")
            continue
        migrations[old] = Migration(old=old, new=new, ratio=Decimal(str(r.ratio)))
        if new not in loaded:
            loaded.append(new)
        if new in by_old:
            queue.append(new)
    return loaded, migrations, missing
