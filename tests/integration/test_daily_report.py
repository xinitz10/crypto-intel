# pyright: reportUnknownMemberType=false, reportUnknownVariableType=false
"""Daily report (F3.07): content, saving, the 08:00 schedule and failure handling."""

from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from crypto_intel.core.clock import SimulatedClock
from crypto_intel.intelligence.snapshot import snapshot_path
from crypto_intel.interfaces.scheduler import (
    _months_to_fetch,  # pyright: ignore[reportPrivateUsage]
    build_scheduler,
    daily_job,
    missed_today,
    next_report_time,
    refresh_external,
    run_steps,
)
from crypto_intel.reporting.daily import (
    _changes,  # pyright: ignore[reportPrivateUsage]
    build_daily_report,
    report_path,
)
from crypto_intel.reporting.market_state import load_market, snapshot_for

from .test_m1 import DAYS, INSTS, START, setup_data

LAST = START + timedelta(days=DAYS - 1)
NOW = LAST + timedelta(days=1, hours=11)  # 08:00 in São Paulo the day after the last candle


class FailingClient:
    def __getattr__(self, name: str) -> Any:
        raise RuntimeError("network down")


def test_report_content(tmp_path: Path) -> None:
    setup_data(tmp_path)
    data = load_market(INSTS, root=tmp_path)
    rep = build_daily_report(data, INSTS, NOW, tmp_path)
    md = rep.markdown
    assert rep.day == f"{LAST:%Y-%m-%d}"
    assert md.startswith(
        f"# Relatório diário de {NOW - timedelta(hours=3):%d/%m/%Y}: mercado até {LAST:%d/%m/%Y}"
    )
    assert "| Mercado (média simples) |" in md
    for section in ("## Resumo", "## Por ativo", "## O que mudou", "## Saúde dos dados"):
        assert section in md
    assert "| BTCUSDT |" in md and "| ETHUSDT |" in md
    assert snapshot_for(data, rep.day).sha256 in md  # same bytes as `ci research snapshot`
    assert "não é recomendação" in md
    late = build_daily_report(data, INSTS, NOW + timedelta(days=5))
    assert "**Atenção:** dados atrasados" in late.markdown


def test_changes_between_days() -> None:
    def payload(regime: str, trend: float) -> dict[str, Any]:
        dim = {"score": trend, "confidence_label": "alta"}
        return {
            "assets": [
                {
                    "instrument": "BINANCE:BTCUSDT",
                    "regime": {"regime": regime, "raw": regime, "days": 1},
                    "dimensions": {"trend": dim, "volatility": None, "buy_pressure": None},
                }
            ]
        }

    out = _changes(payload("bear", -60.0), payload("range", -10.0))
    assert out == [
        "BTCUSDT: regime mudou de lateral para **baixa**.",
        "BTCUSDT: tendência foi de -10 para -60 (-50 pontos).",
    ]
    assert _changes(payload("bear", -60.0), payload("bear", -50.0)) == []


def test_daily_job_writes_report_and_snapshot(tmp_path: Path) -> None:
    setup_data(tmp_path)
    clock = SimulatedClock(NOW)
    path = daily_job(clock, FailingClient(), root=tmp_path)  # download fails: report still made
    assert path == report_path(tmp_path, NOW)
    assert path.name == f"{NOW - timedelta(hours=3):%Y-%m-%d}.md"
    snap = snapshot_path(tmp_path, "1d", f"{LAST:%Y-%m-%d}")
    assert snap.exists()
    first = path.read_text(encoding="utf-8")
    assert daily_job(clock, FailingClient(), root=tmp_path, download=False) == path
    assert path.read_text(encoding="utf-8") == first  # same data, same report
    snap.write_bytes(b"{}\n")  # a different snapshot already saved: warn, still report
    assert daily_job(clock, FailingClient(), root=tmp_path, download=False).exists()
    assert snap.read_bytes() == b"{}\n"


def test_schedule_is_08h_sao_paulo() -> None:
    before = datetime(2026, 12, 9, 3, 0, tzinfo=UTC)  # 00:00 in São Paulo
    after = datetime(2026, 12, 9, 12, 0, tzinfo=UTC)  # 09:00 in São Paulo
    assert next_report_time(before).astimezone(UTC) == datetime(2026, 12, 9, 11, 0, tzinfo=UTC)
    assert next_report_time(after).astimezone(UTC) == datetime(2026, 12, 10, 11, 0, tzinfo=UTC)
    job: Any = build_scheduler(SimulatedClock(before)).get_job("daily_report")  # pyright: ignore[reportUnknownMemberType]
    assert job is not None and job.max_instances == 1
    assert sched_job(before) is None  # before 08:00: no catch-up


