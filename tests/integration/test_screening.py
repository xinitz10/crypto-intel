"""Vectorised screening (F2.15): signals identical to the event-driven M1."""

import random
from datetime import UTC, datetime
from pathlib import Path

import polars as pl
import pytest
from typer.testing import CliRunner

from crypto_intel.backtest import screening
from crypto_intel.backtest.screening import m1_parity, m1_signals, screen_m1
from crypto_intel.data.sources import HistoricalBarSource
from crypto_intel.interfaces import cli
from crypto_intel.reporting.registry import Entry
from crypto_intel.reporting.registry import record as record_run
from crypto_intel.strategies.medium.m1_trend import M1Params

from .test_m1 import D1, DAYS, END, INSTS, ROOT, START, path, setup_data, write, write_rules


def random_walk(base: float, seed: int, sigma: float) -> list[float]:
    rng = random.Random(seed)  # noqa: S311 - test noise, not security
    out = [base]
    for _ in range(DAYS - 1):
        out.append(out[-1] * (1 + rng.gauss(0, sigma)))
    return out


@pytest.mark.parametrize(
    "params",
    [M1Params(), M1Params(lookbacks=(10, 30), atr_window=10, vol_window=15)],
)
def test_parity_trend_data(tmp_path: Path, params: M1Params) -> None:
    setup_data(tmp_path)
    parity = m1_parity(HistoricalBarSource(INSTS, D1, START, END, root=tmp_path), params)
    assert parity.ok, parity.mismatches
    assert parity.engine_signals == 2 * (DAYS - params.warmup + 1)


@pytest.mark.parametrize("seed", [1, 2, 3])
def test_parity_random_walks(tmp_path: Path, seed: int) -> None:
    write(tmp_path, "BTCUSDT", random_walk(40_000, seed, 0.03))
    write(tmp_path, "ETHUSDT", random_walk(2_000, seed + 100, 0.05))
    params = M1Params(lookbacks=(5, 20, 60), atr_window=14, vol_window=20)
    parity = m1_parity(HistoricalBarSource(INSTS, D1, START, END, root=tmp_path), params)
    assert parity.ok, parity.mismatches


