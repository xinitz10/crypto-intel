"""Experiment registry (F2.12, SPEC principle 6: every attempt counts).

Every backtest run is appended to ``registry.jsonl``, including runs that failed or
gave bad results: correcting for the number of attempts (Deflated Sharpe, PBO)
needs the attempts that were thrown away too. The file only grows. Each line
carries the hash of the previous line, so a deleted or edited line is detected by
:func:`verify`. A separate anchor file (``registry.head``) keeps the number of lines
and the hash of the last one, so cutting lines off the end is detected too. This
protects against accidents and casual edits, not against someone rewriting every
file on purpose; a copy outside the PC (Phase 3 backups) covers that. A Parquet
copy (``registry.parquet``) is rewritten after each record for analysis with
polars/DuckDB; the JSONL file is the source of truth.
"""

from __future__ import annotations

import hashlib
import json
import os
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

import polars as pl

GENESIS = "0" * 64
JSONL = "registry.jsonl"
PARQUET = "registry.parquet"
HEAD = "registry.head"


class RegistryError(RuntimeError):
    """The registry file was edited, truncated or reordered."""


@dataclass(frozen=True)
class Entry:
    recorded_at: datetime
    strategy: str
    params: Mapping[str, str]
    status: str  # "ok" or "falhou"
    run_id: str = ""
    fingerprints: Mapping[str, str] = field(default_factory=dict[str, str])
    metrics: Mapping[str, float | int | None] = field(default_factory=dict[str, float | int | None])
    report: str = ""
    error: str = ""

    def trial_key(self) -> str:
        """What makes two runs the same attempt: strategy, parameters and data."""
        payload = {
            "strategy": self.strategy,
            "params": dict(self.params),
            "data": self.fingerprints.get("data_hash", ""),
        }
        return hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()[:16]

    def to_record(self) -> dict[str, object]:
        return {
            "recorded_at": self.recorded_at.isoformat(),
            "strategy": self.strategy,
            "status": self.status,
            "run_id": self.run_id,
            "trial_key": self.trial_key(),
            "params": dict(self.params),
            "fingerprints": dict(self.fingerprints),
            "metrics": dict(self.metrics),
            "report": self.report,
            "error": self.error,
        }


def _line_hash(line: str) -> str:
    return hashlib.sha256(line.encode("utf-8")).hexdigest()


