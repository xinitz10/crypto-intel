"""Lead-lag (F5.05d): correlation of one market's return with another's a few bars later."""

from __future__ import annotations

import math
import random
from datetime import UTC, datetime, timedelta

import pytest

from crypto_intel.backtest.leadlag import lead_lag

DAY = timedelta(days=1)
T0 = datetime(2024, 1, 1, tzinfo=UTC)


def prices(rets: list[float]) -> list[float]:
    out = [100.0]
    for r in rets:
        out.append(out[-1] * math.exp(r))
    return out


def pair(n: int, lag: int) -> tuple[list[datetime], list[float], list[float]]:
    rng = random.Random(7)  # noqa: S311 - reproducible test data
    lead = [rng.gauss(0, 0.02) for _ in range(n)]
    noise = [rng.gauss(0, 0.002) for _ in range(n)]
    follow = [(lead[i - lag] if i >= lag else 0.0) + noise[i] for i in range(n)]
    times = [T0 + DAY * i for i in range(n + 1)]
    return times, prices(lead), prices(follow)


def test_follower_one_bar_behind() -> None:
    times, lead, follow = pair(400, 1)
    rep = lead_lag((times, lead), (times, follow), 2, DAY)
    by = {r.lag: r for r in rep.lags}
    assert [r.lag for r in rep.lags] == [-2, -1, 0, 1, 2]
    assert by[1].corr > 0.95 and by[1].t_stat > 50
    assert abs(by[0].corr) < 0.2 and abs(by[-1].corr) < 0.2 and abs(by[2].corr) < 0.2
    assert by[1].n == 399  # 400 returns, the first has no leader bar before it
    assert rep.bars == 401


def test_missing_bars_break_the_pairs() -> None:
    times, lead, follow = pair(50, 1)
    keep = [i for i in range(len(times)) if i != 20]  # leader misses one bar
    rep = lead_lag(([times[i] for i in keep], [lead[i] for i in keep]), (times, follow), 1, DAY)
    by = {r.lag: r for r in rep.lags}
    # leader returns of bars 20 and 21 are gone (21 crosses the hole): two fewer pairs
    assert by[1].n == 49 - 2


def test_bad_input() -> None:
    times, lead, follow = pair(10, 1)
    with pytest.raises(ValueError, match="pelo menos 1"):
        lead_lag((times, lead), (times, follow), 0, DAY)
    with pytest.raises(ValueError, match="tamanhos"):
        lead_lag((times, lead[:-1]), (times, follow), 1, DAY)
    later = [t + DAY * 100 for t in times]
    with pytest.raises(ValueError, match="em comum"):
        lead_lag((times, lead), (later, follow), 1, DAY)
