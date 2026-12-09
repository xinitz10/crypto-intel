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


def dim(
    score: float,
    contributors: list[tuple[str, float, float]],
    conf: str = "alta",
    history: int = 1460,
    agreement: float = 0.9,
) -> Any:
    return {
        "score": score,
        "confidence": 0.8,
        "confidence_label": conf,
        "confidence_parts": {
            "history": history,
            "window": 1460,
            "coverage": 1.0,
            "agreement": agreement,
            "features": len(contributors),
        },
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
    assert text.startswith(
        "BTCUSDT em 30/11/2026: regime **de baixa** (há 31 dias desde a confirmação)"
    )
    assert "Tendência -81 (de baixa, muito forte)" in text
    assert "a média de 50 dias cai 3,1% em 5 dias" in text
    assert "o preço caiu 23,2% em 30 dias" in text  # log return shown as plain change
    assert "Volatilidade +63 (acima do normal, forte)" in text
    assert text.count("volatilidade de 30 dias") == 1  # one volatility clause only
    assert "(pela máxima e mínima do dia), anualizada, está em 57,0%" in text
    assert "quase metade compras e metade vendas" in text  # strong score, value near 50%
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
    assert describe_feature("sma200_gap", 0.42) == "o preço está 42,0% acima da média de 200 dias"
    assert (
        describe_feature("donchian20", 0.05) == "o preço está perto da mínima dos últimos 20 dias"
    )
    assert (
        describe_feature("donchian20", 0.5) == "o preço está no meio da faixa dos últimos 20 dias"
    )
    assert (
        describe_feature("taker_buy7", 0.6)
        == "60,0% do volume dos últimos 7 dias foi compra a mercado"
    )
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
    assert "os dois em baixa" in explain_market(payload)
    assert "sem notas" in explain_market({"assets": [], "market": {"trend": None}})


def test_price_moves_are_merged_and_low_confidence_explained() -> None:
    a = asset()
    a["dimensions"]["trend"] = dim(
        97.0,
        [("ret_30d", 98.0, math.log(2.189)), ("ret_90d", 97.0, math.log(3.594))],
        "baixa",
        history=650,
    )
    text = explain_asset(a)
    assert "o preço subiu 118,9% em 30 dias e 259,4% em 90 dias" in text
    assert "só 650 dias anteriores para comparar (o ideal são 1.460" in text
    assert "um indicador só" in text  # buy pressure is "média" with one feature
    assert "dias anteriores para comparar" not in explain_asset(asset())
    # buy pressure has one feature: its fixed 0.5 agreement is not "disagreement"
    single = asset()
    single["dimensions"]["buy_pressure"] = dim(
        79.0, [("taker_buy7", 79.0, 0.507)], "média", agreement=0.5
    )
    assert "lados diferentes" not in explain_asset(single)
    a["dimensions"]["trend"] = dim(
        10.0, [("ret_7d", 60.0, 0.01), ("ret_30d", -40.0, -0.02)], "média", agreement=0.3
    )
    assert "apontam para lados diferentes" in explain_asset(a)


def test_price_position_clauses_share_the_subject() -> None:
    a = asset()
    a["dimensions"]["trend"] = dim(
        -70.0, [("donchian20", -97.0, 0.05), ("sma50_gap", -81.0, -0.169)]
    )
    text = explain_asset(a)
    assert (
        "o preço está perto da mínima dos últimos 20 dias e 16,9% abaixo da média de 50 dias"
        in text
    )
    weak = asset()
    weak["dimensions"]["buy_pressure"] = dim(-6.0, [("taker_buy7", -6.0, 0.497)], "média")
    assert "metade compras" not in explain_asset(weak)
