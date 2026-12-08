"""Validation tools (F2.18) on synthetic data with a known answer."""

import math
import random

import pytest

from crypto_intel.backtest.validation import (
    block_bootstrap,
    cpcv_paths,
    cpcv_splits,
    deflated_sharpe,
    expected_max_sharpe,
    pbo,
    probabilistic_sharpe,
    purged_kfold,
    walk_forward,
)


def rng(seed: int) -> random.Random:
    return random.Random(seed)  # noqa: S311 - test noise, not security


def test_walk_forward_rolls_and_never_looks_ahead() -> None:
    splits = walk_forward(100, train=40, test=20)
    assert [s.test[0] for s in splits] == [40, 60, 80]
    for s in splits:
        assert max(s.train) < min(s.test)
        assert len(s.train) == 40
    anchored = walk_forward(100, train=40, test=20, anchored=True)
    assert [len(s.train) for s in anchored] == [40, 60, 80]
    with pytest.raises(ValueError):
        walk_forward(10, train=8, test=5)


def test_purged_kfold_drops_overlap_and_embargo() -> None:
    splits = purged_kfold(100, 5, horizon=3, embargo=2)
    assert len(splits) == 5
    middle = splits[2]  # test = 40..59
    assert middle.test == list(range(40, 60))
    assert all(i not in middle.train for i in range(37, 62))  # 3 before, 2 after
    assert 36 in middle.train and 62 in middle.train
    plain = purged_kfold(100, 5)
    assert sorted(plain[0].train + plain[0].test) == list(range(100))


def test_cpcv_counts() -> None:
    splits = cpcv_splits(60, groups=6, test_groups=2, horizon=1)
    assert len(splits) == math.comb(6, 2) == 15
    assert cpcv_paths(6, 2) == 5
    for s in splits:
        assert not set(s.train) & set(s.test)
        assert len(s.test) == 20
    covered = [0] * 60
    for s in splits:
        for i in s.test:
            covered[i] += 1
    assert set(covered) == {cpcv_paths(6, 2)}  # every sample is tested once per path


def test_pbo_noise_is_about_half() -> None:
    r = rng(7)
    noise = [[r.gauss(0, 0.01) for _ in range(20)] for _ in range(400)]
    res = pbo(noise, partitions=8)
    assert res.splits == math.comb(8, 4)
    assert 0.3 < res.pbo < 0.7


def test_pbo_real_edge_is_low() -> None:
    r = rng(8)
    data = [[r.gauss(0.004 if j == 0 else 0.0, 0.01) for j in range(20)] for _ in range(400)]
    assert pbo(data, partitions=8).pbo < 0.1


def test_expected_max_sharpe_grows_with_trials() -> None:
    assert expected_max_sharpe(1, 1.0) == 0.0
    values = [expected_max_sharpe(n, 1.0) for n in (10, 100, 1000)]
    assert values == sorted(values)
    # Bailey & López de Prado (2014): about 3.26 for 1,000 trials with unit variance
    assert values[2] == pytest.approx(3.26, abs=0.01)


def test_probabilistic_sharpe_known_values() -> None:
    assert probabilistic_sharpe(0.0, 0.0, 100, 0.0, 3.0) == pytest.approx(0.5)
    # SR 0.1 per period, 101 obs, normal: z = 0.1 * 10 / sqrt(1 + 0.005) ~ 0.9975
    assert probabilistic_sharpe(0.1, 0.0, 101, 0.0, 3.0) == pytest.approx(0.8407, abs=1e-3)
    # fat tails and negative skew make the same Sharpe less convincing
    assert probabilistic_sharpe(0.1, 0.0, 101, -1.0, 10.0) < 0.8407


def test_deflated_sharpe_penalises_many_trials() -> None:
    one = deflated_sharpe(0.1, trials=1, trial_variance=0.002, n_obs=1000)
    many = deflated_sharpe(0.1, trials=100, trial_variance=0.002, n_obs=1000)
    assert one > 0.99
    assert many < one
    weak = deflated_sharpe(0.03, trials=100, trial_variance=0.002, n_obs=1000)
    assert weak < 0.5


def test_block_bootstrap_is_reproducible_and_centred() -> None:
    r = rng(9)
    rets = [r.gauss(0.001, 0.02) for _ in range(500)]
    a = block_bootstrap(rets, block=10, paths=300, seed=1)
    b = block_bootstrap(rets, block=10, paths=300, seed=1)
    assert a == b
    actual = math.prod(1 + x for x in rets) - 1
    lo, hi = a.quantile(a.total_returns, 0.05), a.quantile(a.total_returns, 0.95)
    assert lo < actual < hi
    assert all(0 <= d < 1 for d in a.max_drawdowns)
    with pytest.raises(ValueError):
        block_bootstrap(rets, block=0)
