"""Validation tools (F2.18): is a backtest result real or luck?

* ``walk_forward``: train on the past, test on the following block, roll forward.
* ``purged_kfold``: k-fold that drops training samples whose label overlaps the test
  block (purge) and the samples right after it (embargo), so nothing leaks across.
* ``cpcv_splits``: combinatorial purged cross-validation; many test paths, not one.
* ``pbo``: probability of backtest overfitting (CSCV): how often the configuration that
  is best in-sample ends in the bottom half out-of-sample.
* ``deflated_sharpe``: probability that the true Sharpe is above zero after correcting
  for the number of trials, the sample length, skewness and fat tails.
* ``block_bootstrap``: Monte Carlo that resamples blocks of returns (keeping short-term
  dependence) to show the spread of outcomes the same strategy could have had.

References: Bailey & López de Prado, "The Deflated Sharpe Ratio" (2014); Bailey,
Borwein, López de Prado & Zhu, "The Probability of Backtest Overfitting" (2015);
López de Prado, "Advances in Financial Machine Learning" (2018), ch. 7 and 12.
Pure Python: the inputs are small (hundreds to a few thousand periods).
"""

from __future__ import annotations

import math
import random
from collections.abc import Sequence
from dataclasses import dataclass
from itertools import combinations
from statistics import NormalDist

EULER_GAMMA = 0.5772156649015329
_N = NormalDist()


@dataclass(frozen=True)
class Split:
    train: list[int]
    test: list[int]


def walk_forward(n: int, train: int, test: int, *, anchored: bool = False) -> list[Split]:
    """Consecutive test blocks of ``test`` samples, each after ``train`` samples of history.

    ``anchored`` keeps the training window starting at 0 (growing); otherwise it rolls.
    """
    if min(n, train, test) <= 0:
        raise ValueError("n, train e test precisam ser positivos")
    splits: list[Split] = []
    start = train
    while start + test <= n:
        first = 0 if anchored else start - train
        splits.append(Split(list(range(first, start)), list(range(start, start + test))))
        start += test
    if not splits:
        raise ValueError("dados insuficientes para uma janela de treino e uma de teste")
    return splits


def _blocks(n: int, k: int) -> list[range]:
    if not 2 <= k <= n:
        raise ValueError("k precisa estar entre 2 e o número de amostras")
    edges = [round(i * n / k) for i in range(k + 1)]
    return [range(edges[i], edges[i + 1]) for i in range(k)]


def _purged_train(n: int, test: Sequence[int], horizon: int, embargo: int) -> list[int]:
    """Indices outside the test set whose label window [i, i + horizon] misses the test
    samples, and that are not within ``embargo`` samples after a test sample."""
    test_set = set(test)
    banned: set[int] = set(test_set)
    for t in test_set:
        banned.update(range(max(0, t - horizon), t))  # labels that run into the test
        banned.update(range(t + 1, min(n, t + 1 + embargo)))  # right after the test
    return [i for i in range(n) if i not in banned]


def purged_kfold(n: int, k: int, *, horizon: int = 0, embargo: int = 0) -> list[Split]:
    """K contiguous test folds; training drops overlapping labels and an embargo."""
    if horizon < 0 or embargo < 0:
        raise ValueError("horizon e embargo não podem ser negativos")
    return [Split(_purged_train(n, list(b), horizon, embargo), list(b)) for b in _blocks(n, k)]


def cpcv_splits(
    n: int, groups: int, test_groups: int, *, horizon: int = 0, embargo: int = 0
) -> list[Split]:
    """Every choice of ``test_groups`` out of ``groups`` blocks as the test set."""
    if not 1 <= test_groups < groups:
        raise ValueError("test_groups precisa estar entre 1 e groups - 1")
    blocks = _blocks(n, groups)
    out: list[Split] = []
    for chosen in combinations(range(groups), test_groups):
        test = [i for g in chosen for i in blocks[g]]
        out.append(Split(_purged_train(n, test, horizon, embargo), test))
    return out


def cpcv_paths(groups: int, test_groups: int) -> int:
    """How many complete out-of-sample paths the CPCV splits form."""
    return math.comb(groups, test_groups) * test_groups // groups


def _sharpe(xs: Sequence[float]) -> float:
    n = len(xs)
    if n < 2:
        return 0.0
    mean = sum(xs) / n
    var = sum((x - mean) ** 2 for x in xs) / (n - 1)
    return mean / math.sqrt(var) if var > 0 else 0.0


@dataclass(frozen=True)
class PboResult:
    pbo: float  # share of splits where the in-sample winner is below the OOS median
    logits: list[float]
    splits: int


