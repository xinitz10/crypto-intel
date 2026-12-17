"""Dashboard v1 (F3.06). Start it with ``uv run ci ui`` (binds to 127.0.0.1 only).

Read-only: it shows stored data and what the engines compute from it. It cannot
send orders, change settings or touch the exchange.
"""

from __future__ import annotations

import os
from datetime import UTC, datetime, timedelta
from typing import Any

import altair as alt
import polars as pl
import streamlit as st

from crypto_intel.core.clock import SystemClock
from crypto_intel.data.sources import MissingDataError
from crypto_intel.intelligence.narrative import REGIME_TEXT
from crypto_intel.interfaces.dashboard_data import (
    PASSWORD_ENV,
    MarketData,
    days_available,
    freshness,
    history_frame,
    load_market,
    m1_changes,
    password_ok,
    regime_spans,
    snapshot_for,
)

EXCHANGE = "BINANCE"
SYMBOLS = ("BTCUSDT", "ETHUSDT")
DIMENSIONS = {
    "trend": "Tendência",
    "volatility": "Volatilidade",
    "buy_pressure": "Pressão compradora",
    "sentiment": "Humor (Medo e Ganância)",
    "liquidity": "Dinheiro em stablecoins",
    "valuation": "MVRV",
    "exchange_flows": "Fluxo às corretoras",
}
# Fixed colour per regime (validated for colour-blind separation); names on hover + legend.
DATE_AXIS = alt.Axis(format="%m/%Y", labelAngle=0)
PT_NUMBER = "replace(datum.label, /,/g, '.')"  # 1,000 -> 1.000 (pt-BR thousands)
REGIME_COLORS = {
    "alta calma": "#008a17",
    "alta agitada": "#00b894",
    "lateral": "#f2a600",
    "baixa": "#ec4647",
    "capitulação": "#6a4ce2",
    "euforia": "#f47230",
}


def _gate() -> bool:
    expected = os.environ.get(PASSWORD_ENV)
    if not expected:
        st.error(
            f"Painel bloqueado: defina a senha na variável {PASSWORD_ENV} antes de abrir"
            " (veja o guia). Sem senha configurada, ninguém entra."
        )
        return False
    if st.session_state.get("auth_ok"):
        return True
    typed = st.text_input("Senha do painel", type="password")
    if typed:
        if password_ok(typed, expected):
            st.session_state["auth_ok"] = True
            st.rerun()
        st.error("Senha incorreta.")
    return False


@st.cache_data(show_spinner="Calculando indicadores, notas e regimes…")
def _load(instruments: tuple[str, ...]) -> MarketData:
    return load_market(list(instruments))


def _state_section(data: MarketData, day: str) -> None:
    snap = snapshot_for(data, day)
    payload: dict[str, Any] = snap.payload
    st.subheader(f"Estado do mercado em {day}")
    cols = st.columns(len(payload["assets"]) + 1)
    for col, asset in zip(cols, payload["assets"], strict=False):
        with col:
            pair = asset["instrument"].split(":")[1]
            regime: dict[str, Any] = asset.get("regime") or {}
            reg: str | None = regime.get("regime")
            st.markdown(f"**{pair}**: {REGIME_TEXT[reg] if reg else 'sem regime'}")
            for code, label in DIMENSIONS.items():
                d = asset["dimensions"].get(code)
                st.metric(
                    label,
                    "n/d" if d is None else f"{d['score']:+.0f}",
                    None if d is None else f"confiança {d['confidence_label']}",
                    delta_color="off",
                    delta_arrow="off",
                )
    with cols[-1]:
        st.markdown("**Mercado** (média simples)")
        for code, label in DIMENSIONS.items():
            d = payload["market"].get(code)
            st.metric(label, "n/d" if d is None else f"{d['score']:+.0f}", delta_color="off")
    for asset in payload["assets"]:
        st.markdown(asset["text"])
    st.info(payload["text"])
    st.caption(
        f"Retrato v{payload['schema_version']} · SHA-256 {snap.sha256[:16]}… · idêntico ao"
        " gerado por `ci research snapshot`."
    )


def _window(df: pl.DataFrame, start: datetime, end: datetime) -> pl.DataFrame:
    return df.filter((pl.col("date") >= start) & (pl.col("date") <= end))


