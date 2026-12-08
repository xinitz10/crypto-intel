"""Experiment registry (F2.12): append-only, hash-chained, counts attempts."""

import json
from datetime import UTC, datetime
from pathlib import Path

import polars as pl
import pytest

from crypto_intel.reporting import registry as reg

T = datetime(2026, 12, 8, 18, tzinfo=UTC)


def entry(par: str = "BTCUSDT", data: str = "d1", status: str = "ok") -> reg.Entry:
    return reg.Entry(
        recorded_at=T,
        strategy="comprar-e-segurar",
        params={"par": par},
        status=status,
        run_id="abc",
        fingerprints={"data_hash": data},
        metrics={"cagr": 0.1, "sharpe": 1.2, "max_drawdown": 0.3, "trades": 1},
        report="r.html",
    )


def test_record_appends_and_counts_distinct_attempts(tmp_path: Path) -> None:
    assert reg.verify(tmp_path) == []
    assert reg.record(entry(), tmp_path) == 1
    assert reg.record(entry(), tmp_path) == 1  # the very same run again: not a new attempt
    assert reg.record(entry(par="ETHUSDT"), tmp_path) == 2
    assert reg.record(entry(data="d2"), tmp_path) == 3  # new data = new attempt
    failed = reg.Entry(T, "comprar-e-segurar", {"par": "XRPUSDT"}, "falhou", error="sem dados")
    assert reg.record(failed, tmp_path) == 4  # failures count too
    entries = reg.verify(tmp_path)
    assert len(entries) == 5
    assert reg.trial_counts(entries) == {"comprar-e-segurar": 4}
    assert entries[-1]["status"] == "falhou"
    assert entries[-1]["error"] == "sem dados"
    assert reg.metric(entries[0], "sharpe") == 1.2
    assert reg.metric(entries[-1], "sharpe") is None
    assert reg.metric({"metrics": "x"}, "sharpe") is None
    table = pl.read_parquet(tmp_path / reg.PARQUET)
    assert table.height == 5
    assert table["cagr"].to_list()[:1] == [0.1]


def test_tampering_is_detected(tmp_path: Path) -> None:
    for par in ("A", "B", "C"):
        reg.record(entry(par=par), tmp_path)
    path = tmp_path / reg.JSONL
    lines = path.read_text(encoding="utf-8").splitlines()

    path.write_text("\n".join([lines[0], lines[2]]) + "\n", encoding="utf-8")  # deleted one
    with pytest.raises(reg.RegistryError, match="apagada"):
        reg.verify(tmp_path)

    edited = json.loads(lines[1])
    edited["metrics"]["sharpe"] = 9.9
    path.write_text("\n".join([lines[0], json.dumps(edited), lines[2]]) + "\n", encoding="utf-8")
    with pytest.raises(reg.RegistryError):
        reg.verify(tmp_path)
    with pytest.raises(reg.RegistryError):
        reg.record(entry(), tmp_path)  # never append to a broken registry

    path.write_text("not json\n", encoding="utf-8")
    with pytest.raises(reg.RegistryError, match="JSON"):
        reg.verify(tmp_path)
    path.write_text("[1, 2]\n", encoding="utf-8")
    with pytest.raises(reg.RegistryError, match="objeto"):
        reg.verify(tmp_path)


def test_cutting_the_end_is_detected(tmp_path: Path) -> None:
    for par in ("A", "B", "C"):
        reg.record(entry(par=par), tmp_path)
    path = tmp_path / reg.JSONL
    lines = path.read_text(encoding="utf-8").splitlines()
    path.write_text("\n".join(lines[:2]) + "\n", encoding="utf-8")  # last line removed
    with pytest.raises(reg.RegistryError, match="apagadas do fim"):
        reg.verify(tmp_path)
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    assert len(reg.verify(tmp_path)) == 3
    head = tmp_path / reg.HEAD
    saved = head.read_text(encoding="utf-8")
    head.unlink()
    with pytest.raises(reg.RegistryError, match="âncora"):
        reg.verify(tmp_path)
    head.write_text("nope", encoding="utf-8")
    with pytest.raises(reg.RegistryError, match="JSON"):
        reg.verify(tmp_path)
    head.write_text("[]", encoding="utf-8")
    with pytest.raises(reg.RegistryError, match="objeto"):
        reg.verify(tmp_path)
    head.write_text(saved, encoding="utf-8")
    assert len(reg.verify(tmp_path)) == 3


def test_repeats() -> None:
    rows = [
        {"strategy": "s", "trial_key": "a"},
        {"strategy": "s", "trial_key": "b"},
        {"strategy": "s", "trial_key": "a"},
        {"strategy": "t", "trial_key": "a"},
    ]
    assert reg.repeats(rows) == [False, False, True, False]


def test_trial_key_ignores_run_details() -> None:
    a = entry()
    b = reg.Entry(T, a.strategy, a.params, "falhou", fingerprints={"data_hash": "d1"})
    assert a.trial_key() == b.trial_key()
    assert a.trial_key() != entry(par="ETHUSDT").trial_key()
