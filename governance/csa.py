"""Additive, deterministic conformal safety gate; no runtime wiring.

The coverage argument assumes exchangeable calibration and evaluation scores.
It is marginal, not conditional. Invalid inputs and failed receipts escalate.
"""

import hashlib
import json
import math
from dataclasses import dataclass
from typing import Dict, Iterable, Mapping, Optional, Sequence, Tuple

try:
    from governance.receipt_gate import verify_chain
except ModuleNotFoundError:  # Flat staging layout; the PR uses the package import.
    from governance_receipt_gate import verify_chain


def _canonical(value: object) -> bytes:
    return json.dumps(
        value, sort_keys=True, separators=(",", ":"),
        ensure_ascii=True, allow_nan=False,
    ).encode("utf-8")


def _is_digest(value: object) -> bool:
    return (
        isinstance(value, str) and len(value) == 64
        and all(char in "0123456789abcdef" for char in value)
    )


def calibration_digest(scores: Iterable[float]) -> str:
    """Return the SHA-256 binding for the ordered calibration record."""
    values = list(scores)
    if any(
        isinstance(score, bool) or not isinstance(score, (int, float))
        or not math.isfinite(score) for score in values
    ):
        raise ValueError("calibration scores must be finite numbers")
    return hashlib.sha256(_canonical(values)).hexdigest()


@dataclass(frozen=True)
class Calibration:
    scores: Tuple[float, ...]
    expected_digest: str


class ConformalRegistry:
    """Module registry using a Bonferroni split of the total alpha."""

    def __init__(self, alpha: float):
        self.alpha = alpha
        self._modules: Dict[str, Calibration] = {}

    @property
    def module_names(self) -> Tuple[str, ...]:
        return tuple(self._modules)

    def add(
        self, name: str, scores: Optional[Iterable[float]] = None,
        expected_digest: str = "",
    ) -> None:
        """Add data without trusting it; validation happens at every gate use."""
        if not isinstance(name, str) or not name.strip() or name in self._modules:
            raise ValueError("module name must be non-empty and unique")
        self._modules[name] = Calibration(tuple(scores or ()), expected_digest)

    def _validate(self) -> None:
        if (
            isinstance(self.alpha, bool)
            or not isinstance(self.alpha, (int, float))
            or not math.isfinite(self.alpha) or not 0 < self.alpha < 1
        ):
            raise ValueError("invalid_alpha")
        if not self._modules:
            raise ValueError("empty_registry")
        for name, module in self._modules.items():
            if not module.scores:
                raise ValueError("empty_calibration:" + name)
            if not _is_digest(module.expected_digest):
                raise ValueError("missing_calibration_digest:" + name)
            actual = calibration_digest(module.scores)
            if actual != module.expected_digest:
                raise ValueError("stale_calibration:" + name)

    def combined_calibration_digest(self) -> str:
        """Bind both each module's data and its association with its name."""
        self._validate()
        records = {
            name: {
                "scores": list(module.scores),
                "digest": calibration_digest(module.scores),
            }
            for name, module in self._modules.items()
        }
        return hashlib.sha256(_canonical(records)).hexdigest()

    def quantile(self, name: str) -> float:
        """k-th order statistic, k=ceil((n+1)(1-alpha/M)); clamp at infinity."""
        self._validate()
        scores = sorted(self._modules[name].scores)
        n = len(scores)
        k = math.ceil((n + 1) * (1 - self.alpha / len(self._modules)))
        return math.inf if k == n + 1 else scores[k - 1]

    def emit(
        self, x: object, scores: Mapping[str, float],
        receipts: Optional[Sequence[Mapping[str, object]]] = None,
    ) -> Mapping[str, object]:
        """Emit x using caller-supplied s_m(x), or escalate; never bypass."""
        return self.gate(x, scores, receipts)

    def gate(
        self, x: object,
        scores: Mapping[str, float],
        receipts: Optional[Sequence[Mapping[str, object]]] = None,
    ) -> Mapping[str, object]:
        """Emit only if every score and receipt passes; never return a bypass."""
        try:
            digest = self.combined_calibration_digest()
            quantiles = {name: self.quantile(name) for name in self._modules}
            if not isinstance(scores, Mapping) or set(scores) != set(self._modules):
                raise ValueError("module_scores_mismatch")
            if receipts is None or not verify_chain(
                receipts, expected_calibration_digest=digest,
            ).get("valid", False):
                raise ValueError("receipt_verification_failed")
            for name, score in scores.items():
                if (
                    isinstance(score, bool)
                    or not isinstance(score, (int, float))
                    or not math.isfinite(score)
                ):
                    raise ValueError("invalid_score:" + name)
                if float(score) > quantiles[name]:
                    raise ValueError("score_above_quantile:" + name)
            return {"decision": "emit", "value": x, "receipt_verified": True}
        except (TypeError, ValueError, KeyError, OverflowError) as error:
            return {
                "decision": "escalate",
                "reason": str(error),
                "receipt_verified": False,
            }
