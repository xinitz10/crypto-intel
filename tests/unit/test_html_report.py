"""HTML report of a run (F2.11)."""

import json
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from crypto_intel.reporting import html_report as hr
from crypto_intel.reporting import metrics as m

T0 = datetime(2025, 12, 30, 1, tzinfo=UTC)
FP = hr.Fingerprints("c" * 64, "d" * 64, "abc123def456", "e" * 64)


def curve(n: int = 200) -> list[m.EquityPoint]:
    return [
        m.EquityPoint(T0 + timedelta(hours=6 * i), 1000 + (i % 17) * 10 - i, invested=True)
        for i in range(n)
    ]


def report(title: str = "Teste <BTC>") -> hr.Report:
    pts = curve()
    return hr.Report(
        title=title,
        params={"par": "BTCUSDT", "capital (USDT)": "1000"},
        curve=pts,
        equity=m.equity_metrics(pts),
        trades=m.trade_metrics([]),
        fingerprints=FP,
        generated_at=datetime(2026, 12, 8, 18, tzinfo=UTC),
        extra_lines=["Beta ao BTCUSDT: 1,00   Correlação: 1,00"],
        checks=["Queda máxima do preço no período: 3,0%"],
    )


def test_run_id_is_reproducible() -> None:
    params = {"par": "BTCUSDT"}
    assert FP.run_id(params) == FP.run_id(dict(params))
    assert FP.run_id(params) != FP.run_id({"par": "ETHUSDT"})
    other = hr.Fingerprints("c" * 64, "f" * 64, "abc123def456", "e" * 64)
    assert other.run_id(params) != FP.run_id(params)  # different data, different id
    assert len(FP.run_id(params)) == 12


def test_git_commit(tmp_path: Path) -> None:
    assert hr.git_commit(tmp_path) == "desconhecido"
    git = tmp_path / ".git"
    (git / "refs" / "heads").mkdir(parents=True)
    (git / "HEAD").write_text("ref: refs/heads/main\n")
    assert hr.git_commit(tmp_path) == "desconhecido"
    (git / "packed-refs").write_text("# pack\n" + "1" * 40 + " refs/heads/main\n")
    assert hr.git_commit(tmp_path) == "1" * 12
    (git / "refs" / "heads" / "main").write_text("2" * 40 + "\n")
    assert hr.git_commit(tmp_path) == "2" * 12
    (git / "HEAD").write_text("3" * 40 + "\n")  # detached HEAD
    assert hr.git_commit(tmp_path) == "3" * 12


def test_data_hash() -> None:
    assert hr.data_hash(b"a") == hr.data_hash(b"a")
    assert hr.data_hash(b"a") != hr.data_hash(b"b")


def test_nice_ticks() -> None:
    assert hr.nice_ticks(918, 2151) == [1000, 1500, 2000]
    assert hr.nice_ticks(-0.52, 0.0) == pytest.approx([-0.4, -0.2, 0.0])
    assert hr.nice_ticks(5, 5) == [5]


def test_downsample_keeps_ends_and_lowest_point() -> None:
    pts = [m.EquityPoint(T0 + timedelta(hours=i), 100.0 + i) for i in range(5000)]
    pts[2345] = m.EquityPoint(pts[2345].time, 1.0)
    out = hr.downsample(pts, limit=100)
    assert len(out) <= 101
    assert out[0] == pts[0]
    assert out[-1] == pts[-1]
    assert pts[2345] in out
    assert [p.time for p in out] == sorted(p.time for p in out)
    assert hr.downsample(pts[:10]) == pts[:10]


def test_drawdown_series_matches_max_drawdown() -> None:
    pts = curve()
    series = hr.drawdown_series(pts)
    assert series[0] == 0.0
    assert all(v <= 0 for v in series)
    assert -min(series) == pytest.approx(m.max_drawdown(pts).depth)


def test_small_ranges_get_decimals_on_the_axis() -> None:
    pts = curve(3)
    svg = hr.line_chart("x", pts, [0.0, -0.001, -0.002], label="q", fmt="pct")
    assert "-0,10%" in svg
    assert "-0,20%" in svg


def test_deposited_series() -> None:
    pts = [
        m.EquityPoint(T0, 100.0),
        m.EquityPoint(T0 + timedelta(days=1), 220.0, flow=100.0),
        m.EquityPoint(T0 + timedelta(days=2), 230.0),
    ]
    assert list(hr.deposited_series(pts).values()) == [100.0, 200.0, 200.0]


def test_cell_color() -> None:
    assert hr.cell_color(0.0, 0.2) == ("#efefef", "#191919")
    assert hr.cell_color(0.2, 0.2) == ("#257de0", "#ffffff")  # strongest gain: series blue
    assert hr.cell_color(-0.5, 0.2) == ("#ec4647", "#ffffff")  # capped at full scale
    assert hr.cell_color(0.1, 0.0)[0] == "#efefef"


def test_render_has_everything_and_escapes_text() -> None:
    page = hr.render(report())
    assert page.startswith("<!DOCTYPE html>")
    assert "Teste &lt;BTC&gt;" in page
    assert "<BTC>" not in page
    for value in ("c" * 64, "d" * 64, "abc123def456", "e" * 64, FP.run_id(report().params)):
        assert value in page
    assert 'id="equity"' in page
    assert 'id="drawdown"' in page
    assert "Retorno por mês" in page
    assert "Beta ao BTCUSDT: 1,00 · Correlação: 1,00" in page
    assert "Conferência independente" in page
    assert 'title="Sharpe: retorno por unidade de oscilação' in page
    assert "<script src" not in page  # self-contained: works offline
    bare = hr.render(replace(report(), checks=()))
    assert "Conferência independente" not in bare


def test_write_report(tmp_path: Path) -> None:
    page = hr.write_report(report(), tmp_path / "out")
    run_id = FP.run_id(report().params)
    assert page.name == f"{run_id}.html"
    assert hr.write_report(report(), tmp_path / "out") == page  # same run: replaced
    assert len(list((tmp_path / "out").iterdir())) == 2
    data = json.loads(page.with_suffix(".json").read_text(encoding="utf-8"))
    assert data["run_id"] == run_id
    assert data["fingerprints"]["commit"] == "abc123def456"
    assert data["params"]["par"] == "BTCUSDT"
    assert data["equity"]["max_drawdown"] == pytest.approx(m.max_drawdown(curve()).depth)
