"""Market State snapshot (F3.03): rebuilding a past date gives identical bytes."""

import hashlib
import json
from datetime import datetime, timedelta
from pathlib import Path

import pytest

from crypto_intel.data.sources import HistoricalBarSource
from crypto_intel.features.engine import FeatureEngine
from crypto_intel.intelligence.regimes import regime_rows
from crypto_intel.intelligence.scores import ScoreParams, score_rows
from crypto_intel.intelligence.snapshot import (
    MarketStateSnapshot,
    SnapshotMismatchError,
    build_snapshot,
    method_hash,
    save_snapshot,
    snapshot_path,
    with_chain,
)

from .test_m1 import D1, DAYS, INSTS, START, path, setup_data, write
from .test_screening import random_walk

END = START + timedelta(days=DAYS)
PARAMS = ScoreParams(window=100, min_history=30)
DAY = 86_400


def snapshot(root: Path, day: datetime, end: datetime = END) -> MarketStateSnapshot:
    engine = FeatureEngine()
    feats = [
        engine.on_bar(b) for b in HistoricalBarSource(INSTS, D1, START, end, root=root).events()
    ]
    scored = score_rows(feats, PARAMS)
    rows = with_chain(feats, scored, regime_rows(scored))
    as_of = max(f.available_time for f in feats if f.open_time.date() == day.date())
    return build_snapshot(rows, as_of, "1d", DAY, PARAMS, f"{day:%Y-%m-%d}")


def test_rebuilding_a_past_date_gives_identical_bytes(tmp_path: Path) -> None:
    setup_data(tmp_path)
    day = START + timedelta(days=300)
    full = snapshot(tmp_path, day)
    cut = snapshot(tmp_path, day, end=day + timedelta(days=1))
    again = snapshot(tmp_path, day)
    assert full.to_bytes() == cut.to_bytes() == again.to_bytes()
    data = json.loads(full.to_bytes())
    assert data["as_of"] == full.as_of.isoformat()
    assert data["day"] == f"{day:%Y-%m-%d}"
    assert [a["instrument"] for a in data["assets"]] == sorted(INSTS)
    assert all(a["bar_open_time"].startswith(f"{day:%Y-%m-%d}") for a in data["assets"])
    assert data["method_hash"] == method_hash(PARAMS) != method_hash(ScoreParams())
    trend = [a["dimensions"]["trend"]["score"] for a in data["assets"]]
    assert data["market"]["trend"]["score"] == pytest.approx(sum(trend) / 2, abs=1e-7)
    assert data["market"]["trend"]["assets"] == 2
    assert all(a["text"].startswith(a["instrument"].split(":")[1]) for a in data["assets"])
    assert data["text"].startswith("Mercado (")
    assert all(a["regime"] is not None for a in data["assets"])


def test_future_data_never_changes_and_past_data_always_changes(tmp_path: Path) -> None:
    day = START + timedelta(days=300)
    base = random_walk(40_000, 1, 0.03)
    eth = path(2_000, 0.05)
    roots = {k: tmp_path / k for k in ("base", "future", "past")}
    for k, root in roots.items():
        prices = list(base)
        if k == "future":
            prices[350] *= 1.2  # after the date
        if k == "past":
            prices[100] *= 1.2  # before the date
        write(root, "BTCUSDT", prices)
        write(root, "ETHUSDT", eth)
    snaps = {k: snapshot(root, day) for k, root in roots.items()}
    assert snaps["future"].to_bytes() == snaps["base"].to_bytes()
    a, b = (json.loads(snaps[k].to_bytes()) for k in ("base", "past"))
    assert a["inputs_hash"] != b["inputs_hash"]


