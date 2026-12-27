"""Adaptive Conformal Inference checks for szl_adaptive_conformal."""
import json
import math
import random

import pytest

import szl_adaptive_conformal as ac


def _warm(monitor, scores):
    for s in scores:
        monitor.update(s)


def test_aci_update_closed_form():
    assert ac.aci_step(0.1, 1, 0.1, 0.05) == pytest.approx(0.055)
    assert ac.aci_step(0.1, 0, 0.1, 0.05) == pytest.approx(0.105)


def test_trajectory_matches_hand_computation():
    m = ac.AdaptiveConformalMonitor(alpha=0.1, gamma=0.05)
    _warm(m, [0.5] * 50)  # calibration interval is the point {0.5}
    m._alpha_t = 0.1  # scoring starts from alpha_1 after the fill
    expected = [0.055, 0.010, 0.015, 0.020, 0.025]
    errs = []
    for score, exp in zip([0.9, 1.9, 0.5, 0.5, 0.5], expected):  # each miss exceeds the window max
        out = m.update(score)
        errs.append(out["err"])
        assert out["alpha_next"] == pytest.approx(exp, abs=1e-12)
    assert errs == [1, 1, 0, 0, 0]


def test_alpha_leq_zero_gives_whole_line_and_alpha_geq_one_gives_empty():
    m = ac.AdaptiveConformalMonitor(alpha=0.1, gamma=0.05)
    _warm(m, [0.5] * 50)
    m._alpha_t = 0.0
    out = m.update(99.0)
    assert out["interval_kind"] == "WHOLE_LINE"
    assert out["err"] == 0
    assert out["interval"] == [None, None]
    m._alpha_t = 1.0
    out = m.update(0.5)
    assert out["interval_kind"] == "EMPTY"
    assert out["interval"] == []
    assert out["err"] == 1
    assert out["in_interval"] is False


def test_lemma_range_under_adversarial_stream():
    rng = random.Random(7)
    for gamma in (0.005, 0.05, 0.3, 1.0):
        m = ac.AdaptiveConformalMonitor(alpha=0.1, gamma=gamma)
        _warm(m, [rng.random() for _ in range(50)])
        for t in range(1500):
            m.update(rng.gauss(0 if t < 700 else 5, 1))
            assert -gamma - 1e-12 <= m.alpha_t <= 1 + gamma + 1e-12


def test_long_run_miscoverage_obeys_proposition_bound_under_shift():
    rng = random.Random(11)
    gamma = 0.02
    m = ac.AdaptiveConformalMonitor(alpha=0.1, gamma=gamma)
    errs = []
    for t in range(3000):
        out = m.update(rng.gauss(0 if t < 1500 else 4, 1))
        if out["err"] is not None:
            errs.append(out["err"])
    T = len(errs)
    bound = ac.long_run_bound(T, 0.1, gamma)
    assert abs(sum(errs) / T - 0.1) <= bound
    assert out["long_run_bound"] == pytest.approx(bound)
    assert out["realized_miscoverage"] == pytest.approx(sum(errs) / T)


def test_proposition_bound_formula():
    assert ac.long_run_bound(100, 0.1, 0.005) == pytest.approx((0.9 + 0.005) / (100 * 0.005))
    assert ac.long_run_bound(0, 0.1, 0.005) == math.inf


def test_warmup_does_not_score_or_update():
    m = ac.AdaptiveConformalMonitor()
    for _ in range(10):
        out = m.update(0.3)
        assert out["status"] == "WARMUP"
        assert out["err"] is None
        assert m.alpha_t == 0.10
    out = m.update(0.3)
    assert out["status"] == "OK"
    assert out["steps"] == 1


def test_score_is_tested_before_append():
    m = ac.AdaptiveConformalMonitor(alpha=0.1, gamma=0.05)
    _warm(m, [i / 100 for i in range(50)])
    m._alpha_t = 0.1
    before = sorted(m._scores)
    out = m.update(10.0)
    assert out["err"] == 1
    assert 10.0 not in before


@pytest.mark.parametrize("bad", [float("nan"), float("inf"), float("-inf"), True, "0.5", None])
def test_invalid_scores_rejected_without_state_change(bad):
    m = ac.AdaptiveConformalMonitor()
    _warm(m, [0.5] * 20)
    snapshot = (list(m._scores), m.alpha_t)
    with pytest.raises(ValueError):
        m.update(bad)
    assert (list(m._scores), m.alpha_t) == snapshot


@pytest.mark.parametrize("alpha,gamma", [(0, 0.01), (1, 0.01), (float("nan"), 0.01),
                                         (0.1, 0), (0.1, 1.5), (0.1, float("inf")),
                                         (True, 0.01), (0.1, False)])
def test_invalid_parameters_rejected(alpha, gamma):
    with pytest.raises(ValueError):
        ac.AdaptiveConformalMonitor(alpha=alpha, gamma=gamma)


def test_outputs_are_strict_json():
    m = ac.AdaptiveConformalMonitor()
    for i in range(60):
        out = m.update(0.5 + (i % 7) * 0.01)
        json.dumps(out, allow_nan=False)


def test_overflowing_bound_remains_strict_json_after_warmup():
    for gamma in (1e-320, math.ulp(0.0)):
        m = ac.AdaptiveConformalMonitor(gamma=gamma)
        _warm(m, [0.5] * ac.MIN_CALIBRATION)
        report = m.update(0.5)
        assert report["steps"] == 1
        assert report["err"] == 0
        assert report["long_run_bound"] is None
        json.dumps(report, allow_nan=False)


def test_existing_fixed_alpha_monitor_unchanged():
    import szl_conformal_drift as cd
    m = cd.ConformalDriftMonitor()
    for i in range(50):
        m.update(i / 100)
    out = m.update(0.25)
    assert out["conformal_ranks"] == [2, 49]


def test_reported_interval_reproduces_hit_and_miss_without_rounding():
    m = ac.AdaptiveConformalMonitor(alpha=0.2)
    _warm(m, [0.50004] * ac.MIN_CALIBRATION)
    for score, expected in ((0.50004, True), (0.5, False)):
        out = m.update(score)
        lo, hi = out["interval"]
        assert (lo <= score <= hi) == out["in_interval"] == expected
        assert out["err"] == int(not expected)


@pytest.mark.parametrize("field", ["alpha", "gamma", "window"])
def test_unrepresentable_parameters_raise_value_error(field):
    with pytest.raises(ValueError, match=field):
        ac.AdaptiveConformalMonitor(**{field: 10**400})


def test_unrepresentable_score_is_rejected_before_mutating_any_counter():
    m = ac.AdaptiveConformalMonitor()
    _warm(m, [0.5] * 20)
    before = list(m._scores), m.alpha_t, m._steps, m._errors
    with pytest.raises(ValueError, match="score"):
        m.update(10**400)
    assert (list(m._scores), m.alpha_t, m._steps, m._errors) == before
