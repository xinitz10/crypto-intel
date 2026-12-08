"""Quality report (pt-BR Markdown) over everything stored for the universe."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

import polars as pl

from crypto_intel.core.clock import Clock
from crypto_intel.core.market import BarInterval, instrument_id
from crypto_intel.data.ingest.binance_vision import (
    EXCHANGE,
    load_bars,
    load_funding,
    load_metrics,
    summarize_funding,
    summarize_metrics,
)
from crypto_intel.data.quality import (
    CHECK_BAD_TICK,
    CHECK_FROZEN,
    CHECK_GAP,
    CHECK_HALT,
    CHECK_MARKET_MOVE,
    CHECK_SPIKE,
    CHECK_VOLUME,
    ISSUE_SCHEMA,
    QualityConfig,
    check_bars,
    classify_shared_events,
)
from crypto_intel.data.storage import atomic_write, data_dir

MEANING = {
    CHECK_HALT: ("a própria Binance parou; não é erro nosso", "nenhuma: o backtest não opera"),
    CHECK_GAP: ("falta candle só nesta moeda", "investigar; o backtest não opera no buraco"),
    CHECK_MARKET_MOVE: ("queda ou alta forte em muitas moedas juntas", "nenhuma: é real"),
    CHECK_SPIKE: ("movimento muito acima do normal da moeda", "nenhuma; mede o risco"),
    CHECK_BAD_TICK: (
        "subiu/caiu e voltou no candle seguinte",
        "suspeita de manipulação; cautela",
    ),
    CHECK_FROZEN: ("preço parado e nenhum negócio", "não operar nesses períodos"),
    CHECK_VOLUME: ("muito volume e preço parado", "suspeita de volume artificial"),
}


@dataclass
class QualityReport:
    symbols: int = 0
    candles: int = 0
    first: datetime | None = None
    last: datetime | None = None
    issues: pl.DataFrame = field(default_factory=lambda: pl.DataFrame(schema=ISSUE_SCHEMA))
    derivatives: list[str] = field(default_factory=list[str])
    markdown: str = ""
    path: Path | None = None


def _n(value: int) -> str:
    """Thousands separator in the pt-BR style: 2.249.854."""
    return f"{value:,}".replace(",", ".")


def _fmt(t: object) -> str:
    return f"{t:%Y-%m-%d %H:%M}" if isinstance(t, datetime) else str(t)


def _derivatives_lines(symbol: str, root: Path) -> list[str]:
    lines: list[str] = []
    funding = load_funding(symbol, root)
    if not funding.is_empty():
        s = summarize_funding(funding)
        lines.append(
            f"- Funding {symbol}: {_n(s.rows)} registros ({_fmt(s.first)[:10]} a "
            f"{_fmt(s.last)[:10]}), {s.gaps} lacuna(s)."
        )
    metrics = load_metrics(symbol, root)
    if not metrics.is_empty():
        s = summarize_metrics(metrics)
        nulls = metrics["open_interest"].null_count()
        lines.append(
            f"- Open interest {symbol} (5 min): {_n(s.rows)} registros, {s.gaps} lacuna(s) "
            f"({s.missing_points} pontos), {nulls} valores inválidos gravados como vazio."
        )
    return lines


def _render(report: QualityReport, interval: BarInterval, cfg: QualityConfig, now: datetime) -> str:
    issues = report.issues
    counts = dict(issues.group_by("check").len().iter_rows()) if issues.height else {}
    out: list[str] = [
        f"# Relatório de qualidade dos dados — {now:%Y-%m-%d %H:%M} UTC",
        "",
        f"Candles de {interval.value} de **{report.symbols} moedas** (todas que já passaram pelo "
        f"universo), **{_n(report.candles)} candles** de {_fmt(report.first)[:10]} a "
        f"{_fmt(report.last)}.",
        "",
        "Nada é apagado nem corrigido: o relatório só aponta o que merece atenção.",
        "",
        "## Resumo",
        "",
        "| Achado | Quantos | O que significa | O que fazer |",
        "|---|---:|---|---|",
    ]
    for check, (meaning, action) in MEANING.items():
        out.append(f"| {check} | {counts.get(check, 0)} | {meaning} | {action} |")
    halts = issues.filter(pl.col("check") == CHECK_HALT)
    if halts.height:
        out += ["", "## Paradas gerais da Binance", ""]
        for row in (
            halts.group_by("start").agg(pl.len(), pl.col("bars").max()).sort("start").iter_rows()
        ):
            out.append(f"- {_fmt(row[0])} UTC: {row[2]} candle(s) faltando em {row[1]} moedas.")
    moves = issues.filter(pl.col("check") == CHECK_MARKET_MOVE)
    if moves.height:
        out += ["", "## Movimentos fortes do mercado inteiro (reais)", ""]
        grouped = moves.group_by("start").agg(pl.len().alias("n")).sort("start")
        for start, n in grouped.iter_rows():
            out.append(f"- {_fmt(start)} UTC: {n} moedas com salto extremo no mesmo candle.")
    for title, check in (
        ("Picos que voltam logo depois", CHECK_BAD_TICK),
        ("Lacunas isoladas", CHECK_GAP),
        ("Feed congelado", CHECK_FROZEN),
        ("Volume alto sem movimento de preço", CHECK_VOLUME),
    ):
        rows = issues.filter(pl.col("check") == check).sort("start")
        if rows.height:
            out += ["", f"## {title}", ""]
            for r in rows.iter_rows(named=True):
                symbol = str(r["instrument_id"]).split(":", 1)[1]
                detail = f": {r['detail']}" if r["detail"] else ""
                out.append(f"- {symbol}, {_fmt(r['start'])} UTC ({r['bars']} candle(s)){detail}")
    spikes = issues.filter(pl.col("check").is_in([CHECK_SPIKE, CHECK_BAD_TICK]))
    if spikes.height:
        out += ["", "## Moedas mais instáveis (saltos extremos isolados)", ""]
        top = (
            spikes.group_by("instrument_id")
            .len()
            .sort(["len", "instrument_id"], descending=[True, False])
        )
        for inst, n in top.head(10).iter_rows():
            out.append(f"- {str(inst).split(':', 1)[1]}: {n}")
    if report.derivatives:
        out += ["", "## Funding e open interest (só análise)", "", *report.derivatives]
    out += [
        "",
        "## Já tratado na normalização (não aparece acima)",
        "",
        "- Horários repetidos, fora de ordem ou desalinhados: rejeitados.",
        "- Linhas idênticas repetidas (ex.: AXSUSDT 1d 2026-02): descartadas com aviso.",
        "- Mudança de milissegundos para microssegundos nos arquivos de 2025 em diante.",
        "- Métricas de futuros fora de ordem dentro do arquivo: reordenadas.",
        "",
        "## Ainda não coberto",
        "",
        "- Divergência de preço entre exchanges: só usamos a Binance por enquanto.",
        "- Feed congelado em tempo real: entra com a gravação contínua (entrega 5).",
        "",
        "## Parâmetros usados",
        "",
        f"- Salto extremo: variação de pelo menos {cfg.spike_min_return:.0%} e "
        f"{cfg.spike_mad_multiple:g}x a variação típica dos últimos {cfg.window_bars} candles.",
        f"- Pico que volta: o candle seguinte devolve {cfg.bad_tick_reversal:.0%} ou mais.",
        f"- Evento do mercado inteiro: o mesmo candle em {cfg.halt_min_symbols} moedas ou mais.",
        f"- Feed congelado: {cfg.frozen_min_bars}+ candles seguidos sem negócio.",
        f"- Volume suspeito: {cfg.volume_spike_multiple:g}x o volume típico com faixa de preço "
        f"menor que {cfg.volume_spike_max_return:.1%}.",
        "",
    ]
    return "\n".join(out)


def build_quality_report(
    symbols: list[str],
    clock: Clock,
    *,
    interval: BarInterval = BarInterval.H1,
    cfg: QualityConfig | None = None,
    derivatives_symbols: tuple[str, ...] = ("BTCUSDT",),
    root: Path | None = None,
) -> QualityReport:
    root = root or data_dir()
    cfg = cfg or QualityConfig()
    report = QualityReport()
    frames: list[pl.DataFrame] = []
    for symbol in symbols:
        bars = load_bars(instrument_id(EXCHANGE, symbol), interval, root)
        if bars.is_empty():
            continue
        report.symbols += 1
        report.candles += bars.height
        first, last = bars.item(0, "open_time"), bars.item(-1, "open_time")
        report.first = first if report.first is None else min(report.first, first)
        report.last = last if report.last is None else max(report.last, last)
        frames.append(check_bars(bars, interval, cfg))
    if frames:
        report.issues = classify_shared_events(pl.concat(frames), cfg)
    for symbol in derivatives_symbols:
        report.derivatives += _derivatives_lines(symbol, root)
    now = clock.now()
    report.markdown = _render(report, interval, cfg, now)
    folder = root / "reports" / "quality"
    report.path = folder / f"{now:%Y-%m-%d}_{interval.value}.md"
    atomic_write(report.path, lambda p: p.write_text(report.markdown, encoding="utf-8"))
    atomic_write(folder / f"{now:%Y-%m-%d}_{interval.value}.parquet", report.issues.write_parquet)
    return report
