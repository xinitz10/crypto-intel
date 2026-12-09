"""Self-contained HTML report of one backtest run (F2.11, SPEC 10.3).

One file, no external scripts or fonts, so it opens offline in any browser and can
be archived next to the run. Every report carries the run's fingerprints (config
hash, data hash, code commit, event-log hash): with them the same numbers can be
reproduced later. Charts are inline SVG with a small hover script.
"""

from __future__ import annotations

import hashlib
import html
import json
import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

from crypto_intel.reporting.metrics import (
    EquityMetrics,
    EquityPoint,
    TradeMetrics,
    monthly_returns,
)
from crypto_intel.reporting.summary import MONTHS, equity_lines, num, trade_lines

MAX_CHART_POINTS = 1500
WIDTH, HEIGHT = 880, 260
PAD_L, PAD_R, PAD_T, PAD_B = 64, 16, 12, 28

# Reference palette (dataviz skill): series blue, diverging blue <-> red, gray midpoint.
SERIES = "#257de0"
SERIES_DARK = "#338ced"
POS, NEG, MID = (0x25, 0x7D, 0xE0), (0xEC, 0x46, 0x47), (0xEF, 0xEF, 0xEF)


@dataclass(frozen=True)
class Fingerprints:
    config_hash: str
    data_hash: str
    commit: str
    log_hash: str

    def run_id(self, params: Mapping[str, str]) -> str:
        """Same config, data, code and parameters -> same id."""
        payload = json.dumps({"fp": self.__dict__, "params": dict(params)}, sort_keys=True)
        return hashlib.sha256(payload.encode()).hexdigest()[:12]


@dataclass(frozen=True)
class Report:
    title: str
    params: Mapping[str, str]
    curve: Sequence[EquityPoint]
    equity: EquityMetrics
    trades: TradeMetrics
    fingerprints: Fingerprints
    generated_at: datetime
    extra_lines: Sequence[str] = field(default_factory=tuple[str, ...])
    checks: Sequence[str] = field(default_factory=tuple[str, ...])
    headline: str = ""


# --- fingerprints ----------------------------------------------------------------


def git_commit(repo: Path) -> str:
    """Commit of the checkout, read from ``.git`` without running git ("desconhecido" if none)."""
    head = repo / ".git" / "HEAD"
    if not head.is_file():
        return "desconhecido"
    ref = head.read_text(encoding="utf-8").strip()
    if not ref.startswith("ref: "):
        return ref[:12]
    name = ref[5:]
    loose = repo / ".git" / name
    if loose.is_file():
        return loose.read_text(encoding="utf-8").strip()[:12]
    packed = repo / ".git" / "packed-refs"
    if packed.is_file():
        for line in packed.read_text(encoding="utf-8").splitlines():
            parts = line.split(" ")
            if len(parts) == 2 and parts[1] == name:
                return parts[0][:12]
    return "desconhecido"


def data_hash(rows: bytes) -> str:
    return hashlib.sha256(rows).hexdigest()


# --- charts ----------------------------------------------------------------------


def downsample(points: Sequence[EquityPoint], limit: int = MAX_CHART_POINTS) -> list[EquityPoint]:
    """Keep at most ``limit`` points, always the first, the last and the lowest one."""
    if len(points) <= limit:
        return list(points)
    step = len(points) / (limit - 1)
    keep = {round(i * step) for i in range(limit - 1)} | {len(points) - 1}
    keep.add(min(range(len(points)), key=lambda i: points[i].equity))
    return [points[i] for i in sorted(keep)]


def _scale(values: Sequence[float], lo: float, hi: float, a: float, b: float) -> list[float]:
    span = hi - lo or 1.0
    return [a + (v - lo) / span * (b - a) for v in values]


