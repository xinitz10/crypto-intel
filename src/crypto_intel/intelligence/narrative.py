"""Explanatory text in Portuguese (F3.05), built from templates, no LLM.

Input is the snapshot payload (``MarketStateSnapshot.payload``), so the text is a pure
function of the stored snapshot: same snapshot, same words. Every sentence comes
from a fixed template filled with the snapshot's numbers; nothing is invented.
"""

from __future__ import annotations

import math
from typing import Any

REGIME_TEXT: dict[str, str] = {
    "bull_calm": "alta calma",
    "bull_volatile": "alta agitada",
    "range": "lateral",
    "bear": "baixa",
    "capitulation": "capitulação",
    "euphoria": "euforia",
}

REGIME_PHRASE: dict[str, str] = {  # "regime ..." / "o dia parece ..."
    "bull_calm": "de alta calma",
    "bull_volatile": "de alta agitada",
    "range": "lateral",
    "bear": "de baixa",
    "capitulation": "de capitulação",
    "euphoria": "de euforia",
}

REGIME_MEANING: dict[str, str] = {
    "bull_calm": "preço subindo sem grandes sustos",
    "bull_volatile": "preço subindo, mas com oscilações fortes",
    "range": "sem direção clara",
    "bear": "preço em queda",
    "capitulation": "queda violenta e rápida, com muita agitação",
    "euphoria": "alta esticada e rápida, bem acima do normal",
}

DIMENSION_NAME = {
    "trend": "Tendência",
    "volatility": "Volatilidade",
    "buy_pressure": "Pressão compradora",
    "sentiment": "Humor do mercado",
    "liquidity": "Dinheiro em stablecoins",
    "valuation": "MVRV",
    "exchange_flows": "Fluxo às corretoras",
}


def lower_name(label: str) -> str:
    """Lower-case a dimension name inside a sentence, keeping acronyms such as MVRV."""
    return label if label.isupper() else label.lower()


# what "+" and "-" mean for each dimension, in words
SIDES: dict[str, tuple[str, str]] = {
    "trend": ("de alta", "de baixa"),
    "volatility": ("acima do normal", "abaixo do normal"),
    "buy_pressure": ("mais compras a mercado que o normal", "mais vendas que o normal"),
    "sentiment": ("mais ganância que o normal", "mais medo que o normal"),
    "liquidity": ("mais dinheiro entrando que o normal", "menos dinheiro entrando que o normal"),
    "valuation": ("preço caro em relação ao normal", "preço barato em relação ao normal"),
    "exchange_flows": (
        "mais moedas indo para as corretoras que o normal",
        "mais moedas saindo das corretoras que o normal",
    ),
}

VOL_NAME = {
    "vol_cc30": "pelos fechamentos",
    "vol_park30": "pela máxima e mínima do dia",
    "vol_gk30": "pelas oscilações dentro do dia",
}


DISCLAIMER = "Isto descreve o momento com base no passado; não é recomendação de compra ou venda."


def _pt(x: float, decimals: int = 1) -> str:
    return f"{x:,.{decimals}f}".replace(",", "_").replace(".", ",").replace("_", ".")


def _pct(x: float) -> str:
    return _pt(abs(x) * 100) + "%"


def _strength(score: float) -> str:
    a = abs(score)
    if a >= 75:
        return "muito forte"
    if a >= 40:
        return "forte"
    if a >= 15:
        return "leve"
    return ""


def describe_dimension(name: str, score: float) -> str:
    """'+63' -> 'acima do normal, forte': what the score means in words."""
    s = _strength(score)
    if not s:
        return "dentro do normal"
    up, down = SIDES.get(name, SIDES["buy_pressure"])
    return f"{up if score > 0 else down}, {s}"


def _buy_clause(value: float) -> str:
    return f"{_pct(value)} do volume dos últimos 7 dias foi compra a mercado"


BALANCE_NOTE = (
    " (na prática, quase metade compras e metade vendas; a nota compara com o normal deste ativo)"
)


