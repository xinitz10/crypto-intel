"""Feature engine (F3.01): per-asset trend, volatility and flow features, bar by bar.

Every feature at a bar uses only that bar and earlier ones, so the value at time t is
what was knowable at the bar's ``available_time``. ``FeatureEngine`` is the
incremental version used live and in backtests; ``features_frame`` computes the same
numbers for a whole history with Polars, and the parity test keeps them equal.

Features (``None`` until there is enough history):

* trend: ``ret_1d/7d/30d/90d`` (log return over n bars), ``sma50_gap`` and
  ``sma200_gap`` (close / average - 1), ``sma50_slope`` (5-bar change of the 50-bar
  average), ``donchian20`` (position of the close inside the 20-bar high-low channel,
  0 = at the low, 1 = at the high), ``adx14`` (trend strength, Wilder).
* volatility (annualised): ``vol_cc30`` (close-to-close), ``vol_park30`` (Parkinson,
  high-low), ``vol_gk30`` (Garman-Klass, OHLC), ``atr14_pct`` (ATR / close),
  ``bb_width20`` (Bollinger width / average), ``squeeze_rank120`` (where today's width
  sits among the last 120, 0 = narrowest).
* flow: ``taker_buy7`` (share of the last 7 bars' volume bought at market).
"""

from __future__ import annotations

import math
from collections import deque
from dataclasses import dataclass, field
from datetime import datetime

import polars as pl

from crypto_intel.core.events import Bar

BARS_PER_YEAR = 365.0
RET_WINDOWS = (1, 7, 30, 90)
VOL_WINDOW = 30
ADX_WINDOW = 14
HISTORY = 200 + 6  # longest window (sma200) plus the slope lag

FEATURES: tuple[str, ...] = (
    *(f"ret_{n}d" for n in RET_WINDOWS),
    "sma50_gap",
    "sma200_gap",
    "sma50_slope",
    "donchian20",
    "adx14",
    "vol_cc30",
    "vol_park30",
    "vol_gk30",
    "atr14_pct",
    "bb_width20",
    "squeeze_rank120",
    "taker_buy7",
)


@dataclass(frozen=True)
class FeatureRow:
    instrument: str
    open_time: datetime
    available_time: datetime
    values: dict[str, float | None]


def _mean(xs: list[float]) -> float:
    return sum(xs) / len(xs)


def _std(xs: list[float]) -> float:
    m = _mean(xs)
    return math.sqrt(sum((x - m) ** 2 for x in xs) / (len(xs) - 1))


@dataclass
class _Wilder:
    """Wilder smoothing: the first value is the plain mean of ``n`` inputs."""

    n: int
    seed: list[float] = field(default_factory=list[float])
    value: float | None = None

    def update(self, x: float) -> float | None:
        if self.value is None:
            self.seed.append(x)
            if len(self.seed) == self.n:
                self.value = _mean(self.seed)
            return self.value
        self.value = self.value + (x - self.value) / self.n
        return self.value


@dataclass
class _Asset:
    o: deque[float] = field(default_factory=lambda: deque(maxlen=HISTORY))
    h: deque[float] = field(default_factory=lambda: deque(maxlen=HISTORY))
    lo: deque[float] = field(default_factory=lambda: deque(maxlen=HISTORY))
    c: deque[float] = field(default_factory=lambda: deque(maxlen=HISTORY))
    v: deque[float] = field(default_factory=lambda: deque(maxlen=HISTORY))
    tb: deque[float | None] = field(default_factory=lambda: deque(maxlen=HISTORY))
    sma50: deque[float] = field(default_factory=lambda: deque(maxlen=6))
    widths: deque[float] = field(default_factory=lambda: deque(maxlen=120))
    tr: _Wilder = field(default_factory=lambda: _Wilder(ADX_WINDOW))
    plus: _Wilder = field(default_factory=lambda: _Wilder(ADX_WINDOW))
    minus: _Wilder = field(default_factory=lambda: _Wilder(ADX_WINDOW))
    adx: _Wilder = field(default_factory=lambda: _Wilder(ADX_WINDOW))
    atr: deque[float] = field(default_factory=lambda: deque(maxlen=ADX_WINDOW))


