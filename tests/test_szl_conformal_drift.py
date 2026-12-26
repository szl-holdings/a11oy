# SPDX-License-Identifier: Apache-2.0
"""Finite-sample rank checks for szl_conformal_drift.ConformalDriftMonitor."""
import json
import math
import random

import pytest

import szl_conformal_drift as cd


def _coverage_lower_bound(n: int, alpha: float) -> float:
    """Exact marginal coverage of [s_(a), s_(b)] for continuous exchangeable
    scores: the rank of the new score is uniform on 1..n+1 and it lands inside
    iff a < rank <= b, so coverage = (min(b, n+1) - max(a, 0)) / (n + 1)."""
    a = math.floor((n + 1) * alpha / 2)
    b = math.ceil((n + 1) * (1 - alpha / 2))
    return (min(b, n + 1) - max(a, 0)) / (n + 1)


def _old_coverage(n: int, alpha: float = 0.10) -> float:
    lo_idx = max(0, int(alpha / 2 * n))
    hi_idx = min(n - 1, int((1 - alpha / 2) * n))
    # 0-based indices: lower order statistic is lo_idx+1, upper is hi_idx+1.
    return ((hi_idx + 1) - (lo_idx + 1)) / (n + 1)


@pytest.mark.parametrize("n,expected", [(10, (0, 11)), (20, (1, 20)), (50, (2, 49))])
def test_finite_sample_ranks(n, expected):
    _, _, ranks = cd.conformal_interval_bounds(list(range(n)), 0.10)
    assert ranks == expected


@pytest.mark.parametrize("n", [10, 20, 50])
def test_corrected_coverage_meets_90_percent(n):
    assert _coverage_lower_bound(n, 0.10) >= 0.90


def test_previous_indices_were_below_90_percent():
    assert _old_coverage(10) == pytest.approx(0.8181, abs=1e-4)
    assert _old_coverage(20) == pytest.approx(0.8571, abs=1e-4)
    assert _old_coverage(50) == pytest.approx(0.8824, abs=1e-4)
    for n in (10, 20, 50):
        assert _old_coverage(n) < 0.90


@pytest.mark.parametrize("n", range(1, 201))
@pytest.mark.parametrize("alpha", [0.01, 0.05, 0.10, 0.20])
def test_rank_rule_coverage_bound_all_n(n, alpha):
    assert _coverage_lower_bound(n, alpha) >= 1 - alpha - 1e-12


def test_small_n_is_unbounded_fail_safe():
    lo, hi, ranks = cd.conformal_interval_bounds([float(i) for i in range(10)], 0.10)
    assert ranks == (0, 11)
    assert lo == float("-inf") and hi == float("inf")
    # n=20: a=1 -> minimum, b=20 -> maximum (finite on both sides)
    scores = [i / 100 for i in range(20)]
    lo, hi, ranks = cd.conformal_interval_bounds(scores, 0.10)
    assert (lo, hi) == (scores[0], scores[19])


def test_monitor_reports_null_for_unbounded_side_and_is_strict_json():
    m = cd.ConformalDriftMonitor()
    out = None
    for i in range(10):
        out = m.update(0.5 + i * 0.001)
    out = m.update(0.9)  # window n=10 -> ranks (0, 11) -> unbounded
    assert out["conformal_ranks"] == [0, 11]
    assert out["conformal_interval"] == [None, None]
    assert out["in_interval"] is True
    json.dumps(out, allow_nan=False)


def test_monitor_n50_uses_ranks_2_and_49():
    m = cd.ConformalDriftMonitor()
    scores = [i / 100 for i in range(50)]
    for s in scores:
        m.update(s)
    out = m.update(0.25)
    ordered = sorted(scores)
    assert out["conformal_ranks"] == [2, 49]
    assert out["conformal_interval"] == [round(ordered[1], 4), round(ordered[48], 4)]


def test_score_is_tested_before_it_is_appended():
    m = cd.ConformalDriftMonitor()
    for i in range(50):
        m.update(0.5)
    out = m.update(5.0)
    assert out["in_interval"] is False
    assert len(m._scores) == 50


def test_warmup_unchanged():
    m = cd.ConformalDriftMonitor()
    out = m.update(0.3)
    assert out["conformal_interval"] == [0.0, 1.0]
    assert out["conformal_ranks"] is None
    assert out["in_interval"] is True


def test_empirical_coverage_exchangeable_simulation():
    rng = random.Random(20261226)
    n, trials, hits = 50, 20000, 0
    for _ in range(trials):
        calib = sorted(rng.random() for _ in range(n))
        lo, hi, _ = cd.conformal_interval_bounds(calib, 0.10)
        hits += lo <= rng.random() <= hi
    assert hits / trials >= 0.90
