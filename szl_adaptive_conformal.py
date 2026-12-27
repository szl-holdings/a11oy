#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Adaptive Conformal Inference (ACI) for the Lambda compliance score.

Extends szl_conformal_drift.ConformalDriftMonitor, whose two-sided interval
uses a FIXED miscoverage level alpha = 0.10. Under distribution shift the
exchangeability assumption behind that fixed level fails, so realized
coverage can drift away from 1 - alpha. ACI (Gibbs & Candes, NeurIPS 2021)
replaces the fixed level with an online level alpha_t:

    err_t       = 1 if score_t not in C_t(alpha_t), else 0
    alpha_{t+1} = alpha_t + gamma * (alpha - err_t)

with alpha_1 = alpha. A miss (err_t = 1) lowers alpha_t by gamma (1 - alpha),
which widens the next interval; a hit raises it by gamma * alpha, which
narrows it.

Conventions from the paper (Section 4): the quantile function satisfies
Q(x) = -inf for x < 0 and +inf for x > 1, so
    alpha_t <= 0  ->  C_t is the whole line, hence err_t = 0
    alpha_t >= 1  ->  C_t is empty,          hence err_t = 1
and alpha_t stays in [-gamma, 1 + gamma] almost surely (Lemma 4.1).
Proposition 4.1: for every T,
    | (1/T) sum_{t<=T} err_t - alpha | <= (max(alpha_1, 1 - alpha_1) + gamma) / (T gamma)
with no assumption on the data-generating distribution. This is a long-run
frequency statement, not a per-step coverage guarantee, and it says nothing
about drift cause or safety.

SZL tweaks:
- The interval C_t(alpha_t) is the existing two-sided finite-sample interval
  from szl_conformal_drift.conformal_interval_bounds, evaluated at alpha_t,
  over the same rolling window (50) and the same warmup (fewer than 10
  calibration scores). During warmup no error is scored and alpha_t is not
  updated.
- The realized miscoverage frequency and the Proposition 4.1 bound are
  reported so the long-run statement can be checked, not assumed. The JSON
  report uses null when a positive step size makes the bound overflow.
  Finite interval endpoints preserve the exact values used for scoring.
- Fail-closed inputs: bool, non-numeric, NaN and +/-Inf scores raise
  ValueError before any state changes; gamma must be finite and in (0, 1];
  alpha must be finite and in (0, 1).
- Advisory only. No files, network, clock, or GPU job.

Refs: Gibbs & Candes (2021), "Adaptive Conformal Inference Under
Distribution Shift", NeurIPS 2021, arXiv:2106.00170.
Optional follow-up: Gibbs & Candes (2024), "Conformal Inference for Online
Prediction with Arbitrary Distribution Shifts" (DtACI), JMLR 25(162),
arXiv:2208.08401, which aggregates several gamma experts.
"""
from __future__ import annotations

import math
import sys

from szl_conformal_drift import WINDOW, conformal_interval_bounds

DEFAULT_ALPHA = 0.10
DEFAULT_GAMMA = 0.005  # Gibbs & Candes (2021), Section 2.1 experiments
MIN_CALIBRATION = 10


def _finite_number(value, name):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{name} must be a finite number")
    try:
        value = float(value)
    except OverflowError:
        raise ValueError(f"{name} must be a finite number") from None
    if not math.isfinite(value):
        raise ValueError(f"{name} must be a finite number")
    return value


def aci_step(alpha_t: float, err_t: int, alpha: float, gamma: float) -> float:
    """alpha_{t+1} = alpha_t + gamma * (alpha - err_t)."""
    return alpha_t + gamma * (alpha - err_t)


def long_run_bound(steps: int, alpha_1: float, gamma: float) -> float:
    """Proposition 4.1 bound on |mean err - alpha| after `steps` updates."""
    if steps <= 0:
        return math.inf
    return (max(alpha_1, 1.0 - alpha_1) + gamma) / (steps * gamma)


def _json_bound(value):
    return value if math.isfinite(value) else None


class AdaptiveConformalMonitor:
    """Rolling two-sided conformal interval with the ACI level update."""

    def __init__(self, alpha: float = DEFAULT_ALPHA, gamma: float = DEFAULT_GAMMA,
                 window: int = WINDOW) -> None:
        alpha = _finite_number(alpha, "alpha")
        gamma = _finite_number(gamma, "gamma")
        if not 0.0 < alpha < 1.0:
            raise ValueError("alpha must be in (0, 1)")
        if not 0.0 < gamma <= 1.0:
            raise ValueError("gamma must be in (0, 1]")
        if (isinstance(window, bool) or not isinstance(window, int)
                or not MIN_CALIBRATION <= window <= sys.maxsize):
            raise ValueError(f"window must be an integer in [{MIN_CALIBRATION}, {sys.maxsize}]")
        from collections import deque
        self.alpha = alpha
        self.gamma = gamma
        self.alpha_1 = alpha
        self._alpha_t = alpha
        self._scores: deque[float] = deque(maxlen=window)
        self._steps = 0
        self._errors = 0

    @property
    def alpha_t(self) -> float:
        return self._alpha_t

    def _interval(self, level: float):
        if level <= 0.0:
            return float("-inf"), float("inf"), None, "WHOLE_LINE"
        if level >= 1.0:
            return float("inf"), float("-inf"), None, "EMPTY"
        ordered = sorted(self._scores)
        lo, hi, ranks = conformal_interval_bounds(ordered, level)
        return lo, hi, ranks, "CONFORMAL"

    def update(self, score: float) -> dict:
        score = _finite_number(score, "score")
        alpha_before = self._alpha_t
        if len(self._scores) < MIN_CALIBRATION:
            self._scores.append(score)
            return {
                "score": score,
                "status": "WARMUP",
                "alpha_t": alpha_before,
                "alpha_next": alpha_before,
                "interval": [0.0, 1.0],
                "interval_kind": "WARMUP",
                "conformal_ranks": None,
                "err": None,
                "in_interval": None,
                "steps": self._steps,
                "realized_miscoverage": None,
                "long_run_bound": None,
                "innovation": "ADAPTIVE-CONFORMAL-INFERENCE",
            }
        lo, hi, ranks, kind = self._interval(alpha_before)
        if kind == "EMPTY":
            inside = False
        else:
            inside = lo <= score <= hi
        err = 0 if inside else 1
        self._alpha_t = aci_step(alpha_before, err, self.alpha, self.gamma)
        # Lemma 4.1 guard: clamp only floating-point drift past the proven range.
        self._alpha_t = min(max(self._alpha_t, -self.gamma), 1.0 + self.gamma)
        self._steps += 1
        self._errors += err
        self._scores.append(score)
        realized = self._errors / self._steps
        bound = long_run_bound(self._steps, self.alpha_1, self.gamma)
        return {
            "score": score,
            "status": "OK",
            "alpha_t": alpha_before,
            "alpha_next": self._alpha_t,
            "interval": [_json_bound(lo), _json_bound(hi)] if kind != "EMPTY" else [],
            "interval_kind": kind,
            "conformal_ranks": list(ranks) if ranks is not None else None,
            "err": err,
            "in_interval": inside,
            "steps": self._steps,
            "realized_miscoverage": realized,
            "long_run_bound": bound if math.isfinite(bound) else None,
            "innovation": "ADAPTIVE-CONFORMAL-INFERENCE",
        }