class FeatureEngine:
    """Feed closed bars in time order (any number of instruments); get one row per bar."""

    def __init__(self) -> None:
        self._assets: dict[str, _Asset] = {}

    def on_bar(self, bar: Bar) -> FeatureRow:
        a = self._assets.setdefault(bar.instrument, _Asset())
        o, h, lo, c = (float(x) for x in (bar.open, bar.high, bar.low, bar.close))
        prev_c = a.c[-1] if a.c else None
        prev_h = a.h[-1] if a.h else None
        prev_l = a.lo[-1] if a.lo else None
        a.o.append(o)
        a.h.append(h)
        a.lo.append(lo)
        a.c.append(c)
        a.v.append(float(bar.volume))
        a.tb.append(None if bar.taker_buy_volume is None else float(bar.taker_buy_volume))
        out: dict[str, float | None] = dict.fromkeys(FEATURES)
        closes = list(a.c)
        n = len(closes)
        for w in RET_WINDOWS:
            if n > w:
                out[f"ret_{w}d"] = math.log(closes[-1] / closes[-1 - w])
        if n >= 50:
            sma50 = _mean(closes[-50:])
            a.sma50.append(sma50)
            out["sma50_gap"] = c / sma50 - 1
            if len(a.sma50) == 6:
                out["sma50_slope"] = a.sma50[-1] / a.sma50[0] - 1
        if n >= 200:
            out["sma200_gap"] = c / _mean(closes[-200:]) - 1
        if n >= 20:
            hi, low = max(list(a.h)[-20:]), min(list(a.lo)[-20:])
            out["donchian20"] = (c - low) / (hi - low) if hi > low else 0.5
            mean20 = _mean(closes[-20:])
            sd20 = math.sqrt(sum((x - mean20) ** 2 for x in closes[-20:]) / 20)
            width = 4 * sd20 / mean20
            out["bb_width20"] = width
            a.widths.append(width)
            if len(a.widths) == 120:
                out["squeeze_rank120"] = sum(1 for x in a.widths if x < width) / 119
        self._adx(a, h, lo, prev_c, prev_h, prev_l, out)
        self._vol(a, out)
        if n >= 7:
            tbs = list(a.tb)[-7:]
            vol7 = sum(list(a.v)[-7:])
            if all(t is not None for t in tbs) and vol7 > 0:
                out["taker_buy7"] = sum(t for t in tbs if t is not None) / vol7
        return FeatureRow(bar.instrument, bar.open_time, bar.available_time, out)

    def _adx(
        self,
        a: _Asset,
        h: float,
        lo: float,
        prev_c: float | None,
        prev_h: float | None,
        prev_l: float | None,
        out: dict[str, float | None],
    ) -> None:
        if prev_c is None or prev_h is None or prev_l is None:
            a.atr.append(h - lo)
            return
        tr = max(h - lo, abs(h - prev_c), abs(lo - prev_c))
        a.atr.append(tr)
        if len(a.atr) == ADX_WINDOW:
            out["atr14_pct"] = _mean(list(a.atr)) / float(a.c[-1])
        up, down = h - prev_h, prev_l - lo
        plus_dm = up if up > down and up > 0 else 0.0
        minus_dm = down if down > up and down > 0 else 0.0
        str_ = a.tr.update(tr)
        sp = a.plus.update(plus_dm)
        sm = a.minus.update(minus_dm)
        if str_ is None or sp is None or sm is None or str_ == 0:
            return
        pdi, mdi = 100 * sp / str_, 100 * sm / str_
        dx = 100 * abs(pdi - mdi) / (pdi + mdi) if pdi + mdi > 0 else 0.0
        out["adx14"] = a.adx.update(dx)

    def _vol(self, a: _Asset, out: dict[str, float | None]) -> None:
        n = len(a.c)
        if n > VOL_WINDOW:
            closes = list(a.c)[-(VOL_WINDOW + 1) :]
            rets = [math.log(closes[i + 1] / closes[i]) for i in range(VOL_WINDOW)]
            out["vol_cc30"] = _std(rets) * math.sqrt(BARS_PER_YEAR)
        if n < VOL_WINDOW:
            return
        o = list(a.o)[-VOL_WINDOW:]
        h = list(a.h)[-VOL_WINDOW:]
        lo = list(a.lo)[-VOL_WINDOW:]
        cl = list(a.c)[-VOL_WINDOW:]
        park = [math.log(h[i] / lo[i]) ** 2 for i in range(VOL_WINDOW)]
        out["vol_park30"] = math.sqrt(_mean(park) / (4 * math.log(2)) * BARS_PER_YEAR)
        gk = [
            0.5 * math.log(h[i] / lo[i]) ** 2 - (2 * math.log(2) - 1) * math.log(cl[i] / o[i]) ** 2
            for i in range(VOL_WINDOW)
        ]
        out["vol_gk30"] = math.sqrt(max(_mean(gk), 0.0) * BARS_PER_YEAR)