def nice_ticks(lo: float, hi: float, count: int = 4) -> list[float]:
    """Round axis values (1, 2, 2.5 or 5 x 10^k apart) inside [lo, hi]."""
    if hi <= lo:
        return [lo]
    raw = (hi - lo) / count
    power = 10 ** math.floor(math.log10(raw))
    step = next(f * power for f in (1, 2, 2.5, 5, 10) if f * power >= raw)
    first = math.ceil(lo / step) * step
    return [first + i * step for i in range(int((hi - first) / step + 1e-9) + 1)]


def line_chart(
    chart_id: str,
    points: Sequence[EquityPoint],
    values: Sequence[float],
    *,
    label: str,
    fmt: str,
    area: bool = False,
    reference: Sequence[float] | None = None,
    reference_label: str = "",
) -> str:
    """SVG line (or area down from zero) with a hover crosshair.

    ``reference`` adds a dashed gray line (e.g. money deposited so far), named at its end.
    """
    lo, hi = min(values), max(values)
    if reference:
        lo, hi = min(lo, *reference), max(hi, *reference)
    if area:
        hi = max(hi, 0.0)
    x0, x1 = PAD_L, WIDTH - PAD_R
    y0, y1 = HEIGHT - PAD_B, PAD_T
    t0, t1 = points[0].time.timestamp(), points[-1].time.timestamp()
    xs = _scale([p.time.timestamp() for p in points], t0, t1, x0, x1)
    ys = _scale(values, lo, hi, y0, y1)
    path = " ".join(
        f"{'M' if i == 0 else 'L'}{x:.1f},{y:.1f}"
        for i, (x, y) in enumerate(zip(xs, ys, strict=True))
    )
    grid: list[str] = []
    ticks = nice_ticks(lo, hi)
    step = (ticks[1] - ticks[0]) * (100 if fmt == "pct" else 1) if len(ticks) > 1 else 1.0
    places = min(max(0, -math.floor(math.log10(step))), 4) if step > 0 else 0
    for tick in ticks:
        (ty,) = _scale([tick], lo, hi, y0, y1)
        text = num(tick * 100, places) + "%" if fmt == "pct" else num(tick, places)
        grid.append(
            f'<line class="grid" x1="{x0}" x2="{x1}" y1="{ty:.1f}" y2="{ty:.1f}"/>'
            f'<text class="tick" x="{x0 - 6}" y="{ty + 4:.1f}" text-anchor="end">{text}</text>'
        )
    grid.append(
        f'<text class="tick" x="{x0}" y="{HEIGHT - 8}" text-anchor="start">'
        f"{points[0].time:%Y-%m-%d}</text>"
    )
    years = sorted({p.time.year for p in points})
    for year in years[1:]:
        ts = datetime(year, 1, 1, tzinfo=points[0].time.tzinfo).timestamp()
        (tx,) = _scale([ts], t0, t1, x0, x1)
        grid.append(
            f'<text class="tick" x="{tx:.1f}" y="{HEIGHT - 8}" text-anchor="middle">{year}</text>'
        )
    ref = ""
    if reference:
        ry = _scale(reference, lo, hi, y0, y1)
        ref_path = " ".join(
            f"{'M' if i == 0 else 'L'}{x:.1f},{y:.1f}"
            for i, (x, y) in enumerate(zip(xs, ry, strict=True))
        )
        ref = (
            f'<path class="ref" d="{ref_path}"/>'
            f'<text class="tick" x="{x1 - 4}" y="{ry[-1] - 6:.1f}" text-anchor="end">'
            f"{html.escape(reference_label)}</text>"
        )
    fill = ""
    if area:
        (zero,) = _scale([0.0], lo, hi, y0, y1)
        fill = f'<path class="area" d="{path} L{xs[-1]:.1f},{zero:.1f} L{xs[0]:.1f},{zero:.1f} Z"/>'
    data = [
        [p.time.strftime("%Y-%m-%d %H:%M"), round(v, 6)]
        for p, v in zip(points, values, strict=True)
    ]
    return (
        f'<figure class="chart"><figcaption>{html.escape(label)}</figcaption>'
        f'<svg id="{chart_id}" viewBox="0 0 {WIDTH} {HEIGHT}" role="img"'
        f' aria-label="{html.escape(label)}"'
        f' data-fmt="{fmt}" data-x0="{x0}" data-x1="{x1}">'
        f'{"".join(grid)}<line class="axis" x1="{x0}" x2="{x1}" y1="{y0}" y2="{y0}"/>'
        f'{fill}{ref}<path class="line" d="{path}"/>'
        f'<line class="cross" y1="{y1}" y2="{y0}" x1="-10" x2="-10"/>'
        f'<circle class="dot" r="4" cx="-10" cy="-10"/></svg>'
        f'<script type="application/json" id="{chart_id}-data">{json.dumps(data)}</script>'
        f'<script type="application/json" id="{chart_id}-xy">'
        f"{json.dumps([[round(x, 1), round(y, 1)] for x, y in zip(xs, ys, strict=True)])}</script>"
        "</figure>"
    )


