"""Data from outside the price (F5.02a): attached point-in-time to the feature rows, scored
as new dimensions and shown in the daily report."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path

import polars as pl
import pytest

from crypto_intel.backtest.factor_data import exchange_netflow
from crypto_intel.data.ingest.sentiment import fear_greed_path
from crypto_intel.data.normalize.onchain import ONCHAIN_SCHEMA
from crypto_intel.data.normalize.sentiment import FEAR_GREED_SCHEMA
from crypto_intel.features.engine import FeatureRow
from crypto_intel.intelligence.narrative import lower_name
from crypto_intel.reporting.daily import build_daily_report
from crypto_intel.reporting.external_features import attach_external
from crypto_intel.reporting.market_state import load_market

from .test_m1 import DAYS, INSTS, START, setup_data

NOW = START + timedelta(days=DAYS, hours=11)


def write_fear_greed(root: Path, n: int = DAYS) -> None:
    days = [START + timedelta(days=i) for i in range(n)]
    path = fear_greed_path(root)
    path.parent.mkdir(parents=True, exist_ok=True)
    pl.DataFrame(
        {
            "event_time": days,
            "available_time": [d + timedelta(days=1) for d in days],  # known at day's end
            "ingest_time": [START] * n,
            "value": [(i * 37) % 100 for i in range(n)],
            "classification": ["Neutral"] * n,
        },
        schema=FEAR_GREED_SCHEMA,
    ).write_parquet(path)


def row(inst: str, day: int) -> FeatureRow:
    t = START + timedelta(days=day)
    return FeatureRow(inst, t, t + timedelta(days=1), {"ret_1d": 0.01})


def test_values_are_attached_as_of_the_close(tmp_path: Path) -> None:
    write_fear_greed(tmp_path)
    rows = [row(INSTS[0], 10), row(INSTS[1], 10), row(INSTS[0], 11)]
    out = attach_external(rows, tmp_path)
    assert [r.instrument for r in out] == [r.instrument for r in rows]
    assert out[0].values["ret_1d"] == 0.01  # the price features are kept
    # day 10 closes when day 10's index is published: that value counts, never day 11's
    assert out[0].values["fear_greed"] == (10 * 37) % 100
    assert out[1].values["fear_greed"] == out[0].values["fear_greed"]  # the whole market
    assert out[2].values["fear_greed"] == (11 * 37) % 100
    assert out[0].values["mvrv"] is None  # no on-chain data downloaded
    assert out[0].values["stablecoins_30d"] is None


def test_new_dimensions_in_scores_and_daily_report(tmp_path: Path) -> None:
    setup_data(tmp_path)
    write_fear_greed(tmp_path)
    data = load_market(INSTS, root=tmp_path)
    last = data.scores[-1]
    sentiment = last.dimensions["sentiment"]
    assert sentiment is not None and -100 <= sentiment.score <= 100
    assert last.dimensions["valuation"] is None and last.dimensions["liquidity"] is None
    md = build_daily_report(data, INSTS, NOW, tmp_path).markdown
    assert "## Dados de fora do preço" in md
    assert "| Ativo | Humor (+ = ganância) | Stablecoins" in md
    btc = next(x for x in md.splitlines() if x.startswith("| BTCUSDT | ") and "n/d" in x)
    assert btc.count("n/d") == 3  # only the mood exists in this test
    assert "Coin Metrics Community Data (licença CC BY-NC 4.0" in md
    assert "valem para o mercado todo" in md and "abril de 2027" in md
    last_fg = START + timedelta(days=DAYS - 1)
    assert f"- Medo e Ganância (Alternative.me): último dia medido {last_fg:%d/%m/%Y}, em dia" in md
    assert "- Blockchain do BTC (Coin Metrics): não baixado (as notas dele ficam n/d)" in md
    assert "**Atenção:** dados atrasados" not in md
    last_bar = START + timedelta(days=DAYS - 1)
    assert f"- BTCUSDT: última vela {last_bar:%d/%m/%Y}, em dia" in md
    assert f"conhecido no fechamento de {last_bar:%d/%m/%Y}; um dado medido" in md
    late = build_daily_report(data, INSTS, NOW + timedelta(days=3), tmp_path).markdown
    assert "Medo e Ganância (Alternative.me): último dia medido" in late
    assert "atrasado: as notas dele ficam n/d" in late


def onchain(days: int, inflow: float, outflow: float) -> pl.DataFrame:
    t0 = datetime(2024, 1, 1, tzinfo=UTC)
    rows: list[dict[str, object]] = []
    for i in range(days):
        e = t0 + timedelta(days=i)
        for metric, value in (("FlowInExNtv", inflow), ("FlowOutExNtv", outflow)):
            rows.append(
                {"asset": "btc", "metric": metric, "event_time": e,
                 "available_time": e + timedelta(days=1, hours=i % 3), "ingest_time": t0,
                 "value": value, "status": "ok"}
            )  # fmt: skip
        rows.append(
            {"asset": "btc", "metric": "SplyCur", "event_time": e,
             "available_time": e + timedelta(days=1), "ingest_time": t0,
             "value": 1000.0, "status": "ok"}
        )  # fmt: skip
    return pl.DataFrame(rows, schema=ONCHAIN_SCHEMA)


def test_exchange_netflow_needs_30_full_days() -> None:
    pts = exchange_netflow(onchain(35, inflow=12.0, outflow=10.0))
    assert len(pts) == 6  # days 29..34
    assert pts[0].value == pytest.approx(30 * 2.0 / 1000)
    assert pts[0].event == datetime(2024, 1, 30, tzinfo=UTC)
    # available only when the latest of its 30 days was published
    assert pts[0].available == max(
        datetime(2024, 1, 1, tzinfo=UTC) + timedelta(days=i + 1, hours=i % 3) for i in range(30)
    )
    df = onchain(50, 12.0, 10.0).filter(
        ~((pl.col("metric") == "FlowOutExNtv") & (pl.col("event_time").dt.day() == 15))
    )
    assert exchange_netflow(df)[0].event == datetime(2024, 2, 14, tzinfo=UTC)  # hole skipped


def test_acronyms_stay_upper_case() -> None:
    assert lower_name("MVRV") == "MVRV"
    assert lower_name("Humor do mercado") == "humor do mercado"
