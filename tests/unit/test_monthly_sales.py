"""Monthly sales against the R$ 35 mil exemption: alerts only, once per threshold."""

from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path

import pytest

from crypto_intel.risk.monthly_sales import (
    MonthSales,
    RobotSale,
    SalesError,
    alert_text,
    brl,
    describe,
    load_personal,
    month_of,
    month_sales,
    new_alerts,
    robot_sales_brl,
    set_personal,
)

D = Decimal
CEILING = D(35000)
THRESHOLDS = (D("0.7"), D("0.9"))


def rate(_: datetime) -> Decimal:
    return D("5.50")


def test_month_follows_brasilia_calendar() -> None:
    # 01/01 01:00 UTC is still 31/12 in Brasília
    assert month_of(datetime(2027, 1, 1, 1, 0, tzinfo=UTC)) == "2026-12"
    assert month_of(datetime(2027, 1, 1, 4, 0, tzinfo=UTC)) == "2027-01"


def test_robot_sales_in_brl_only_for_the_month() -> None:
    sales = [
        RobotSale(datetime(2026, 12, 10, tzinfo=UTC), D("1000")),
        RobotSale(datetime(2026, 12, 20, tzinfo=UTC), D("200.50")),
        RobotSale(datetime(2026, 11, 20, tzinfo=UTC), D("9999")),
    ]
    assert robot_sales_brl(sales, "2026-12", rate) == D("6602.75")


def test_missing_rate_fails_closed(tmp_path: Path) -> None:
    sale = [RobotSale(datetime(2026, 12, 10, tzinfo=UTC), D(1))]
    with pytest.raises(SalesError, match="sem cotação"):
        robot_sales_brl(sale, "2026-12", lambda _: None)
    with pytest.raises(SalesError, match="nenhuma cotação"):
        month_sales(tmp_path, "2026-12", CEILING, sale, None)


def test_personal_sales_are_recorded_per_month(tmp_path: Path) -> None:
    set_personal(tmp_path, "2026-12", D("12000.555"))
    set_personal(tmp_path, "2026-11", D("100"))
    set_personal(tmp_path, "2026-12", D("15000"))  # replaces
    assert load_personal(tmp_path) == {"2026-11": D("100.00"), "2026-12": D("15000.00")}
    with pytest.raises(SalesError, match="mês inválido"):
        set_personal(tmp_path, "dez/2026", D(1))
    with pytest.raises(SalesError, match="negativo"):
        set_personal(tmp_path, "2026-12", D(-1))


def test_total_adds_robot_and_personal_and_alerts_once(tmp_path: Path) -> None:
    set_personal(tmp_path, "2026-12", D("20000"))
    robot = [RobotSale(datetime(2026, 12, 10, tzinfo=UTC), D("1000"))]  # R$ 5.500
    sales = month_sales(tmp_path, "2026-12", CEILING, robot, rate)
    assert sales.total_brl == D("25500.00") and sales.used > D("0.7")
    assert new_alerts(tmp_path, sales, THRESHOLDS) == [D("0.7")]
    assert new_alerts(tmp_path, sales, THRESHOLDS) == []  # a restart never repeats it
    set_personal(tmp_path, "2026-12", D("27000"))
    more = month_sales(tmp_path, "2026-12", CEILING, robot, rate)  # R$ 32.500 = 92,9%
    assert new_alerts(tmp_path, more, THRESHOLDS) == [D("0.9")]
    january = MonthSales("2027-01", D(0), D("30000"), CEILING)
    assert new_alerts(tmp_path, january, THRESHOLDS) == [D("0.7")]  # each month starts over


def test_both_thresholds_at_once_and_texts() -> None:
    sales = MonthSales("2026-12", D("1000"), D("33000"), CEILING)
    assert brl(D("34000")) == "R$ 34.000,00"
    assert describe(sales) == (
        "Vendas de 2026-12: R$ 34.000,00 de R$ 35.000,00 (97,1%);"
        " robô R$ 1.000,00, pessoais R$ 33.000,00"
    )
    text = alert_text(sales, D("0.9"))
    assert "90%" in text and "nada foi bloqueado" in text


def test_no_alert_below_70(tmp_path: Path) -> None:
    sales = MonthSales("2026-12", D(0), D("10000"), CEILING)
    assert new_alerts(tmp_path, sales, THRESHOLDS) == []