def describe_feature(feature: str, value: float | None) -> str | None:  # noqa: PLR0911
    """One factual clause per indicator, from its stored value."""
    if value is None or not math.isfinite(value):
        return None
    if feature.startswith("ret_"):
        days = feature[4:-1]
        change = math.exp(value) - 1  # stored as log return
        verb = "subiu" if change >= 0 else "caiu"
        return f"o preço {verb} {_pct(change)} em {days} dias"
    if feature in ("sma50_gap", "sma200_gap"):
        n = feature[3:-4]
        side = "acima" if value >= 0 else "abaixo"
        return f"o preço está {_pct(value)} {side} da média de {n} dias"
    if feature == "sma50_slope":
        verb = "sobe" if value >= 0 else "cai"
        return f"a média de 50 dias {verb} {_pct(value)} em 5 dias"
    if feature == "donchian20":
        if value >= 0.8:
            where = "perto da máxima"
        elif value <= 0.2:
            where = "perto da mínima"
        else:
            where = "no meio da faixa"
        return f"o preço está {where} dos últimos 20 dias"
    if feature in VOL_NAME:
        return f"a volatilidade de 30 dias ({VOL_NAME[feature]}), anualizada, está em {_pct(value)}"
    if feature == "atr14_pct":
        return f"a oscilação média diária é de {_pct(value)}"
    if feature == "bb_width20":
        return f"a faixa das bandas de Bollinger mede {_pct(value)} do preço"
    if feature == "taker_buy7":
        return _buy_clause(value)
    return _external_clause(feature, value)


def _external_clause(feature: str, value: float) -> str | None:
    """Clauses for the data from outside the price (F5.02)."""
    if feature == "fear_greed":
        return f"o índice de Medo e Ganância está em {value:.0f} (0 = medo extremo, 100 = ganância)"
    if feature == "stablecoins_30d":
        verb = "cresceu" if value >= 0 else "encolheu"
        return f"o dinheiro em stablecoins {verb} {_pct(value)} em 30 dias"
    if feature == "mvrv":
        return f"o MVRV está em {_pt(value, 2)} (1 = preço igual ao que os donos pagaram)"
    if feature == "exchange_netflow_30d":
        side = "entraram nas" if value >= 0 else "saíram das"
        return f"em 30 dias, {_pct(value)} das moedas {side} corretoras (em termos líquidos)"
    return None


def _factors(dim: dict[str, Any], limit: int = 2) -> list[str]:
    out: list[str] = []
    seen_vol = False
    for c in dim["contributors"]:
        if c["feature"].startswith("vol_"):  # one volatility clause is enough
            if seen_vol:
                continue
            seen_vol = True
        text = describe_feature(c["feature"], c["value"])
        near_balance = abs(c["value"] - 0.5) < 0.03
        if text and c["feature"] == "taker_buy7" and abs(c["score"]) >= 50 and near_balance:
            text += BALANCE_NOTE
        if text:
            out.append(text)
        if len(out) == limit:
            break
    return _merge_price_moves(out)


def _merge_price_moves(parts: list[str]) -> list[str]:
    """'o preço subiu 5% em 7 dias' + 'o preço subiu 9% em 30 dias' -> one clause."""
    if len(parts) == 2:
        a, b = parts
        for verb in ("subiu", "caiu", "está"):
            head = f"o preço {verb} "
            if a.startswith(head) and b.startswith(head):
                return [a + " e " + b[len(head) :]]
    return parts


