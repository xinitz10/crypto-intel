"""``ci fiscal``: personal sales, monthly total, alerts and the training sales."""

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import pytest
from typer.testing import CliRunner

from crypto_intel.interfaces import cli, fiscal_cli, telegram
from tests.integration.test_m1 import ROOT


@pytest.fixture
def run(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> CliRunner:
    monkeypatch.chdir(ROOT)
    monkeypatch.setenv("CI_DATA_DIR", str(tmp_path))
    return CliRunner()


def test_personal_and_monthly_total(run: CliRunner, monkeypatch: pytest.MonkeyPatch) -> None:
    ok = run.invoke(cli.app, ["fiscal", "pessoal", "--mes", "2026-12", "--valor", "26.000,50"])
    assert ok.exit_code == 0 and "R$ 26.000,50" in ok.output
    bad = run.invoke(cli.app, ["fiscal", "pessoal", "--mes", "12-2026", "--valor", "1"])
    assert bad.exit_code == 1 and "mês inválido" in bad.output
    sent: list[str] = []
    monkeypatch.setattr(telegram, "send_alert", sent.append)
    out = run.invoke(cli.app, ["fiscal", "vendas", "--mes", "2026-12", "--avisar"])
    assert out.exit_code == 0, out.output
    assert "Vendas de 2026-12: R$ 26.000,50 de R$ 35.000,00 (74,3%)" in out.output
    assert "conta R$ 0,00" in out.output and len(sent) == 1 and "70%" in sent[0]
    again = run.invoke(cli.app, ["fiscal", "vendas", "--mes", "2026-12", "--avisar"])
    assert again.exit_code == 0 and len(sent) == 1  # no repeated alert


def test_training_sales_are_shown_but_not_counted(
    run: CliRunner, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    t = datetime(2026, 12, 15, 12, 0, tzinfo=UTC)
    sale = fiscal_cli.RobotSale(t + timedelta(minutes=5), Decimal("100"))
    rates: dict[datetime, Decimal] = {t: Decimal("5.40")}

    def fake_sales(_root: Path) -> list[fiscal_cli.RobotSale]:
        return [sale]

    def fake_rates(*_a: object, **_k: object) -> dict[datetime, Decimal]:
        return rates

    monkeypatch.setattr(fiscal_cli, "paper_sales", fake_sales)
    monkeypatch.setattr(fiscal_cli, "usdt_brl_rates", fake_rates)
    out = run.invoke(cli.app, ["fiscal", "vendas", "--mes", "2026-12", "--treino"])
    assert out.exit_code == 0, out.output
    assert "NÃO conta para o imposto): 1 vendas, R$ 540,00" in out.output
    assert "Vendas de 2026-12: R$ 0,00" in out.output
    rates.clear()
    none = run.invoke(cli.app, ["fiscal", "vendas", "--mes", "2026-12", "--treino"])
    assert "não deu para converter" in none.output
    assert tmp_path.is_dir()


def test_paper_sales_and_stored_rates(tmp_path: Path) -> None:
    from tests.integration.test_paper import write_hourly  # noqa: PLC0415

    assert fiscal_cli.paper_sales(tmp_path) == []
    assert fiscal_cli.usdt_brl_rates(tmp_path, None, datetime(2024, 1, 1, tzinfo=UTC)) == {}  # type: ignore[arg-type]
    write_hourly(tmp_path, "USDTBRL", 5.0, 5)
    rates = fiscal_cli.usdt_brl_rates(tmp_path, None, datetime(2024, 1, 1, tzinfo=UTC))  # type: ignore[arg-type]
    assert len(rates) == 5 and all(v > 0 for v in rates.values())