def pbo(returns: Sequence[Sequence[float]], partitions: int = 10) -> PboResult:
    """CSCV. ``returns[t][j]`` is the return of configuration ``j`` in period ``t``.

    The periods are cut into ``partitions`` (even) blocks; every half of the blocks is
    in-sample once, the other half out-of-sample.
    """
    if partitions < 2 or partitions % 2:
        raise ValueError("partitions precisa ser par e pelo menos 2")
    t_len = len(returns)
    configs = len(returns[0]) if t_len else 0
    if configs < 2:
        raise ValueError("são precisas pelo menos 2 configurações")
    if t_len < 2 * partitions:
        raise ValueError("poucos períodos para essa quantidade de partes")
    blocks = _blocks(t_len, partitions)
    logits: list[float] = []
    for chosen in combinations(range(partitions), partitions // 2):
        in_rows = [t for g in chosen for t in blocks[g]]
        out_rows = [t for g in range(partitions) if g not in chosen for t in blocks[g]]
        is_sr = [_sharpe([returns[t][j] for t in in_rows]) for j in range(configs)]
        oos_sr = [_sharpe([returns[t][j] for t in out_rows]) for j in range(configs)]
        best = max(range(configs), key=lambda j: is_sr[j])
        below = sum(1 for s in oos_sr if s < oos_sr[best])
        ties = sum(1 for s in oos_sr if s == oos_sr[best]) - 1
        rank = (below + 0.5 * ties + 1) / (configs + 1)  # relative rank in (0, 1)
        logits.append(math.log(rank / (1 - rank)))
    share = sum(1 for x in logits if x <= 0) / len(logits)
    return PboResult(share, logits, len(logits))


def expected_max_sharpe(trials: int, variance: float) -> float:
    """Expected best Sharpe among ``trials`` independent tries with true Sharpe 0."""
    if trials < 1:
        raise ValueError("trials precisa ser pelo menos 1")
    if trials == 1:
        return 0.0
    sd = math.sqrt(variance)
    return sd * (
        (1 - EULER_GAMMA) * _N.inv_cdf(1 - 1 / trials)
        + EULER_GAMMA * _N.inv_cdf(1 - 1 / (trials * math.e))
    )


def probabilistic_sharpe(
    sharpe: float, benchmark: float, n_obs: int, skew: float, kurtosis: float
) -> float:
    """P(true Sharpe > benchmark). Per-period Sharpe; ``kurtosis`` is raw (normal = 3)."""
    if n_obs < 2:
        raise ValueError("são precisas pelo menos 2 observações")
    denom = 1 - skew * sharpe + (kurtosis - 1) / 4 * sharpe**2
    if denom <= 0:
        raise ValueError("assimetria/curtose incompatíveis com esse Sharpe")
    return _N.cdf((sharpe - benchmark) * math.sqrt(n_obs - 1) / math.sqrt(denom))


def deflated_sharpe(
    sharpe: float,
    *,
    trials: int,
    trial_variance: float,
    n_obs: int,
    skew: float = 0.0,
    kurtosis: float = 3.0,
) -> float:
    """Deflated Sharpe ratio: the probabilistic Sharpe against the luck of ``trials``.

    ``sharpe`` and ``trial_variance`` (variance of the Sharpe ratios across the trials)
    are per period, not annualised.
    """
    sr0 = expected_max_sharpe(trials, trial_variance)
    return probabilistic_sharpe(sharpe, sr0, n_obs, skew, kurtosis)


@dataclass(frozen=True)
class BootstrapResult:
    total_returns: list[float]  # sorted
    max_drawdowns: list[float]  # sorted, as positive fractions

    def quantile(self, values: Sequence[float], q: float) -> float:
        idx = min(len(values) - 1, max(0, round(q * (len(values) - 1))))
        return values[idx]


def _max_dd(rets: Sequence[float]) -> float:
    wealth, peak, worst = 1.0, 1.0, 0.0
    for r in rets:
        wealth *= 1 + r
        peak = max(peak, wealth)
        worst = max(worst, 1 - wealth / peak)
    return worst


def block_bootstrap(
    returns: Sequence[float], *, block: int, paths: int = 1000, seed: int = 0
) -> BootstrapResult:
    """Stationary-length paths built from random contiguous blocks (circular)."""
    n = len(returns)
    if n < 2 or not 1 <= block <= n:
        raise ValueError("block precisa estar entre 1 e o número de retornos")
    rng = random.Random(seed)  # noqa: S311 - simulation, not security
    totals: list[float] = []
    dds: list[float] = []
    for _ in range(paths):
        path: list[float] = []
        while len(path) < n:
            start = rng.randrange(n)
            path.extend(returns[(start + i) % n] for i in range(block))
        path = path[:n]
        totals.append(math.prod(1 + r for r in path) - 1)
        dds.append(_max_dd(path))
    return BootstrapResult(sorted(totals), sorted(dds))


@dataclass(frozen=True)
class WalkForwardResult:
    returns: list[float]  # out-of-sample returns, glued together
    choices: list[int]  # configuration chosen for each test block
    splits: list[Split]


def walk_forward_select(
    returns: Sequence[Sequence[float]], *, train: int, test: int
) -> WalkForwardResult:
    """At each step pick the configuration with the best in-sample Sharpe, then keep only
    what it did in the next ``test`` periods. ``returns[t][j]`` as in ``pbo``."""
    splits = walk_forward(len(returns), train, test)
    configs = len(returns[0])
    out: list[float] = []
    choices: list[int] = []
    for s in splits:
        best = max(range(configs), key=lambda j: _sharpe([returns[t][j] for t in s.train]))
        choices.append(best)
        out.extend(returns[t][best] for t in s.test)
    return WalkForwardResult(out, choices, splits)


def moments(xs: Sequence[float]) -> tuple[float, float, float]:
    """Per-period Sharpe, skewness and raw kurtosis (normal = 3)."""
    n = len(xs)
    if n < 3:
        raise ValueError("são precisas pelo menos 3 observações")
    mean = sum(xs) / n
    var = sum((x - mean) ** 2 for x in xs) / n
    if var == 0:
        return 0.0, 0.0, 3.0
    sd = math.sqrt(var)
    skew = sum((x - mean) ** 3 for x in xs) / n / sd**3
    kurt = sum((x - mean) ** 4 for x in xs) / n / var**2
    return _sharpe(xs), skew, kurt