def test_parity_catches_a_difference(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    setup_data(tmp_path)
    source = HistoricalBarSource(INSTS, D1, START, END, root=tmp_path)

    def off_by_one(bars: pl.DataFrame, params: M1Params) -> pl.DataFrame:
        # the classic bug: using a lookback one bar too short
        short = M1Params(tuple(n - 1 for n in params.lookbacks), params.atr_window)
        return m1_signals(bars, short)

    monkeypatch.setattr(screening, "m1_signals", off_by_one)
    parity = screening.m1_parity(source, M1Params())
    assert not parity.ok
    assert parity.mismatches


def test_screen_follows_trend(tmp_path: Path) -> None:
    write(tmp_path, "BTCUSDT", path(40_000, 0.01))
    write(tmp_path, "ETHUSDT", path(2_000, 0.015))
    frame = HistoricalBarSource(INSTS, D1, START, END, root=tmp_path).frame()
    res = screen_m1(frame, M1Params(), cost_per_side=0.002)
    assert res.equity[-1] > 1.0  # rode the rise, got out in the fall
    assert 0 < res.exposure < 1
    assert res.changes >= 2
    free = screen_m1(frame, M1Params(), cost_per_side=0.0)
    assert free.equity[-1] > res.equity[-1]  # costs hurt
    assert len(res.times) == len(res.equity) == DAYS


def test_cli_screen(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("CI_DATA_DIR", str(tmp_path))
    monkeypatch.chdir(ROOT)
    run = CliRunner()
    args = ["research", "screen", "--start", "2024-06", "--end", "2025-04"]
    assert run.invoke(cli.app, [*args, "--lookbacks", "20,x"]).exit_code == 1
    assert run.invoke(cli.app, args).exit_code == 1  # no data yet
    setup_data(tmp_path)
    result = run.invoke(cli.app, [*args, "--lookbacks", "10,30,60;20,60,120"])
    assert result.exit_code == 0, result.output
    out = result.output
    assert "todos idênticos" in out
    assert "10,30,60" in out and "20,60,120" in out
    assert "(2 tentativas)" in out
    assert "20,60,120 (padrão)" in out
    assert "NÃO são o que a M1 renderia" in out
    again = run.invoke(cli.app, [*args, "--lookbacks", "10,30,60;20,60,120;100,150"])
    assert "todos idênticos" in again.output
    first_count = out.split("simulador")[1].split(" sinais")[0]
    assert first_count == again.output.split("simulador")[1].split(" sinais")[0]
    reg = run.invoke(cli.app, ["research", "registry"])
    assert "triagem" in reg.output
    assert "Tentativas distintas de 'm1-trend': 3" in reg.output  # repeats not counted


def test_cli_validate(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("CI_DATA_DIR", str(tmp_path))
    monkeypatch.chdir(ROOT)
    run = CliRunner()
    args = ["research", "validate", "--start", "2024-07", "--end", "2025-04"]
    assert run.invoke(cli.app, args).exit_code == 1  # no data
    setup_data(tmp_path)
    result = run.invoke(cli.app, args)
    assert result.exit_code == 0, result.output
    out = result.output
    for title in ("Deflated Sharpe", "(PBO)", "Walk-forward", "Monte Carlo"):
        assert title in out
    assert "período curto demais" in out  # 10 months is not enough for walk-forward
    assert "18 variações" in out
    assert "Conclusão:" in out
    assert "Tentativas consideradas: 180" in out  # 18 + the other grids (6 x 27)
    assert (
        not (tmp_path / "research").exists()
        or "m1-trend" not in run.invoke(cli.app, ["research", "registry"]).output
    )  # validating is not a new attempt


def test_cli_validate_long_period(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("CI_DATA_DIR", str(tmp_path))
    monkeypatch.chdir(ROOT)
    write(tmp_path, "BTCUSDT", random_walk(40_000, 5, 0.03))
    write(tmp_path, "ETHUSDT", random_walk(2_000, 6, 0.04))
    write_rules(tmp_path)
    result = CliRunner().invoke(
        cli.app, ["research", "validate", "--start", "2024-01", "--end", "2025-04"]
    )
    assert result.exit_code == 0, result.output


def test_validate_counts_every_idea_of_the_project(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Rule of 16/12: luck tests count all attempts together, not only this strategy's."""
    monkeypatch.setenv("CI_DATA_DIR", str(tmp_path))
    monkeypatch.chdir(ROOT)
    setup_data(tmp_path)
    for i in range(30):
        record_run(
            Entry(datetime(2026, 12, 1, tzinfo=UTC), "outra-ideia", {"v": str(i)}, "ok"),
            tmp_path / "research",
        )
    args = ["research", "validate", "--start", "2024-07", "--end", "2025-04"]
    result = CliRunner().invoke(cli.app, args)
    assert result.exit_code == 0, result.output
    assert "Tentativas consideradas: 210, todas as ideias do projeto somadas" in result.output
    assert (
        "desta estratégia: 18; outras ideias, com as variações das validações: 192" in result.output
    )


def test_old_factor_studies_count_one_attempt_per_horizon(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Studies recorded before 17/12 23h kept 3 horizons in one line: they count as 3."""
    monkeypatch.setenv("CI_DATA_DIR", str(tmp_path))
    monkeypatch.chdir(ROOT)
    setup_data(tmp_path)
    for par in ("BTCUSDT", "ETHUSDT"):
        record_run(
            Entry(
                datetime(2026, 12, 17, tzinfo=UTC),
                "fator:mvrv",
                {"fator": "mvrv", "par": par, "horizontes": "1,7,30"},
                "ok",
            ),
            tmp_path / "research",
        )
    args = ["research", "validate", "--start", "2024-07", "--end", "2025-04"]
    result = CliRunner().invoke(cli.app, args)
    assert result.exit_code == 0, result.output
    assert "Tentativas consideradas: 186," in result.output  # 18 + 6 x 27 grids + 2 x 3
