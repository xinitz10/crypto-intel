"""Feature engine (F3.01): incremental = vectorised, and no feature sees the future."""

import math
from datetime import timedelta
from pathlib import Path

import pytest

from crypto_intel.data.sources import HistoricalBarSource
from crypto_intel.features.engine import FEATURES, FeatureEngine, FeatureRow, features_frame

from .test_m1 import D1, DAYS, INSTS, START, setup_data, write
from .test_screening import random_walk

END = START + timedelta(days=DAYS)


def incremental(source: HistoricalBarSource) -> list[FeatureRow]:
    engine = FeatureEngine()
    return [engine.on_bar(b) for b in source.events()]


def close(a: float | None, b: float | None) -> bool:
    if a is None or b is None:
        return a is None and b is None
    return math.isclose(a, b, rel_tol=1e-9, abs_tol=1e-12)


@pytest.mark.parametrize("kind", ["trend", "random"])
def test_parity(tmp_path: Path, kind: str) -> None:
    if kind == "trend":
        setup_data(tmp_path)
    else:
        write(tmp_path, "BTCUSDT", random_walk(40_000, 11, 0.03))
        write(tmp_path, "ETHUSDT", random_walk(2_000, 12, 0.05))
    source = HistoricalBarSource(INSTS, D1, START, END, root=tmp_path)
    rows = incremental(source)
    frame = features_frame(source.frame())
    vec = {(r["instrument_id"], r["open_time"]): r for r in frame.iter_rows(named=True)}
    assert len(rows) == frame.height == 2 * DAYS
    diffs = [
        (
            row.instrument,
            row.open_time,
            name,
            row.values[name],
            vec[(row.instrument, row.open_time)][name],
        )
        for row in rows
        for name in FEATURES
        if not close(row.values[name], vec[(row.instrument, row.open_time)][name])
    ]
    assert not diffs, diffs[:5]
    last = rows[-1].values
    assert all(last[name] is not None for name in FEATURES if name != "taker_buy7")


def test_no_feature_sees_the_future(tmp_path: Path) -> None:
    setup_data(tmp_path)
    full = incremental(HistoricalBarSource(INSTS, D1, START, END, root=tmp_path))
    cut = START + timedelta(days=300)
    part = incremental(HistoricalBarSource(INSTS, D1, START, cut, root=tmp_path))
    assert part == full[: len(part)]
    frame_full = features_frame(HistoricalBarSource(INSTS, D1, START, END, root=tmp_path).frame())
    frame_part = features_frame(HistoricalBarSource(INSTS, D1, START, cut, root=tmp_path).frame())
    assert frame_part.equals(frame_full.filter(frame_full["open_time"] < cut))


def test_known_values(tmp_path: Path) -> None:
    setup_data(tmp_path)
    rows = incremental(HistoricalBarSource(INSTS, D1, START, END, root=tmp_path))
    btc = [r for r in rows if r.instrument == INSTS[0]]
    rising = btc[230].values  # day 230 of a steady rise
    falling = btc[470].values  # deep in the fall
    assert rising["sma50_gap"] is not None and rising["sma50_gap"] > 0
    assert falling["sma50_gap"] is not None and falling["sma50_gap"] < 0
    assert rising["ret_30d"] is not None and rising["ret_30d"] > 0
    assert rising["adx14"] is not None and 0 <= rising["adx14"] <= 100
    assert btc[0].values["ret_1d"] is None  # nothing before the first bar
    assert btc[199].values["sma200_gap"] is not None and btc[198].values["sma200_gap"] is None


def test_cli_features(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from typer.testing import CliRunner  # noqa: PLC0415

    from crypto_intel.interfaces import cli  # noqa: PLC0415

    from .test_m1 import ROOT  # noqa: PLC0415

    monkeypatch.setenv("CI_DATA_DIR", str(tmp_path))
    monkeypatch.chdir(ROOT)
    run = CliRunner()
    assert run.invoke(cli.app, ["research", "features"]).exit_code == 1
    setup_data(tmp_path)
    result = run.invoke(cli.app, ["research", "features", "--date", "2024-08-15"])
    assert result.exit_code == 0, result.output
    assert "BTCUSDT 2024-08-15" in result.output
    assert "Força da tendência, ADX" in result.output
    assert run.invoke(cli.app, ["research", "features", "--date", "15/08/2024"]).exit_code == 1
    latest = run.invoke(cli.app, ["research", "features"])  # no date: the last stored day
    assert latest.exit_code == 0, latest.output
    assert f"BTCUSDT {START + timedelta(days=DAYS - 1):%Y-%m-%d}" in latest.output


def test_cli_scores(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from typer.testing import CliRunner  # noqa: PLC0415

    from crypto_intel.interfaces import cli  # noqa: PLC0415

    from .test_m1 import ROOT  # noqa: PLC0415

    monkeypatch.setenv("CI_DATA_DIR", str(tmp_path))
    monkeypatch.chdir(ROOT)
    run = CliRunner()
    assert run.invoke(cli.app, ["research", "scores"]).exit_code == 1
    setup_data(tmp_path)
    early = run.invoke(cli.app, ["research", "scores", "--date", "2024-08-15"])
    assert early.exit_code == 0, early.output
    assert "n/d" in early.output  # less than a year of past values yet
    assert "BTCUSDT: sem notas neste dia" in early.output
    latest = run.invoke(cli.app, ["research", "scores", "--historico", "3"])
    assert latest.exit_code == 0, latest.output
    assert "Principais fatores, BTCUSDT" in latest.output
    assert "Notas dos últimos dias, ETHUSDT" in latest.output
    assert "dos dias anteriores" in latest.output
    assert "→" in latest.output  # raw indicator value shown next to its score