def _price_chart(
    data: MarketData, inst: str, start: datetime, end: datetime
) -> alt.LayerChart | alt.FacetChart:
    hist = _window(history_frame(data, inst), start, end)
    spans = (
        regime_spans(hist)
        .with_columns(regime=pl.col("regime").replace_strict(REGIME_TEXT, default=None))
        .drop_nulls("regime")
    )
    marks = _window(m1_changes(data, inst), start, end)
    color = alt.Color(
        "regime:N",
        title="Regime",
        scale=alt.Scale(domain=list(REGIME_COLORS), range=list(REGIME_COLORS.values())),
    )
    bands = (
        alt.Chart(spans)
        .mark_rect(opacity=0.35)
        .encode(
            x="start:T",
            x2="end:T",
            color=color,
            tooltip=[
                alt.Tooltip("regime:N", title="Regime"),
                alt.Tooltip("start:T", title="De"),
                alt.Tooltip("end:T", title="Até"),
            ],
        )
    )
    line = (
        alt.Chart(hist)
        .mark_line(color="#191919", strokeWidth=2)
        .encode(
            x=alt.X("date:T", title=None, axis=DATE_AXIS),
            y=alt.Y(
                "close:Q",
                title="Preço (USDT, escala log)",
                scale=alt.Scale(type="log", zero=False, nice=False),
                axis=alt.Axis(format=",.0f", labelExpr=PT_NUMBER),
            ),
            tooltip=[
                alt.Tooltip("date:T", title="Dia"),
                alt.Tooltip("close:Q", title="Fechamento", format=",.2f"),
            ],
        )
    )
    points = (
        alt.Chart(marks)
        .mark_point(size=60, filled=True, stroke="#ffffff", strokeWidth=1, opacity=0.9)
        .encode(
            x="date:T",
            y="close:Q",
            shape=alt.Shape(
                "kind:N",
                title="Sinal M1",
                scale=alt.Scale(
                    domain=["entrada", "saída"], range=["triangle-up", "triangle-down"]
                ),
            ),
            color=alt.value("#191919"),
            tooltip=[
                alt.Tooltip("date:T", title="Dia", format="%d/%m/%Y"),
                alt.Tooltip("kind:N", title="Sinal M1"),
            ],
        )
    )
    # no zoom on the mouse wheel: scrolling over the chart must scroll the page
    return alt.layer(bands, line, points).properties(height=360)


def _score_chart(data: MarketData, inst: str, start: datetime, end: datetime) -> alt.Chart:
    hist = (
        _window(history_frame(data, inst), start, end)
        .unpivot(index="date", on=["trend", "volatility"], variable_name="nota", value_name="valor")
        .with_columns(nota=pl.col("nota").replace_strict(DIMENSIONS))
    )
    return (
        alt.Chart(hist)
        .mark_line(strokeWidth=2)
        .encode(
            x=alt.X("date:T", title=None, axis=DATE_AXIS),
            y=alt.Y("valor:Q", title="Nota", scale=alt.Scale(domain=[-100, 100])),
            color=alt.Color("nota:N", title=None, scale=alt.Scale(range=["#257de0", "#f47230"])),
            tooltip=[
                alt.Tooltip("date:T", title="Dia"),
                "nota:N",
                alt.Tooltip("valor:Q", title="Nota", format="+.0f"),
            ],
        )
        .properties(height=180)
    )


def main() -> None:
    st.set_page_config(page_title="crypto-intel", layout="wide")
    st.title("crypto-intel: painel")
    st.caption(
        "Só leitura. Mostra dados guardados e o que o sistema calcula com eles; não envia ordens."
    )
    if not _gate():
        return
    insts = tuple(f"{EXCHANGE}:{s}" for s in SYMBOLS)
    try:
        data = _load(insts)
    except MissingDataError as exc:
        st.error(f"Faltam dados: {exc}. Baixe as velas diárias (veja o guia) e recarregue.")
        return
    days = days_available(data)
    with st.sidebar:
        day = st.selectbox("Dia do retrato", days[::-1], index=0)
        years = st.slider("Anos no gráfico", 1, 8, 3)
        if st.button("Recarregar dados"):
            st.cache_data.clear()
            st.rerun()
    _state_section(data, day)
    end = datetime.strptime(day, "%Y-%m-%d").replace(tzinfo=UTC)
    start = end - timedelta(days=365 * years)
    for inst in insts:
        st.subheader(inst.split(":")[1])
        st.altair_chart(_price_chart(data, inst, start, end), width="stretch")
        st.altair_chart(_score_chart(data, inst, start, end), width="stretch")
    st.caption(
        "Faixas coloridas = regime de cada dia (passe o mouse para ver o nome). Triângulos ="
        " mudanças da estratégia de pesquisa M1 (entrada/saída), marcadas no dia em que o"
        " sinal é conhecido; não são ordens."
    )
    st.subheader("Saúde dos dados")
    fresh = freshness(data, list(insts), SystemClock().now())
    st.dataframe(
        fresh.rename(
            {
                "ativo": "Ativo",
                "ultima_vela": "Última vela diária",
                "horas": "Horas desde que ficou disponível",
                "status": "Situação",
            }
        ),
        hide_index=True,
    )
    if (fresh["status"] != "em dia").any():
        days_seen = [d for d in fresh["ultima_vela"].to_list() if isinstance(d, str)]
        last = min(days_seen) if days_seen else "2022-05-01"
        now = SystemClock().now()
        cmds = "\n".join(
            f"uv run ci data download {sym} --interval 1d --start {last[:7]} --end {now:%Y-%m}"
            for sym in SYMBOLS
        )
        st.warning(
            "Há ativo com dados atrasados. Para atualizar, rode no terminal do Ubuntu e depois"
            " clique em Recarregar dados:"
        )
        st.code(cmds, language="bash")
    st.caption(
        "Isto descreve o mercado com base no passado; não é recomendação de compra ou venda."
    )


main()