def test_stale_asset_is_flagged_and_left_out_of_market(tmp_path: Path) -> None:
    root = tmp_path
    write(root, "BTCUSDT", random_walk(40_000, 2, 0.03))
    write(root, "ETHUSDT", random_walk(2_000, 3, 0.05)[:400])  # ETH stops 80 days early
    snap = snapshot(root, START + timedelta(days=450))
    data = json.loads(snap.to_bytes())
    eth = next(a for a in data["assets"] if a["instrument"].endswith("ETHUSDT"))
    btc = next(a for a in data["assets"] if a["instrument"].endswith("BTCUSDT"))
    assert eth["stale"] and not btc["stale"]
    assert data["market"]["trend"]["assets"] == 1
    assert data["market"]["trend"]["score"] == btc["dimensions"]["trend"]["score"]


def test_save_is_write_once(tmp_path: Path) -> None:
    setup_data(tmp_path)
    day = START + timedelta(days=300)
    snap = snapshot(tmp_path, day)
    out = tmp_path / "out"
    p, created = save_snapshot(snap, out)
    assert created and p == snapshot_path(out, "1d", snap.day)
    assert p.read_bytes() == snap.to_bytes()
    assert save_snapshot(snapshot(tmp_path, day), out) == (p, False)
    p.write_bytes(b"{}\n")
    with pytest.raises(SnapshotMismatchError):
        save_snapshot(snap, out)
    assert p.read_bytes() == b"{}\n"  # nothing overwritten


def test_cli_snapshot(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from typer.testing import CliRunner  # noqa: PLC0415

    from crypto_intel.interfaces import cli  # noqa: PLC0415

    from .test_m1 import ROOT  # noqa: PLC0415

    monkeypatch.setenv("CI_DATA_DIR", str(tmp_path))
    monkeypatch.chdir(ROOT)
    run = CliRunner()
    assert run.invoke(cli.app, ["research", "snapshot"]).exit_code == 1  # no data
    setup_data(tmp_path)
    assert run.invoke(cli.app, ["research", "snapshot", "--ate", "2025-04-20"]).exit_code == 1
    shown = run.invoke(cli.app, ["research", "snapshot"])
    assert shown.exit_code == 0, shown.output
    assert "Mercado" in shown.output and "SHA-256" in shown.output
    args = ["research", "snapshot", "--date", "2025-04-20", "--ate", "2025-04-24", "--salvar"]
    first = run.invoke(cli.app, args)
    assert first.exit_code == 0, first.output
    assert "Salvos 5 retrato(s) novo(s); 0 já existiam" in first.output
    again = run.invoke(cli.app, args)
    assert "Salvos 0 retrato(s) novo(s); 5 já existiam" in again.output
    saved = snapshot_path(tmp_path, "1d", "2025-04-24")
    single = run.invoke(cli.app, ["research", "snapshot", "--date", "2025-04-24"])
    assert saved.exists()
    assert hashlib.sha256(saved.read_bytes()).hexdigest() in single.output
    saved.write_bytes(b"{}\n")
    bad = run.invoke(cli.app, args)
    assert bad.exit_code == 1 and "DIFERENTE" in bad.output


def test_cli_regimes(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from typer.testing import CliRunner  # noqa: PLC0415

    from crypto_intel.interfaces import cli  # noqa: PLC0415

    from .test_m1 import ROOT  # noqa: PLC0415

    monkeypatch.setenv("CI_DATA_DIR", str(tmp_path))
    monkeypatch.chdir(ROOT)
    run = CliRunner()
    setup_data(tmp_path)
    early = run.invoke(cli.app, ["research", "regimes", "--date", "2024-08-15"])
    assert early.exit_code == 0, early.output
    assert "sem regimes ainda" in early.output
    out = run.invoke(cli.app, ["research", "regimes", "--salvar"])
    assert out.exit_code == 0, out.output
    assert "BTCUSDT: regime em" in out.output
    assert "Fica amanhã" in out.output
    csv = tmp_path / "research" / "regimes" / "BTCUSDT_1d.csv"
    text = csv.read_text(encoding="utf-8-sig")  # BOM so Excel reads the accents
    assert text.startswith("data;regime;regime_do_dia_sem_confirmacao;dias_desde_confirmacao")
    assert ";;" not in text.splitlines()[1]  # warm-up days without a regime are left out
    assert "Todos os dias" in out.output