def _read_lines(path: Path) -> list[str]:
    if not path.exists():
        return []
    return [line for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def verify(folder: Path) -> list[dict[str, object]]:
    """Read every entry, checking the hash chain. Raises RegistryError if broken."""
    entries: list[dict[str, object]] = []
    previous = GENESIS
    for n, line in enumerate(_read_lines(folder / JSONL), start=1):
        try:
            record = json.loads(line)
        except json.JSONDecodeError as exc:
            raise RegistryError(f"linha {n} do registro não é JSON válido") from exc
        if not isinstance(record, dict):
            raise RegistryError(f"linha {n} do registro não é um objeto")
        typed: dict[str, object] = {str(k): v for k, v in record.items()}  # pyright: ignore[reportUnknownVariableType, reportUnknownArgumentType]
        if typed.get("prev_hash") != previous:
            raise RegistryError(
                f"linha {n} do registro não continua a anterior: "
                "alguma linha foi apagada, alterada ou trocada de lugar"
            )
        entries.append(typed)
        previous = _line_hash(line)
    _check_head(folder, len(entries), previous)
    return entries


def _check_head(folder: Path, count: int, last_hash: str) -> None:
    head = folder / HEAD
    if not head.exists():
        if count:
            raise RegistryError("falta o arquivo-âncora registry.head: o registro foi mexido")
        return
    try:
        anchor = json.loads(head.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise RegistryError("registry.head não é JSON válido") from exc
    if not isinstance(anchor, dict):
        raise RegistryError("registry.head não é um objeto")
    if anchor.get("count") != count or anchor.get("last_hash") != last_hash:  # pyright: ignore[reportUnknownMemberType]
        raise RegistryError(
            f"o registro tem {count} linha(s), mas a âncora espera {anchor.get('count')}: "  # pyright: ignore[reportUnknownMemberType]
            "linhas foram apagadas do fim ou acrescentadas por fora"
        )


def _write_head(folder: Path, count: int, last_hash: str) -> None:
    tmp = folder / (HEAD + ".tmp")
    tmp.write_text(json.dumps({"count": count, "last_hash": last_hash}), encoding="utf-8")
    tmp.replace(folder / HEAD)


def record(entry: Entry, folder: Path) -> int:
    """Append ``entry`` (after checking the chain) and refresh the Parquet copy.

    Returns how many distinct attempts this strategy has now.
    """
    folder.mkdir(parents=True, exist_ok=True)
    lines = _read_lines(folder / JSONL)
    verify(folder)
    previous = _line_hash(lines[-1]) if lines else GENESIS
    line = json.dumps(
        {**entry.to_record(), "prev_hash": previous}, sort_keys=True, ensure_ascii=False
    )
    with (folder / JSONL).open("a", encoding="utf-8") as fh:
        fh.write(line + "\n")
        fh.flush()
        os.fsync(fh.fileno())
    _write_head(folder, len(lines) + 1, _line_hash(line))
    entries = verify(folder)
    _write_parquet(entries, folder / PARQUET)
    return trial_counts(entries).get(entry.strategy, 0)


def repeats(entries: Sequence[Mapping[str, object]]) -> list[bool]:
    """For each entry, whether the same attempt (strategy, params, data) appeared before."""
    seen: set[tuple[str, str]] = set()
    out: list[bool] = []
    for e in entries:
        key = (str(e["strategy"]), str(e["trial_key"]))
        out.append(key in seen)
        seen.add(key)
    return out


def trial_counts(entries: Sequence[Mapping[str, object]]) -> dict[str, int]:
    """Distinct attempts per strategy (re-running the very same thing is not a new one)."""
    seen: dict[str, set[str]] = {}
    for e in entries:
        seen.setdefault(str(e["strategy"]), set()).add(str(e["trial_key"]))
    return {name: len(keys) for name, keys in sorted(seen.items())}


def attempts(entries: Sequence[Mapping[str, object]]) -> dict[str, int]:
    """Distinct attempts per name, where a factor study recorded before 17/12/2026 with
    several horizons in one line (``params["horizontes"] = "1,7,30"``) counts one attempt
    per horizon (each horizon looked at is a look at the data)."""
    counts = trial_counts(entries)
    for e in entries:
        params = e.get("params")
        if str(e["strategy"]).startswith("fator:") and isinstance(params, Mapping):
            looked = str(params.get("horizontes", ""))  # pyright: ignore[reportUnknownMemberType, reportUnknownArgumentType]
            if looked:
                counts[str(e["strategy"])] += looked.count(",")
    return counts


def metric(entry: Mapping[str, object], name: str) -> float | None:
    """Numeric metric of a loaded entry (None when absent)."""
    metrics = entry.get("metrics")
    if not isinstance(metrics, dict):
        return None
    value = metrics.get(name)  # pyright: ignore[reportUnknownMemberType, reportUnknownVariableType]
    return float(value) if isinstance(value, int | float) else None


def _write_parquet(entries: Sequence[Mapping[str, object]], path: Path) -> None:
    rows = [
        {
            "recorded_at": str(e["recorded_at"]),
            "strategy": str(e["strategy"]),
            "status": str(e["status"]),
            "run_id": str(e["run_id"]),
            "trial_key": str(e["trial_key"]),
            "params": json.dumps(e["params"], sort_keys=True, ensure_ascii=False),
            "fingerprints": json.dumps(e["fingerprints"], sort_keys=True),
            "cagr": metric(e, "cagr"),
            "sharpe": metric(e, "sharpe"),
            "max_drawdown": metric(e, "max_drawdown"),
            "trades": metric(e, "trades"),
            "report": str(e["report"]),
            "error": str(e["error"]),
        }
        for e in entries
    ]
    pl.DataFrame(rows, infer_schema_length=None).write_parquet(path)