def drawdown_series(points: Sequence[EquityPoint]) -> list[float]:
    """Fall from the running peak at each point, as a negative fraction (flows removed)."""
    out: list[float] = []
    wealth, peak = 1.0, 1.0
    prev = points[0]
    for p in points:
        if p is not prev:
            wealth *= (p.equity - p.flow) / prev.equity
        peak = max(peak, wealth)
        out.append(wealth / peak - 1.0)
        prev = p
    return out


def deposited_series(points: Sequence[EquityPoint]) -> dict[datetime, float]:
    """Money put in so far at each point: the starting value plus every flow."""
    total = 0.0
    out: dict[datetime, float] = {}
    for i, p in enumerate(points):
        total += p.equity if i == 0 else p.flow
        out[p.time] = total
    return out


def _mix(a: tuple[int, int, int], b: tuple[int, int, int], t: float) -> str:
    r, g, bl = (round(x + (y - x) * t) for x, y in zip(a, b, strict=True))
    return f"#{r:02x}{g:02x}{bl:02x}"


def cell_color(value: float, full_scale: float) -> tuple[str, str]:
    """Diverging fill (blue up, red down, gray zero) and the ink that reads on it."""
    t = min(abs(value) / full_scale, 1.0) if full_scale else 0.0
    fill = _mix(MID, POS if value >= 0 else NEG, t)
    return fill, "#ffffff" if t > 0.6 else "#191919"


def monthly_heatmap(monthly: Mapping[tuple[int, int], float]) -> str:
    scale = max((abs(v) for v in monthly.values()), default=0.0)
    head = "".join(f"<th>{m}</th>" for m in MONTHS)
    rows: list[str] = []
    for year in sorted({y for y, _ in monthly}):
        cells: list[str] = []
        growth = 1.0
        for month in range(1, 13):
            value = monthly.get((year, month))
            if value is None:
                cells.append('<td class="empty"></td>')
                continue
            growth *= 1.0 + value
            fill, ink = cell_color(value, scale)
            text = num(value * 100, 1)
            cells.append(
                f'<td style="background:{fill};color:{ink}" '
                f'title="{MONTHS[month - 1]}/{year}: {text}%">{text}</td>'
            )
        rows.append(
            f"<tr><th>{year}</th>{''.join(cells)}"
            f"<td class='year'>{num((growth - 1) * 100, 1)}</td></tr>"
        )
    return (
        '<table class="heat"><caption>Retorno por mês (%). Azul = mês positivo, '
        "vermelho = negativo; mais forte = maior. Em branco = fora do período.</caption>"
        f"<thead><tr><th></th>{head}<th>Ano</th></tr></thead><tbody>{''.join(rows)}</tbody></table>"
    )


# --- page ------------------------------------------------------------------------