def sched_job(now: datetime, root: Path | None = None) -> Any:
    return build_scheduler(SimulatedClock(now), root).get_job("daily_report_catch_up")  # pyright: ignore[reportUnknownMemberType]


def test_catch_up_after_missed_08h(tmp_path: Path) -> None:
    late = datetime(2026, 12, 9, 13, 0, tzinfo=UTC)  # 10:00 in São Paulo, no report yet
    early = datetime(2026, 12, 9, 10, 0, tzinfo=UTC)  # 07:00 in São Paulo
    assert missed_today(late, tmp_path)
    assert not missed_today(early, tmp_path)
    assert sched_job(late, tmp_path) is not None
    path = report_path(tmp_path, late)
    path.parent.mkdir(parents=True)
    path.write_text("ok", encoding="utf-8")
    assert not missed_today(late, tmp_path)
    assert sched_job(late, tmp_path) is None


def test_months_to_fetch() -> None:
    assert _months_to_fetch(date(2026, 1, 15)) == (date(2025, 12, 1), date(2026, 1, 1))
    assert _months_to_fetch(date(2026, 12, 9)) == (date(2026, 11, 1), date(2026, 12, 1))


def test_cli(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from typer.testing import CliRunner  # noqa: PLC0415

    from crypto_intel.interfaces import cli, scheduler  # noqa: PLC0415

    from .test_m1 import ROOT  # noqa: PLC0415

    monkeypatch.setenv("CI_DATA_DIR", str(tmp_path))
    monkeypatch.chdir(ROOT)
    for key, value in (("USER", "ci"), ("DB", "ci"), ("PORT", "1")):  # never the real database
        monkeypatch.setenv(f"POSTGRES_{key}", value)
    run = CliRunner()
    first = run.invoke(cli.app, ["report", "daily", "--sem-baixar"])
    assert first.exit_code == 1  # no data
    assert "banco desligado" in first.output and "até ele voltar" not in first.output
    setup_data(tmp_path)
    out = run.invoke(cli.app, ["report", "daily", "--sem-baixar"])
    assert out.exit_code == 0, out.output
    assert "# Relatório diário" in out.output and "Relatório salvo em" in out.output

    class FakeScheduler:
        def start(self) -> None:
            raise KeyboardInterrupt

    def fake_build(clock: object, store: object = None) -> FakeScheduler:
        assert store is not None  # kept: the database may come back while it runs
        return FakeScheduler()

    monkeypatch.setattr(scheduler, "build_scheduler", fake_build)
    sched = run.invoke(cli.app, ["scheduler"])
    assert sched.exit_code == 0, sched.output
    assert "Próximo relatório" in sched.output and "(Brasília)" in sched.output
    assert "Agendador parado." in sched.output
    assert "até ele voltar" in sched.output
    monkeypatch.delenv("POSTGRES_USER")
    monkeypatch.chdir(tmp_path)  # no .env here
    assert "banco não configurado" in run.invoke(cli.app, ["scheduler"]).output
    jobs = run.invoke(cli.app, ["jobs"])
    assert jobs.exit_code == 1 and "Copie .env.example para .env" in jobs.output


def test_daily_job_refreshes_outside_price_data_first(tmp_path: Path) -> None:
    setup_data(tmp_path)
    calls: list[Path] = []

    def refresh(clock: object, root: Path) -> list[str]:
        calls.append(root)
        return []

    clock = SimulatedClock(NOW)
    assert daily_job(clock, FailingClient(), root=tmp_path, refresh=refresh).exists()
    assert calls == [tmp_path]
    daily_job(clock, FailingClient(), root=tmp_path, download=False, refresh=refresh)
    assert calls == [tmp_path]  # no download, no refresh


def test_a_failing_source_does_not_stop_the_others() -> None:
    done: list[str] = []

    def boom() -> object:
        raise RuntimeError("network down")

    steps = (("a", lambda: done.append("a")), ("b", boom), ("c", lambda: done.append("c")))
    assert run_steps(steps) == ["b"]
    assert done == ["a", "c"]


def test_scheduler_daily_job_refreshes_outside_price_data(tmp_path: Path) -> None:
    sched = build_scheduler(SimulatedClock(NOW), tmp_path)
    job = sched.get_job("daily_report")
    assert job is not None and job.kwargs["refresh"] is refresh_external
