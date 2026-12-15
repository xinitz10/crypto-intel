"""Drift monitor (F4.10): pause a strategy that behaves far outside what its backtest showed.

Bands come from the strategy's own backtest, on data before the paper start, widened by a
margin (default 1.5x) because two weeks are a small sample:

* **drawdown**: the deepest fall from a peak in the backtest x margin;
* **losing streak**: the longest run of losing trades x margin (rounded up);
* **frequency**: trades per day above 3x the backtest's rate (at least 1 a day) means the
  strategy is firing far more than designed (a bug, bad data).

A strategy outside its bands is **paused**: from that moment it opens nothing new (its
emergency level is ``BLOCK_NEW``), positions are still managed and can be closed. Pauses
are kept as time intervals so the deterministic replay of the paper robot sees exactly
when each one started and ended; resuming is manual.
"""

from __future__ import annotations

import json
import math
from collections.abc import Callable, Sequence
from dataclasses import asdict, dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

from crypto_intel.core.clock import ensure_utc
from crypto_intel.data.storage import atomic_write
from crypto_intel.risk.kill_switch import KillLevel

DEFAULT_MARGIN = 1.5
FREQUENCY_FACTOR = 3.0
MIN_TRADES_PER_DAY = 1.0
MIN_DAYS_FOR_FREQUENCY = 2.0  # one busy day alone is too noisy to judge the frequency
MIN_BACKTEST_TRADES = 5  # fewer trades than this: the backtest says too little for bands


@dataclass(frozen=True)
class DriftBands:
    max_drawdown: float  # fraction: 0.12 = 12%
    max_losing_streak: int
    max_trades_per_day: float

    @classmethod
    def from_backtest(
        cls,
        equity: Sequence[float],
        trade_pnls: Sequence[float],
        days: float,
        margin: float = DEFAULT_MARGIN,
    ) -> DriftBands:
        rate = len(trade_pnls) / days if days > 0 else 0.0
        return cls(
            max_drawdown=round(max_drawdown(equity) * margin, 6),
            max_losing_streak=max(1, math.ceil(losing_streak(trade_pnls) * margin)),
            max_trades_per_day=round(max(rate * FREQUENCY_FACTOR, MIN_TRADES_PER_DAY), 6),
        )


def max_drawdown(equity: Sequence[float]) -> float:
    peak, worst = 0.0, 0.0
    for v in equity:
        peak = max(peak, v)
        if peak > 0:
            worst = max(worst, (peak - v) / peak)
    return worst


def losing_streak(trade_pnls: Sequence[float]) -> int:
    best = run = 0
    for pnl in trade_pnls:
        run = run + 1 if pnl < 0 else 0
        best = max(best, run)
    return best


def drift_reasons(
    bands: DriftBands, equity: Sequence[float], trade_pnls: Sequence[float], days: float
) -> list[str]:
    """Plain pt-BR reasons why the strategy is outside its bands (empty = inside)."""
    out: list[str] = []
    dd = max_drawdown(equity)
    if dd > bands.max_drawdown:
        out.append(
            f"queda de {dd * 100:.1f}% passou do limite de {bands.max_drawdown * 100:.1f}%"
            " (maior queda do backtest, com folga de 50%)"
        )
    streak = losing_streak(trade_pnls)
    if streak > bands.max_losing_streak:
        out.append(f"{streak} perdas seguidas passaram do limite de {bands.max_losing_streak}")
    if days >= MIN_DAYS_FOR_FREQUENCY:
        rate = len(trade_pnls) / days
        if rate > bands.max_trades_per_day:
            out.append(
                f"{rate:.1f} operações por dia passaram do limite de {bands.max_trades_per_day:.1f}"
            )
    return out


# -- persistence (paper robot) ---------------------------------------------------------


def save_bands(path: Path, bands: dict[str, DriftBands]) -> None:
    data = {k: asdict(v) for k, v in sorted(bands.items())}
    atomic_write(path, lambda p: p.write_text(json.dumps(data, indent=1), encoding="utf-8"))


def load_bands(path: Path) -> dict[str, DriftBands]:
    if not path.is_file():
        return {}
    raw: dict[str, dict[str, Any]] = json.loads(path.read_text(encoding="utf-8"))
    return {
        k: DriftBands(
            float(v["max_drawdown"]), int(v["max_losing_streak"]), float(v["max_trades_per_day"])
        )
        for k, v in raw.items()
    }


@dataclass
class Pauses:
    """Pause intervals per strategy: ``{"t1": [{"start": ..., "end": ..., "reasons": [...]}]}``."""

    path: Path

    def _read(self) -> dict[str, list[dict[str, Any]]]:
        if not self.path.is_file():
            return {}
        return json.loads(self.path.read_text(encoding="utf-8"))

    def _write(self, data: dict[str, list[dict[str, Any]]]) -> None:
        atomic_write(
            self.path,
            lambda p: p.write_text(json.dumps(data, ensure_ascii=False, indent=1), "utf-8"),
        )

    def is_paused(self, key: str) -> bool:
        return any(p.get("end") is None for p in self._read().get(key, []))

    def pause(self, key: str, at: datetime, reasons: list[str]) -> bool:
        """Start a pause (no-op if already paused). Returns True when a new one started."""
        if self.is_paused(key):
            return False
        data = self._read()
        data.setdefault(key, []).append(
            {"start": ensure_utc(at).isoformat(), "end": None, "reasons": reasons}
        )
        self._write(data)
        return True

    def resume(self, key: str, at: datetime) -> bool:
        data = self._read()
        for p in data.get(key, []):
            if p.get("end") is None:
                p["end"] = ensure_utc(at).isoformat()
                self._write(data)
                return True
        return False

    def last_end(self, key: str) -> datetime | None:
        """When the latest pause of ``key`` ended (None if never paused or still paused)."""
        spans = self._read().get(key, [])
        if not spans or spans[-1].get("end") is None:
            return None
        return ensure_utc(datetime.fromisoformat(str(spans[-1]["end"])))

    def reasons(self, key: str) -> list[str]:
        """Reasons of the pause in force (empty when not paused)."""
        for p in self._read().get(key, []):
            if p.get("end") is None:
                return [str(r) for r in p.get("reasons", [])]
        return []

    def timeline(
        self, key: str, base: Callable[[datetime], KillLevel]
    ) -> Callable[[datetime], KillLevel]:
        """The switch level for one strategy: the global one, raised to BLOCK_NEW in pauses."""
        spans = [
            (
                ensure_utc(datetime.fromisoformat(str(p["start"]))),
                ensure_utc(datetime.fromisoformat(str(p["end"]))) if p.get("end") else None,
            )
            for p in self._read().get(key, [])
        ]

        def level_at(t: datetime) -> KillLevel:
            level = base(t)
            for start, end in spans:
                if t >= start and (end is None or t < end):
                    return max(level, KillLevel.BLOCK_NEW)
            return level

        return level_at