CSS = f"""
:root {{ --surface:#ffffff; --page:#f9f9f9; --ink:#191919; --ink2:#666666; --grid:#e7e7e7;
  --axis:#c2c2c2; --series:{SERIES}; --border:rgba(11,11,11,0.10); }}
@media (prefers-color-scheme: dark) {{ :root {{ --surface:#191919; --page:#0b0b0b; --ink:#efefef;
  --ink2:#9c9c9c; --grid:#303030; --axis:#474747; --series:{SERIES_DARK};
  --border:rgba(255,255,255,0.10); }} }}
body {{ background:var(--page); color:var(--ink); font:15px/1.5 system-ui,sans-serif;
  margin:0 auto; max-width:920px; padding:24px; }}
h1 {{ font-size:22px; margin:0 0 4px; }} h2 {{ font-size:17px; margin:28px 0 8px; }}
.sub {{ color:var(--ink2); margin:0 0 16px; }}
.card {{ background:var(--surface); border:1px solid var(--border); border-radius:8px;
  padding:12px 16px; }}
ul.metrics {{ list-style:none; padding:0; margin:0; }} ul.metrics li {{ padding:2px 0; }}
.chart {{ margin:0; position:relative; }} figcaption {{ color:var(--ink2); margin-bottom:4px; }}
svg {{ width:100%; height:auto; display:block; }}
.grid {{ stroke:var(--grid); stroke-width:1; }} .axis {{ stroke:var(--axis); stroke-width:1; }}
.tick {{ fill:var(--ink2); font-size:11px; }}
.line {{ fill:none; stroke:var(--series); stroke-width:2; stroke-linejoin:round; }}
.area {{ fill:var(--series); opacity:0.18; }}
.ref {{ fill:none; stroke:var(--ink2); stroke-width:1.5; stroke-dasharray:6 4; }}
.headline {{ font-size:17px; font-weight:600; margin:0 0 16px; }}
.cross {{ stroke:var(--axis); stroke-width:1; }}
.dot {{ fill:var(--series); stroke:var(--surface); stroke-width:2; }}
.tip {{ position:absolute; pointer-events:none; background:var(--surface); color:var(--ink);
  border:1px solid var(--border); border-radius:6px; padding:4px 8px; font-size:12px;
  display:none; }}
table.heat {{ border-collapse:separate; border-spacing:2px; font-size:12px; width:100%; }}
table.heat caption {{ text-align:left; color:var(--ink2); margin-bottom:4px; }}
table.heat td, table.heat th {{ text-align:center; padding:4px 2px; border-radius:4px; }}
table.heat th {{ color:var(--ink2); font-weight:500; }}
td.year {{ font-weight:600; }} td.empty {{ background:transparent; }}
table.fp {{ font:12px ui-monospace,monospace; }} table.fp td {{ padding:2px 8px 2px 0; }}
.warn {{ font-weight:600; }} .hint {{ color:var(--ink2); cursor:help; }}
"""

SCRIPT = """
document.querySelectorAll('svg[data-fmt]').forEach(function (svg) {
  var id = svg.id, fmt = svg.dataset.fmt;
  var data = JSON.parse(document.getElementById(id + '-data').textContent);
  var xy = JSON.parse(document.getElementById(id + '-xy').textContent);
  var tip = document.createElement('div'); tip.className = 'tip'; svg.parentNode.appendChild(tip);
  var cross = svg.querySelector('.cross'), dot = svg.querySelector('.dot');
  function show(ev) {
    var box = svg.getBoundingClientRect(), k = 880 / box.width;
    var x = (ev.clientX - box.left) * k, lo = 0, hi = xy.length - 1;
    while (hi - lo > 1) { var mid = (lo + hi) >> 1; if (xy[mid][0] < x) lo = mid; else hi = mid; }
    var i = Math.abs(xy[lo][0] - x) < Math.abs(xy[hi][0] - x) ? lo : hi;
    cross.setAttribute('x1', xy[i][0]); cross.setAttribute('x2', xy[i][0]);
    dot.setAttribute('cx', xy[i][0]); dot.setAttribute('cy', xy[i][1]);
    var v = data[i][1], txt = fmt === 'pct' ? (v * 100).toFixed(1).replace('.', ',') + '%'
      : v.toLocaleString('pt-BR', {minimumFractionDigits: 2, maximumFractionDigits: 2}) + ' USDT';
    tip.textContent = data[i][0] + ' UTC: ' + txt; tip.style.display = 'block';
    var left = xy[i][0] / k + 12; if (left > box.width - 180) left -= 200;
    tip.style.left = left + 'px'; tip.style.top = (xy[i][1] / k + 8) + 'px';
  }
  svg.addEventListener('pointermove', show);
  svg.addEventListener('pointerleave', function () { tip.style.display = 'none';
    cross.setAttribute('x1', -10); cross.setAttribute('x2', -10); dot.setAttribute('cx', -10); });
});
"""


