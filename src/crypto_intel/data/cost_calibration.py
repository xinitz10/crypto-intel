"""Calibration report for the cost model (F2.05): model vs. real order books.

For the latest stored depth snapshot of each symbol, buying N USDT is simulated by
walking the real asks; the average price paid above mid (half spread + slippage) is
compared with what ``CostModel`` predicts from the same snapshot's spread and depth.
Ratio real/model below 1 means the model is pessimistic (charges more than reality).
Fees are the same in both and are left out.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from pathlib import Path

import polars as pl

from crypto_intel.core.clock import Clock
from crypto_intel.core.costs import CostModel, FeeSchedule
from crypto_intel.data.liquidity import measure, walk_book
from crypto_intel.data.storage import atomic_write_bytes, data_dir

SIZES = (Decimal(100), Decimal(500), Decimal(1_000), Decimal(5_000), Decimal(20_000))
_NAME = re.compile(
    # older files (before 2026-12-08 afternoon) have no content hash at the end
    r"^(?P<stamp>\d{8}T\d{6}Z)_(?P<symbol>[A-Z0-9]+)_(?P<limit>\d+)(?:_[0-9a-f]+)?\.json$"
)


def latest_depth_files(root: Path) -> dict[str, Path]:
    """Latest snapshot per symbol (the deepest one when several were read together)."""
    best: dict[str, tuple[str, int, Path]] = {}
    for path in (root / "raw" / "binance_api" / "depth").rglob("*.json"):
        m = _NAME.match(path.name)
        if not m:
            continue
        key = (m["stamp"][:13], int(m["limit"]))  # same minute counts as the same reading
        symbol = m["symbol"]
        if symbol not in best or key > best[symbol][:2]:
            best[symbol] = (key[0], key[1], path)
    return {s: p for s, (_, _, p) in sorted(best.items())}


@dataclass(frozen=True)
class CalibrationReport:
    table: pl.DataFrame
    path: Path | None


def _bps(x: Decimal) -> float:
    return float(x * 10_000)


def calibrate(
    clock: Clock, *, sizes: tuple[Decimal, ...] = SIZES, root: Path | None = None
) -> CalibrationReport:
    root = root or data_dir()
    rows: list[dict[str, object]] = []
    for symbol, path in latest_depth_files(root).items():
        depth = json.loads(path.read_bytes())
        snap = measure(symbol, depth)
        model = CostModel(
            FeeSchedule(maker=Decimal(0), taker=Decimal(0)),
            spread_bps={symbol: snap.spread_bps},
            depth_1pct={symbol: snap.depth_ask_1pct},
        )
        for size in sizes:
            real = walk_book(depth, size).cost_fraction
            predicted = model.estimate(symbol, size).total / size
            rows.append(
                {
                    "symbol": symbol,
                    "snapshot": path.name.split("_", 1)[0],
                    "size_usdt": float(size),
                    "real_bps": None if real is None else _bps(real),
                    "model_bps": _bps(predicted),
                    "ratio": None if real is None or not predicted else float(real / predicted),
                }
            )
    table = pl.DataFrame(
        rows,
        schema={
            "symbol": pl.String(),
            "snapshot": pl.String(),
            "size_usdt": pl.Float64(),
            "real_bps": pl.Float64(),
            "model_bps": pl.Float64(),
            "ratio": pl.Float64(),
        },
    )
    if table.is_empty():
        return CalibrationReport(table, None)
    now = clock.now()
    target = root / "reports" / "costs" / f"{now:%Y-%m-%d}_calibracao.md"
    text = _render(table, now)
    atomic_write_bytes(target, text.encode("utf-8"))
    return CalibrationReport(table, target)


def pt(value: float, decimals: int = 2) -> str:
    """12345.678 -> 12.345,68."""
    return f"{value:,.{decimals}f}".replace(",", "_").replace(".", ",").replace("_", ".")


def _render(table: pl.DataFrame, now: datetime) -> str:
    lines = [
        f"# Calibração do modelo de custos — {now:%Y-%m-%d %H:%M} UTC",
        "",
        "Custo de **comprar** a mercado, acima do preço médio (meio spread + slippage), "
        "em bps (1 bps = 0,01%). *Real* = andando pelo livro de ofertas guardado; "
        "*modelo* = estimativa do `CostModel` com o spread e a profundidade do mesmo livro. "
        "Razão abaixo de 1 = o modelo cobra mais do que a realidade (pessimista, o desejado). "
        "Taxas ficam de fora porque são iguais nos dois.",
        "",
        "| Ativo | Livro de | Tamanho (USDT) | Real (bps) | Modelo (bps) | Real/modelo |",
        "|---|---|---:|---:|---:|---:|",
    ]
    for r in table.iter_rows(named=True):
        real = "livro lido insuficiente" if r["real_bps"] is None else pt(r["real_bps"])
        ratio = "-" if r["ratio"] is None else pt(r["ratio"])
        lines.append(
            f"| {r['symbol']} | {r['snapshot']} | {pt(r['size_usdt'], 0)} | {real} | "
            f"{pt(r['model_bps'])} | {ratio} |"
        )
    worst = table.filter(pl.col("ratio").is_not_null())
    if worst.height:
        top = worst.sort("ratio", descending=True).row(0, named=True)
        lines += [
            "",
            f"Maior razão: {pt(top['ratio'])} ({top['symbol']}, {pt(top['size_usdt'], 0)} USDT).",
            "Acima de 1 o modelo subestima o custo naquele caso.",
        ]
    return "\n".join(lines) + "\n"
