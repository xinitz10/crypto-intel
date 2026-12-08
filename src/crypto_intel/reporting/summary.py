"""pt-BR text rendering of the performance metrics (terminal and reports)."""

from __future__ import annotations

from datetime import timedelta

from crypto_intel.reporting.metrics import EquityMetrics, TradeMetrics

MONTHS = ("jan", "fev", "mar", "abr", "mai", "jun", "jul", "ago", "set", "out", "nov", "dez")


def num(value: float, decimals: int = 2) -> str:
    """12345.678 -> 12.345,68 (and never "-0,00")."""
    if round(value, decimals) == 0:
        value = 0.0
    return f"{value:,.{decimals}f}".replace(",", "_").replace(".", ",").replace("_", ".")


def pct(value: float | None, decimals: int = 1) -> str:
    return "n/d" if value is None else f"{num(value * 100, decimals)}%"


def ratio(value: float | None) -> str:
    return "n/d" if value is None else num(value, 2)


def span(value: timedelta | None) -> str:
    if value is None:
        return "n/d"
    days = value.total_seconds() / 86_400
    return f"{num(days, 1)} dias"


def equity_lines(m: EquityMetrics) -> list[str]:
    dd = m.max_drawdown
    when = (
        f" (pico {dd.peak_time:%Y-%m-%d}, fundo {dd.trough_time:%Y-%m-%d})"
        if dd.peak_time and dd.trough_time
        else ""
    )
    return [
        f"Período: {m.start:%Y-%m-%d %H:%M} a {m.end:%Y-%m-%d %H:%M} UTC ({span(m.end - m.start)})",
        f"Retorno total (TWR): {pct(m.total_return)}",
        f"Retorno ao ano (CAGR): {pct(m.cagr)}",
        f"Volatilidade ao ano: {pct(m.volatility)}",
        f"Sharpe: {ratio(m.sharpe)}   Sortino: {ratio(m.sortino)}   Calmar: {ratio(m.calmar)}",
        f"Queda máxima (drawdown): {pct(dd.depth)}{when}",
        f"Maior tempo abaixo do pico anterior: {span(dd.duration)}",
        f"Ulcer Index: {pct(m.ulcer_index)}",
        f"Perda diária que só é superada em 5% dos dias (VaR 95%): {pct(m.var95)};"
        f" média nesses dias (CVaR 95%): {pct(m.cvar95)}",
        f"Idem em 1% dos dias (VaR 99%): {pct(m.var99)}; CVaR 99%: {pct(m.cvar99)}",
        f"Assimetria: {ratio(m.skew)}   Curtose em excesso: {ratio(m.excess_kurtosis)}"
        f"   Tail ratio: {ratio(m.tail_ratio)}",
        f"Tempo com alguma posição: {pct(m.exposure)}",
    ]


FEW_TRADES = 30


def trade_lines(t: TradeMetrics) -> list[str]:
    if t.count == 0:
        return ["Trades fechados: 0"]
    in_r = (
        "sem stop definido, não dá para medir em R"
        if t.expectancy_r is None
        else f"{num(t.expectancy_r)} R"
    )
    lines = [
        f"Trades fechados: {t.count}   Taxa de acerto: {pct(t.hit_rate)}",
        f"Payoff (ganho médio / perda média): {ratio(t.payoff)}"
        f"   Profit factor: {ratio(t.profit_factor)}",
        f"Resultado médio por trade, sobre o valor investido nele: {pct(t.expectancy_pct, 2)}"
        f" ({in_r})",
        f"Tempo médio em posição: {span(t.avg_holding)}",
        "Parte do lucro vinda dos 5 melhores trades: "
        + (
            "mais que todo o lucro (os outros trades, somados, deram prejuízo)"
            if t.top5_share is not None and t.top5_share > 1
            else pct(t.top5_share)
        ),
        f"Taxas pagas: {num(t.total_costs)} USDT"
        f" ({pct(t.costs_share_of_gross)} do resultado antes das taxas)",
        f"Giro (turnover): {ratio(t.turnover_per_year)} vezes o patrimônio por ano",
    ]
    if t.count < FEW_TRADES:
        lines.append(
            f"ATENÇÃO: só {t.count} trade(s). Com menos de {FEW_TRADES}, os números por trade"
            " (acerto, payoff, expectativa) não dizem nada estatisticamente."
        )
    return lines


def monthly_table(monthly: dict[tuple[int, int], float]) -> list[str]:
    years = sorted({y for y, _ in monthly})
    lines = ["Ano   " + " ".join(f"{m:>6}" for m in MONTHS) + "    Ano"]
    for year in years:
        cells: list[str] = []
        growth = 1.0
        for month in range(1, 13):
            r = monthly.get((year, month))
            if r is None:
                cells.append(f"{'':>6}")
                continue
            growth *= 1.0 + r
            cells.append(f"{num(r * 100, 1):>6}")
        lines.append(f"{year}  " + " ".join(cells) + f" {num((growth - 1) * 100, 1):>6}")
    lines.append("(mês em branco = fora do período dos dados)")
    return lines