HINTS = {
    "Retorno total": "Quanto o dinheiro cresceu no período, sem contar aportes e saques.",
    "Retorno ao ano": "Crescimento médio por ano, com juros compostos.",
    "Volatilidade": "Quanto o resultado sobe e desce de um dia para o outro, expresso ao ano.",
    "Sharpe": "Sharpe: retorno por unidade de oscilação (acima de 1 é bom). Sortino: igual, "
    "mas só conta as quedas. Calmar: retorno ao ano dividido pela queda máxima.",
    "Queda máxima": "A maior perda a partir de um pico, antes de voltar a ele.",
    "Maior tempo": "Quanto tempo o patrimônio ficou abaixo de um pico anterior.",
    "Ulcer": "Junta a profundidade e a duração das quedas. Menor = menos sofrimento.",
    "Perda diária": "VaR: perda de um dia que só é superada nos piores dias. "
    "CVaR: a perda média nesses piores dias.",
    "Idem em 1%": "Igual à linha de cima, olhando só o 1% de piores dias.",
    "Assimetria": "Assimetria negativa = quedas raras e grandes. Curtose alta = dias extremos "
    "mais comuns que o normal. Tail ratio acima de 1 = dias extremos bons maiores que os ruins.",
    "Tempo com alguma posição": "Parte do tempo com algum dinheiro aplicado em ativos "
    "(mesmo que pouco).",
    "Beta": "Beta: quanto o resultado anda quando a referência anda 1%. "
    "Correlação: o quanto andam juntos (1 = sempre).",
    "Retorno ponderado": "XIRR: retorno ao ano que considera quando e quanto foi aportado.",
    "Payoff": "Payoff: ganho médio / perda média. "
    "Profit factor: soma dos ganhos / soma das perdas.",
    "Giro": "Quantas vezes o patrimônio foi comprado e vendido por ano. Mais giro = mais custo.",
}


def _hint(line: str) -> str:
    return next((text for key, text in HINTS.items() if line.startswith(key)), "")


def _list(lines: Sequence[str]) -> str:
    items = "".join(
        f'<li class="{"warn" if line.startswith("ATENÇÃO") else ""}"'
        f' title="{html.escape(_hint(line))}">'
        f"{html.escape(line.replace('   ', ' · '))}"
        f"{' <span class="hint">ⓘ</span>' if _hint(line) else ''}</li>"
        for line in lines
    )
    return f'<ul class="metrics">{items}</ul>'


