"""Market State snapshot (F3.03): what the system knew about the market at a moment.

A ``MarketStateSnapshot`` freezes, for one cut-off time (``as_of``), each asset's
indicators and dimension scores plus an equal-weight market aggregate. Only rows
whose ``available_time`` is at or before ``as_of`` are used, so a snapshot for a
past date can be rebuilt later from the stored candles and must come out
**byte-for-byte identical** (the SPEC's acceptance test).

Bytes are canonical JSON: sorted keys, no spaces, floats rounded to ``DECIMALS``
places (so tiny platform differences in ``log``/``exp`` do not change the file).
The snapshot carries:

* ``schema_version``: bump when the layout changes;
* ``method_hash``: fingerprint of the feature list, dimension recipe and score
  parameters, so a snapshot made with a different method is recognisable;
* ``inputs_hash``: running hash of every feature row used, so a change in the
  stored data (a repaired candle, say) is detected.

Files live at ``<root>/intelligence/snapshots/v<schema>/<interval>/<day>.json`` and are
write-once: saving a different snapshot over an existing one is refused.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

from crypto_intel.data.storage import atomic_write_bytes
from crypto_intel.features.engine import FEATURES, FeatureRow
from crypto_intel.intelligence.narrative import explain_asset, explain_market
from crypto_intel.intelligence.regimes import RegimeParams, RegimeRow
from crypto_intel.intelligence.scores import DIMENSIONS, ScoreParams, ScoreRow, confidence_label

SCHEMA_VERSION = 4
DECIMALS = 8


def _r(x: float | None) -> float | None:
    return None if x is None else round(x, DECIMALS)


def _canonical(obj: object) -> bytes:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()


def method_hash(params: ScoreParams, regime: RegimeParams | None = None) -> str:
    rp = regime or RegimeParams()
    recipe = {
        "regimes": [rp.trend_band, rp.vol_high, rp.confirm_days],
        "features": list(FEATURES),
        "dimensions": {k: [list(fs) for fs in v] for k, v in DIMENSIONS.items()},
        "params": {"window": params.window, "min_history": params.min_history},
        "schema_version": SCHEMA_VERSION,
    }
    return hashlib.sha256(_canonical(recipe)).hexdigest()[:16]


def _row_payload(row: FeatureRow) -> bytes:
    return _canonical(
        [row.instrument, row.open_time.isoformat(), [_r(row.values[f]) for f in FEATURES]]
    )


class InputsChain:
    """Running hash over feature rows in time order: one digest per prefix, O(n) total."""

    def __init__(self) -> None:
        self.digest = hashlib.sha256(b"crypto-intel/snapshot-inputs").hexdigest()

    def add(self, row: FeatureRow) -> str:
        self.digest = hashlib.sha256(self.digest.encode() + _row_payload(row)).hexdigest()
        return self.digest


@dataclass(frozen=True)
class MarketStateSnapshot:
    as_of: datetime
    interval: str
    day: str  # the candle day it describes (YYYY-MM-DD); names the file
    payload: dict[str, Any]

    def to_bytes(self) -> bytes:
        return _canonical(self.payload) + b"\n"

    @property
    def sha256(self) -> str:
        return hashlib.sha256(self.to_bytes()).hexdigest()


def _asset(
    feat: FeatureRow, score: ScoreRow, reg: RegimeRow | None, stale: bool, window: int
) -> dict[str, Any]:
    dims: dict[str, Any] = {}
    for name, d in score.dimensions.items():
        dims[name] = (
            None
            if d is None
            else {
                "score": _r(d.score),
                "confidence": _r(d.confidence),
                "confidence_label": d.confidence_label,
                "confidence_parts": {
                    "history": d.history,
                    "window": window,
                    "coverage": _r(d.coverage),
                    "agreement": _r(d.agreement),
                    "features": len(DIMENSIONS[name]),
                },
                "contributors": [
                    {"feature": f, "score": _r(v), "value": _r(feat.values[f])}
                    for f, v in d.contributors
                ],
            }
        )
    asset: dict[str, Any] = {
        "instrument": feat.instrument,
        "bar_open_time": feat.open_time.isoformat(),
        "available_time": feat.available_time.isoformat(),
        "stale": stale,
        "features": {f: _r(feat.values[f]) for f in FEATURES},
        "dimensions": dims,
        "regime": None
        if reg is None
        else {"regime": reg.regime, "raw": reg.raw, "days": reg.days_in_regime},
    }
    asset["text"] = explain_asset(asset)
    return asset


def _market(assets: list[dict[str, Any]]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for name in DIMENSIONS:
        got = [a["dimensions"][name] for a in assets if not a["stale"]]
        have = [d for d in got if d is not None]
        if not have:
            out[name] = None
            continue
        conf = sum(d["confidence"] for d in have) / len(have)
        out[name] = {
            "score": _r(sum(d["score"] for d in have) / len(have)),
            "confidence": _r(conf),
            "confidence_label": confidence_label(conf),
            "assets": len(have),
        }
    return out


Row = tuple[FeatureRow, ScoreRow, RegimeRow | None, str]


def build_snapshot(
    rows: list[Row],
    as_of: datetime,
    interval: str,
    bar_seconds: int,
    params: ScoreParams,
    day: str,
) -> MarketStateSnapshot:
    """Snapshot at ``as_of`` from (features, scores, regime, inputs digest) in time order.

    Rows with ``available_time`` after ``as_of`` are ignored. An asset whose latest
    row is older than one bar before ``as_of`` is kept but marked ``stale`` and left
    out of the market aggregate.
    """
    last: dict[str, tuple[FeatureRow, ScoreRow, RegimeRow | None]] = {}
    digest = InputsChain().digest
    for feat, score, reg, chain in rows:
        if feat.available_time > as_of:
            break
        last[feat.instrument] = (feat, score, reg)
        digest = chain
    assets = [
        _asset(f, s, g, (as_of - f.available_time).total_seconds() >= bar_seconds, params.window)
        for f, s, g in (last[k] for k in sorted(last))
    ]
    payload = {
        "schema_version": SCHEMA_VERSION,
        "method_hash": method_hash(params),
        "inputs_hash": digest,
        "as_of": as_of.isoformat(),
        "day": day,
        "interval": interval,
        "assets": assets,
        "market": _market(assets),
        "notes": "confidence and market aggregate are heuristics (equal weight), not validated",
        "units": {
            "ret_*": "log return (simple change = exp(x) - 1)",
            "vol_*": "annualised, fraction (0.5 = 50%)",
            "scores": "-100..+100, percentile against the asset's own past",
        },
    }
    payload["text"] = explain_market(payload)
    return MarketStateSnapshot(as_of, interval, day, payload)


def with_chain(
    feats: list[FeatureRow], scores: list[ScoreRow], regimes: list[RegimeRow] | None = None
) -> list[Row]:
    chain = InputsChain()
    regs: list[RegimeRow | None] = list(regimes) if regimes is not None else [None] * len(feats)
    return [(f, s, g, chain.add(f)) for f, s, g in zip(feats, scores, regs, strict=True)]


def snapshot_path(root: Path, interval: str, day: str) -> Path:
    return root / "intelligence" / "snapshots" / f"v{SCHEMA_VERSION}" / interval / f"{day}.json"


class SnapshotMismatchError(FileExistsError):
    """A different snapshot already exists for that date; nothing was overwritten."""


def save_snapshot(snap: MarketStateSnapshot, root: Path) -> tuple[Path, bool]:
    """Write once. Returns (path, created). Same bytes again: (path, False)."""
    path = snapshot_path(root, snap.interval, snap.day)
    payload = snap.to_bytes()
    if path.exists():
        if path.read_bytes() == payload:
            return path, False
        raise SnapshotMismatchError(str(path))
    atomic_write_bytes(path, payload)
    return path, True
