# SPDX-License-Identifier: Apache-2.0
# © 2026 Lutar, Stephen P. — SZL Holdings · ORCID 0009-0001-0110-4173
"""
szl_conformal_drift.py — CONFORMAL-DRIFT: Distribution-Free Compliance Drift Detection
Doctrine: v11 LOCKED | Lambda = Conjecture 1 | SLSA L1 honest
Innovation: CONFORMAL-DRIFT (Round 2, Lane Leader Scrape agent)
Bridge: Conformal Prediction (Angelopoulos-Bates 2022) x Doctrine Compliance Monitoring

Key property: for a fixed calibration window that is exchangeable with the next
score, the two-sided split-conformal interval C_t built from the finite-sample
ranks a = floor((n+1) * alpha/2) and b = ceil((n+1) * (1 - alpha/2)) satisfies
P(s_{t+1} in C_t) >= 1 - alpha (marginal coverage; Angelopoulos & Bates 2022).
The claim is narrowed to that fixed exchangeable calibration: it is NOT a
per-step guarantee under rolling adaptive monitoring or distribution shift, and
it says nothing about drift cause or safety. Rank 0 maps to -inf and rank n+1
maps to +inf (interval unbounded on that side, reported as null in JSON).
Refs: arXiv:2107.07511 (Angelopoulos & Bates 2022)

DCO: Signed-off-by: Yachay <yachay@szlholdings.ai>
Co-Authored-By: Perplexity Computer Agent <agent@perplexity.ai>
"""
from __future__ import annotations
import json
import math
from collections import deque
from typing import Optional

WINDOW = 50  # calibration window (rolling)

def conformal_interval_bounds(sorted_scores: list, alpha: float) -> tuple:
    """Two-sided split-conformal bounds from ascending calibration scores.

    Uses the finite-sample ranks a = floor((n+1) * alpha/2) and
    b = ceil((n+1) * (1 - alpha/2)), 1-based. Returns (lo, hi, (a, b)).
    Rank a < 1 maps lo to -inf; rank b > n maps hi to +inf. The marginal
    coverage of [s_(a), s_(b)] is at least 1 - alpha when the calibration
    scores and the tested score are exchangeable.
    """
    n = len(sorted_scores)
    if n == 0:
        return float("-inf"), float("inf"), (0, 1)
    a = math.floor((n + 1) * alpha / 2)
    b = math.ceil((n + 1) * (1 - alpha / 2))
    lo = float("-inf") if a < 1 else (float("inf") if a > n else sorted_scores[a - 1])
    hi = float("inf") if b > n else (float("-inf") if b < 1 else sorted_scores[b - 1])
    return lo, hi, (a, b)


def _json_bound(value: float):
    """Round finite bounds; emit null for an unbounded (-inf/+inf) side."""
    if math.isinf(value):
        return None
    return round(value, 4)


class ConformalDriftMonitor:
    """
    Maintains a rolling conformal prediction interval for the Λ compliance score.
    If s_{t+1} falls outside the interval for CONSECUTIVE_MISS steps, emits DRIFT alert.
    Coverage guarantee: P(s_{t+1} in C_t) >= 1 - alpha, marginal, only while the
    calibration window is exchangeable with the tested score (Vovk 2005).
    Not guaranteed per step under rolling windows with drift.
    """
    ALPHA: float = 0.10          # 90% coverage
    CONSECUTIVE_MISS: int = 3    # alert after 3 misses

    def __init__(self) -> None:
        self._scores: deque[float] = deque(maxlen=WINDOW)
        self._misses: int = 0

    def update(self, score: float) -> dict:
        """Ingest a new Lambda score; return conformal interval + drift status."""
        ranks = None
        if len(self._scores) >= 10:
            sorted_scores = sorted(self._scores)
            lo, hi, ranks = conformal_interval_bounds(sorted_scores, self.ALPHA)
            in_interval = lo <= score <= hi
        else:
            lo, hi, in_interval = 0.0, 1.0, True

        self._misses = 0 if in_interval else self._misses + 1
        self._scores.append(score)
        return {
            "score": score,
            "conformal_interval": [_json_bound(lo), _json_bound(hi)],
            "conformal_ranks": list(ranks) if ranks is not None else None,
            "in_interval": in_interval,
            "consecutive_misses": self._misses,
            "drift_alert": self._misses >= self.CONSECUTIVE_MISS,
            "coverage_guarantee": f">= {1 - self.ALPHA:.0%}",
            "innovation": "CONFORMAL-DRIFT",
            "round": 2,
        }

    def to_json(self) -> str:
        return json.dumps({"window_size": len(self._scores), "alpha": self.ALPHA})


# Singleton for use in serve.py / szl_lambda_tripwire.py
_monitor = ConformalDriftMonitor()

def conformal_drift_update(lambda_score: float) -> dict:
    """Public API: feed Lambda score, get conformal drift analysis."""
    return _monitor.update(lambda_score)
