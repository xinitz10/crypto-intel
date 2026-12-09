"""Explanatory text (F3.05): fixed templates filled only with snapshot numbers."""

import math
from typing import Any

import pytest

from crypto_intel.intelligence.narrative import (
    DISCLAIMER,
    describe_dimension,
    describe_feature,
    explain_asset,
    explain_market,
)


def dim(score: float, contributors: list[tuple[str, float, float]], conf: str = "alta") -> Any:
    return {
        "score": score,
        "confidence": 0.8,
        "confidence_label": conf,
        "contributors": [{"feature": f, "score": s, "value": v} for f, s, v in contributors],
    }


def asset(regime: str | None = "bear", raw: str | None = "bear", days: int = 31) -> Any:
    return {
        "instrument": "BINANCE:BTCUSDT",
        "bar_open_time": "2026-11-30T00:00:00+00:00",
        "stale": False,
        "regime": {"regime": regime, "raw": raw, "days": days},
        "dimensions": {
            "trend": dim(
                -81.0,
                [("sma50_slope", -97.0, -0.031), ("ret_30d", -95.0, math.log(1 - 0.232))],
            ),
            "volatility": dim(
                63.0,
                [("vol_park30", 70.0, 0.57), ("vol_gk30", 66.0, 0.6), ("atr14_pct", 60.0, 0.052)],
            ),
            "buy_pressure": dim(79.0, [("taker_buy7", 79.0, 0.507)], "média"),
        },
    }


def test_asset_text_uses_only_snapshot_numbers() -> None:
    text = explain_asset(asset())
    assert text.startswith("BTCUSDT em 30/11/2026: regime **de baixa** (há 31 dias)")
    assert "Tendência -81 (de baixa, muito forte)" in text
    assert "a média de 50 dias cai 3,1% em 5 dias" in text
    assert "o preço caiu 23,2% em 30 dias" in text  # log return shown as plain change
    assert "Volatilidade +63 (acima do normal, forte)" in text
    assert text.count("volatilidade anualizada") == 1  # one volatility clause only
    assert "a oscilação média diária é de 5,2%" in text
    assert "50,7% do volume dos últimos 7 dias foi compra a mercado" in text
    assert "Confiança: alta para tendência e volatilidade; média para pressão compradora." in text
    assert explain_asset(asset()) == text  # deterministic


def test_pending_change_confirmed_today_and_no_regime() -> None:
    assert "já parece de alta calma" in explain_asset(asset(raw="bull_calm"))
    assert "(confirmado hoje)" in explain_asset(asset(days=1))
    assert "ainda sem regime" in explain_asset(asset(regime=None, raw=None, days=0))
    stale = {**asset(), "stale": True}
    assert "sem vela diária em 30/11/2026" in explain_asset(stale)


@pytest.mark.parametrize(
    ("name", "score", "want"),
    [
        ("trend", 10.0, "dentro do normal"),
        ("trend", 20.0, "de alta, leve"),
        ("trend", -50.0, "de baixa, forte"),
        ("volatility", -80.0, "abaixo do normal, muito forte"),
        ("buy_pressure", -30.0, "mais vendas que o normal, leve"),
    ],
)
def test_dimension_words(name: str, score: float, want: str) -> None:
    assert describe_dimension(name, score) == want


def test_feature_clauses() -> None:
    assert describe_feature("sma200_gap", 0.42) == "está 42,0% acima da média de 200 dias"
    assert describe_feature("donchian20", 0.05) == "está perto da mínima dos últimos 20 dias"
    assert describe_feature("donchian20", 0.5) == "está no meio da faixa dos últimos 20 dias"
    assert describe_feature("ret_7d", math.log(1.05)) == "o preço subiu 5,0% em 7 dias"
    assert describe_feature("ret_7d", None) is None
    assert describe_feature("adx14", 30.0) is None


def test_market_text() -> None:
    a, b = asset(), {**asset(regime="range"), "instrument": "BINANCE:ETHUSDT"}
    payload = {
        "assets": [a, b],
        "market": {"trend": {"score": -77.0}, "volatility": {"score": 56.0}},
    }
    text = explain_market(payload)
    assert text.startswith("Mercado (BTCUSDT e ETHUSDT, média simples): tendência de baixa")
    assert "regimes diferentes: baixa e lateral" in text
    assert text.endswith(DISCLAIMER)
    b["regime"] = {"regime": "bear", "raw": "bear", "days": 2}
    assert "todos em baixa" in explain_market(payload)
    assert "sem notas" in explain_market({"assets": [], "market": {"trend": None}})