def _low_reasons(dims: dict[str, Any]) -> list[str]:
    """Specific reasons, from the stored confidence parts, for dimensions below 'alta'."""
    out: list[str] = []
    short = [d for d in dims.values() if d is not None and d["confidence_label"] != "alta"]
    if not short:
        return out
    parts = [d["confidence_parts"] for d in short if "confidence_parts" in d]
    hist = [p for p in parts if p["history"] < 0.75 * p["window"]]
    if hist:
        p = min(hist, key=lambda x: x["history"])
        out.append(
            f"só {_pt(p['history'], 0)} dias anteriores para comparar (o ideal são"
            f" {_pt(p['window'], 0)},"
            " cerca de 4 anos)"
        )
    if any(p["features"] == 1 for p in parts):
        out.append("a pressão compradora usa um indicador só")
    if any(p["features"] > 1 and p["agreement"] < 0.7 for p in parts):
        out.append("indicadores da mesma dimensão apontam para lados diferentes")
    if any(p["coverage"] < 1 for p in parts):
        out.append("faltam alguns indicadores")
    return out


def _join(parts: list[str]) -> str:
    if len(parts) <= 1:
        return "".join(parts)
    return ", ".join(parts[:-1]) + " e " + parts[-1]


def _date(iso: str) -> str:
    y, m, d = iso[:10].split("-")
    return f"{d}/{m}/{y}"


def explain_asset(asset: dict[str, Any]) -> str:
    pair = asset["instrument"].split(":")[-1]
    day = _date(asset["bar_open_time"])
    if asset.get("stale"):
        return f"{pair}: sem vela diária em {day}; o retrato usa o último dado disponível."
    lines: list[str] = []
    reg: dict[str, Any] = asset.get("regime") or {}
    code: str | None = reg.get("regime")
    if code:
        days: int = reg["days"]
        since = "confirmado hoje" if days == 1 else f"há {days} dias desde a confirmação"
        lines.append(
            f"{pair} em {day}: regime **{REGIME_PHRASE[code]}** ({since}),"
            f" ou seja, {REGIME_MEANING[code]}."
        )
        raw: str | None = reg.get("raw")
        if raw and raw != code:
            lines.append(
                f"Olhando só este dia, ele já parece {REGIME_PHRASE[raw]}; o regime só muda"
                " se isso se repetir por 3 dias."
            )
    else:
        lines.append(f"{pair} em {day}: ainda sem regime (falta histórico).")
    confs: dict[str, list[str]] = {}
    for name, label in DIMENSION_NAME.items():
        dim = asset["dimensions"].get(name)
        if dim is None:
            continue
        score = dim["score"]
        factors = _factors(dim)
        why = f": {_join(factors)}" if factors else ""
        lines.append(f"{label} {score:+.0f} ({describe_dimension(name, score)}){why}.")
        confs.setdefault(dim["confidence_label"], []).append(lower_name(label))
    if confs:
        lines.append(
            "Confiança: "
            + "; ".join(f"{lvl} para {_join(names)}" for lvl, names in confs.items())
            + "."
        )
        reasons = _low_reasons(asset["dimensions"])
        if reasons:
            lines.append(f"Por que a confiança não é alta: {_join(reasons)}.")
    return " ".join(lines)


def explain_market(payload: dict[str, Any]) -> str:
    market = payload["market"]
    live = [a for a in payload["assets"] if not a["stale"]]
    names = _join([a["instrument"].split(":")[-1] for a in live])
    t, v = market.get("trend"), market.get("volatility")
    if t is None or v is None:
        return "Mercado: ainda sem notas suficientes para um resumo."
    regimes = [
        REGIME_TEXT[a["regime"]["regime"]]
        for a in live
        if a.get("regime") and a["regime"].get("regime")
    ]
    same = len(set(regimes)) == 1 and len(regimes) == len(live) and regimes
    everyone = "os dois" if len(live) == 2 else "todos"
    reg = (
        f"{everyone} em {regimes[0]}"
        if same
        else ("regimes diferentes: " + _join(regimes) if regimes else "sem regime")
    )
    return (
        f"Mercado ({names}, média simples): tendência {describe_dimension('trend', t['score'])}"
        f" ({t['score']:+.0f}) e volatilidade {describe_dimension('volatility', v['score'])}"
        f" ({v['score']:+.0f}); {reg}. {DISCLAIMER}"
    )