def features_frame(bars: pl.DataFrame) -> pl.DataFrame:
    """The same features for a whole history (vectorised). One row per input bar."""
    g = "instrument_id"
    prev_c = pl.col("close").shift(1).over(g)
    prev_h = pl.col("high").shift(1).over(g)
    prev_l = pl.col("low").shift(1).over(g)
    n = pl.int_range(pl.len()).over(g) + 1
    tr = (
        pl.when(prev_c.is_null())
        .then(pl.col("high") - pl.col("low"))
        .otherwise(
            pl.max_horizontal(
                pl.col("high") - pl.col("low"),
                (pl.col("high") - prev_c).abs(),
                (pl.col("low") - prev_c).abs(),
            )
        )
    )
    up = pl.col("high") - prev_h
    down = prev_l - pl.col("low")
    df = (
        bars.sort(g, "open_time")
        .with_columns(
            n=n,
            tr=tr,
            plus_dm=pl.when((up > down) & (up > 0)).then(up).otherwise(0.0),
            minus_dm=pl.when((down > up) & (down > 0)).then(down).otherwise(0.0),
            log_ret=(pl.col("close") / prev_c).log(),
            sma50=pl.col("close").rolling_mean(50).over(g),
            sma200=pl.col("close").rolling_mean(200).over(g),
            mean20=pl.col("close").rolling_mean(20).over(g),
            sd20=pl.col("close").rolling_std(20, ddof=0).over(g),
            hi20=pl.col("high").rolling_max(20).over(g),
            lo20=pl.col("low").rolling_min(20).over(g),
            park=(pl.col("high") / pl.col("low")).log().pow(2),
            gk=0.5 * (pl.col("high") / pl.col("low")).log().pow(2)
            - (2 * math.log(2) - 1) * (pl.col("close") / pl.col("open")).log().pow(2),
        )
        .with_columns(
            width=4 * pl.col("sd20") / pl.col("mean20"),
            atr14=pl.col("tr").rolling_mean(ADX_WINDOW).over(g),
        )
    )
    adx = _adx_columns(df)
    df = df.with_columns(adx14=pl.Series(adx, dtype=pl.Float64), squeeze=_squeeze(df))
    ann = math.sqrt(BARS_PER_YEAR)
    tb7 = pl.col("taker_buy_base_volume").rolling_sum(7).over(g)
    tb_ok = pl.col("taker_buy_base_volume").is_null().cast(pl.Int32).rolling_sum(7).over(g) == 0
    return df.select(
        g,
        "open_time",
        "available_time",
        *(
            pl.when(pl.col("n") > w)
            .then((pl.col("close") / pl.col("close").shift(w).over(g)).log())
            .alias(f"ret_{w}d")
            for w in RET_WINDOWS
        ),
        (pl.col("close") / pl.col("sma50") - 1).alias("sma50_gap"),
        (pl.col("close") / pl.col("sma200") - 1).alias("sma200_gap"),
        (pl.col("sma50") / pl.col("sma50").shift(5).over(g) - 1).alias("sma50_slope"),
        pl.when(pl.col("hi20") > pl.col("lo20"))
        .then((pl.col("close") - pl.col("lo20")) / (pl.col("hi20") - pl.col("lo20")))
        .otherwise(pl.when(pl.col("hi20").is_not_null()).then(0.5))
        .alias("donchian20"),
        "adx14",
        (pl.col("log_ret").rolling_std(VOL_WINDOW).over(g) * ann).alias("vol_cc30"),
        ((pl.col("park").rolling_mean(VOL_WINDOW).over(g) / (4 * math.log(2))).sqrt() * ann).alias(
            "vol_park30"
        ),
        (pl.col("gk").rolling_mean(VOL_WINDOW).over(g).clip(lower_bound=0).sqrt() * ann).alias(
            "vol_gk30"
        ),
        pl.when(pl.col("n") > 1).then(pl.col("atr14") / pl.col("close")).alias("atr14_pct"),
        pl.col("width").alias("bb_width20"),
        pl.col("squeeze").alias("squeeze_rank120"),
        pl.when(tb_ok & (pl.col("volume").rolling_sum(7).over(g) > 0))
        .then(tb7 / pl.col("volume").rolling_sum(7).over(g))
        .alias("taker_buy7"),
    )


def _adx_columns(df: pl.DataFrame) -> list[float | None]:
    """Wilder recursions are inherently sequential: run them per instrument."""
    out: list[float | None] = []
    for _, part in df.group_by("instrument_id", maintain_order=True):
        tr_s, pl_s, mi_s, adx_s = (_Wilder(ADX_WINDOW) for _ in range(4))
        first = True
        for tr, p, m in zip(part["tr"], part["plus_dm"], part["minus_dm"], strict=True):
            if first:
                first = False
                out.append(None)
                continue
            s, sp, sm = tr_s.update(tr), pl_s.update(p), mi_s.update(m)
            if s is None or sp is None or sm is None or s == 0:
                out.append(None)
                continue
            pdi, mdi = 100 * sp / s, 100 * sm / s
            dx = 100 * abs(pdi - mdi) / (pdi + mdi) if pdi + mdi > 0 else 0.0
            out.append(adx_s.update(dx))
    return out


def _squeeze(df: pl.DataFrame) -> pl.Series:
    out: list[float | None] = []
    for _, part in df.group_by("instrument_id", maintain_order=True):
        widths: deque[float] = deque(maxlen=120)
        for w in part["width"]:
            if w is None:
                out.append(None)
                continue
            widths.append(float(w))
            out.append(sum(1 for x in widths if x < w) / 119 if len(widths) == 120 else None)
    return pl.Series(out, dtype=pl.Float64)