def render(report: Report) -> str:
    fp = report.fingerprints
    sample = downsample(report.curve)
    deposits = deposited_series(report.curve)
    has_flows = any(p.flow for p in report.curve)
    equity_chart = line_chart(
        "equity",
        sample,
        [p.equity for p in sample],
        label="Patrimônio (USDT)" + (" e total aportado (tracejado)" if has_flows else ""),
        fmt="usdt",
        reference=[deposits[p.time] for p in sample] if has_flows else None,
        reference_label="Total aportado",
    )
    dd_chart = line_chart(
        "drawdown",
        sample,
        drawdown_series(sample),
        label="Queda desde o pico (%)",
        fmt="pct",
        area=True,
    )
    params = "".join(
        f"<tr><td>{html.escape(k)}</td><td>{html.escape(v)}</td></tr>"
        for k, v in report.params.items()
    )
    fps = "".join(
        f"<tr><td>{name}</td><td>{html.escape(value)}</td></tr>"
        for name, value in (
            ("Execução (run id)", fp.run_id(report.params)),
            ("Configuração do projeto, configs/base.yaml (config_hash)", fp.config_hash),
            ("Dados (data_hash)", fp.data_hash),
            ("Código (commit)", fp.commit),
            ("Eventos (log_hash)", fp.log_hash),
        )
    )
    checks = (
        f"<h2>Conferência independente</h2><div class='card'>{_list(report.checks)}</div>"
        if report.checks
        else ""
    )
    return f"""<!DOCTYPE html>
<html lang="pt-BR"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{html.escape(report.title)}</title><style>{CSS}</style></head>
<body>
<h1>{html.escape(report.title)}</h1>
{f'<p class="headline">{html.escape(report.headline)}</p>' if report.headline else ""}
<p class="sub">Gerado em {report.generated_at:%Y-%m-%d %H:%M} UTC.
Passe o mouse nos gráficos para ver os valores e nos ⓘ para ver o que cada número quer dizer.</p>
<div class="card">{equity_chart}</div>
<h2>Quedas</h2>
<div class="card">{dd_chart}</div>
<h2>Resultado e risco</h2>
<div class="card">{_list([*equity_lines(report.equity), *report.extra_lines])}</div>
<h2>Operações</h2>
<div class="card">{_list(trade_lines(report.trades))}</div>
<h2>Retorno por mês</h2>
<div class="card">{monthly_heatmap(monthly_returns(report.curve))}</div>
{checks}
<h2>Parâmetros</h2>
<div class="card"><table class="fp">{params}</table></div>
<h2>Impressão digital (para reproduzir este resultado)</h2>
<div class="card"><table class="fp">{fps}</table></div>
<script>{SCRIPT}</script>
</body></html>
"""


def report_json(report: Report) -> dict[str, object]:
    eq, tr, fp = report.equity, report.trades, report.fingerprints
    return {
        "title": report.title,
        "run_id": fp.run_id(report.params),
        "generated_at": report.generated_at.isoformat(),
        "params": dict(report.params),
        "fingerprints": dict(fp.__dict__),
        "equity": {
            "total_return": eq.total_return,
            "cagr": eq.cagr,
            "volatility": eq.volatility,
            "sharpe": eq.sharpe,
            "sortino": eq.sortino,
            "calmar": eq.calmar,
            "max_drawdown": eq.max_drawdown.depth,
            "ulcer_index": eq.ulcer_index,
            "var95": eq.var95,
            "cvar95": eq.cvar95,
            "exposure": eq.exposure,
        },
        "trades": {
            "count": tr.count,
            "hit_rate": tr.hit_rate,
            "profit_factor": tr.profit_factor,
            "total_costs": tr.total_costs,
        },
    }


def write_report(report: Report, folder: Path) -> Path:
    """Write ``<run id>.html`` and the matching ``.json``; returns the HTML path.

    Re-running the same configuration, data, code and parameters gives the same run
    id, so the files are replaced instead of piling up identical copies.
    """
    folder.mkdir(parents=True, exist_ok=True)
    stem = report.fingerprints.run_id(report.params)
    page = folder / f"{stem}.html"
    page.write_text(render(report), encoding="utf-8")
    (folder / f"{stem}.json").write_text(
        json.dumps(report_json(report), indent=2, ensure_ascii=False), encoding="utf-8"
    )
    return page
