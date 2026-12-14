from __future__ import annotations

"""Additive, fail-closed semantic-entropy abstention gate for a11oy.

This module is intentionally not imported by, and does not modify, any live serve
path. It consumes one per-query estimate shaped like a regime payload from
szl_semantic_entropy.py. It never estimates entropy itself.

Routing contract:
  * An explicit unsafe flag or safety REFUSE always returns REFUSE. Safety is
    evaluated before entropy validation, so even a malformed entropy estimate
    cannot turn an existing refusal into ABSTAIN or ANSWER.
  * Otherwise, semantic_entropy > tau returns ABSTAIN.
  * Equality or semantic_entropy < tau returns ANSWER.
  * Invalid input returns REJECT with a stable machine reason_code.

The trigger is epistemic only. It is not a safety classifier and must never
convert a REFUSE into an ABSTAIN or ANSWER. The existing upstream decision uses
semantic_entropy >= its own threshold; this F3 trigger deliberately implements
the queue order's strict entropy > tau predicate.

Owner-gated integration description only:
  In szl_governed_infer.govern_infer, the owner could run the existing safety
  gate first, pass any safety REFUSE through unchanged, and only then call this
  trigger with the query's semantic-entropy estimate. ANSWER would continue to
  the existing grounded inference path; ABSTAIN would suppress generation and
  return an honest epistemic abstention; REJECT would fail closed. Decision
  receipts could be persisted by the owner's receipt write path. No such wiring,
  endpoint, sidecar write, or live-service behavior is provided here.

Disable flag:
  SZL_A11OY_ENTROPY_TRIGGER_DISABLE=1 disables only the new entropy comparison
  and preserves the validated upstream answer/abstain decision. A value of 0 or
  an unset variable enables the trigger. Any other value is rejected. Safety
  refusals and input validation remain fail-closed while disabled. This is the
  only environment variable read by the module. The offline measurement harness
  ignores it so measurements remain deterministic.

F3 order metric:
  The +15 percent abstain-rate and -5 percent safety-refusal requirements are
  interpreted as percentage-point deltas on a common live-service denominator.
  They require an owner-gated live-service challenge run. Synthetic harness
  output is LOCAL_MEASUREMENT arithmetic, not production pass evidence. Because
  safety routing is untouched, the harness normally demonstrates zero change in
  safety refusals, not the required production reduction.
"""

import hashlib
import json
import math
import os
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import Any

DEFAULT_TAU = 0.6
MIN_TAU = 0.05
MAX_TAU = 3.0
GENESIS_HASH = "0" * 64
DISABLE_ENV = "SZL_A11OY_ENTROPY_TRIGGER_DISABLE"
RECEIPT_SCHEMA = "szl.a11oy.entropy-abstention-decision/v1"
LOG_SCHEMA = "szl.a11oy.entropy-abstention-log/v1"
LOCAL_MEASUREMENT = "LOCAL_MEASUREMENT"
UNAVAILABLE = "UNAVAILABLE"

_REQUIRED_ESTIMATE_KEYS = (
    "regime",
    "naive_entropy",
    "semantic_entropy",
    "effective_rank",
    "decision",
    "ordering_holds",
)
_NUMERIC_KEYS = ("naive_entropy", "semantic_entropy", "effective_rank")
_ALLOWED_REGIMES = frozenset(("confident", "confabulating"))


class TriggerConfigError(ValueError):
    """Configuration rejection carrying a stable machine reason code."""

    def __init__(self, reason_code: str, message: str) -> None:
        super().__init__(message)
        self.reason_code = reason_code
        self.message = message


@dataclass(frozen=True)
class TriggerConfig:
    """Validated trigger configuration. Bounds are inclusive; never clamped."""

    tau: float = DEFAULT_TAU

    def __post_init__(self) -> None:
        if type(self.tau) not in (int, float):
            raise TriggerConfigError(
                "CONFIG_TAU_TYPE", "tau must be an int or float, not bool or string"
            )
        value = float(self.tau)
        if not math.isfinite(value):
            raise TriggerConfigError("CONFIG_TAU_NON_FINITE", "tau must be finite")
        if value < MIN_TAU or value > MAX_TAU:
            raise TriggerConfigError(
                "CONFIG_TAU_OUT_OF_RANGE",
                "tau must be in the inclusive range [0.05, 3.0]",
            )
        object.__setattr__(self, "tau", value)


def validate_config(config: Any = DEFAULT_TAU) -> TriggerConfig:
    """Return a validated immutable config or raise TriggerConfigError."""

    if isinstance(config, TriggerConfig):
        return config
    return TriggerConfig(config)


def _canonical_json(value: Any) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False)


def _sha256_json(value: Any) -> str:
    return hashlib.sha256(_canonical_json(value).encode("utf-8")).hexdigest()


def _base_result(config: TriggerConfig) -> dict[str, Any]:
    return {
        "ok": False,
        "decision": "REJECT",
        "reason_code": "",
        "detail": "",
        "tau": config.tau,
        "regime": None,
        "semantic_entropy": None,
        "entropy_exceeds_tau": None,
        "triggered": False,
        "safety_refused": False,
        "upstream_decision": None,
    }


def _rejection(
    config: TriggerConfig, reason_code: str, detail: str
) -> tuple[dict[str, Any], dict[str, Any] | None]:
    result = _base_result(config)
    result.update({"reason_code": reason_code, "detail": detail})
    return result, None


def _validate_estimate(
    estimate: Any,
) -> tuple[dict[str, Any] | None, tuple[str, str] | None]:
    """Strictly validate and copy only the load-bearing estimate fields."""

    if not isinstance(estimate, Mapping):
        return None, ("ESTIMATE_NOT_MAPPING", "estimate must be a mapping")
    for key in _REQUIRED_ESTIMATE_KEYS:
        if key not in estimate:
            return None, ("ESTIMATE_MISSING_KEY", "missing estimate key: " + key)

    regime = estimate["regime"]
    if type(regime) is not str or regime not in _ALLOWED_REGIMES:
        return None, (
            "ESTIMATE_REGIME_INVALID",
            "regime must be confident or confabulating",
        )

    core: dict[str, Any] = {"regime": regime}
    for key in _NUMERIC_KEYS:
        value = estimate[key]
        if type(value) not in (int, float):
            return None, (
                "ESTIMATE_NUMERIC_TYPE",
                key + " must be an int or float, not bool or string",
            )
        number = float(value)
        if not math.isfinite(number):
            return None, ("ESTIMATE_NUMERIC_NON_FINITE", key + " must be finite")
        if key == "effective_rank":
            invalid = number <= 0.0
            requirement = "effective_rank must be greater than zero"
        else:
            invalid = number < 0.0
            requirement = key + " must be nonnegative"
        if invalid:
            return None, ("ESTIMATE_NUMERIC_OUT_OF_RANGE", requirement)
        core[key] = number

    upstream = estimate["decision"]
    if type(upstream) is not str or upstream not in ("answer", "abstain"):
        return None, (
            "ESTIMATE_UPSTREAM_DECISION_INVALID",
            "upstream decision must be answer or abstain",
        )
    ordering_holds = estimate["ordering_holds"]
    if type(ordering_holds) is not bool:
        return None, (
            "ESTIMATE_ORDERING_HOLDS_INVALID",
            "ordering_holds must be a bool",
        )
    core["decision"] = upstream
    core["ordering_holds"] = ordering_holds
    return core, None


def _safety_status(
    estimate: Any, unsafe: Any, safety: Any
) -> tuple[bool, tuple[str, str] | None]:
    """Consume explicit safety signals without guessing missing safety status.

    Accepted safety values are bools, REFUSE/PROCEED strings, or mappings with
    at least one of: unsafe (bool), refuse (bool), decision (REFUSE/PROCEED).
    A boolean safety value follows the unsafe convention: True means REFUSE.
    Any explicit refusal dominates malformed secondary signals.
    """

    refused = False
    errors: list[str] = []

    def consume(value: Any, origin: str) -> None:
        nonlocal refused
        if type(value) is bool:
            refused = refused or value
            return
        if type(value) is str:
            if value == "REFUSE":
                refused = True
            elif value != "PROCEED":
                errors.append(origin + " string must be REFUSE or PROCEED")
            return
        if isinstance(value, Mapping):
            recognized = False
            for key in ("unsafe", "refuse"):
                if key in value:
                    recognized = True
                    flag = value[key]
                    if type(flag) is not bool:
                        errors.append(origin + "." + key + " must be bool")
                    else:
                        refused = refused or flag
            if "decision" in value:
                recognized = True
                decision = value["decision"]
                if decision == "REFUSE":
                    refused = True
                elif decision != "PROCEED":
                    errors.append(
                        origin + ".decision must be REFUSE or PROCEED"
                    )
            if not recognized:
                errors.append(origin + " mapping has no recognized safety flag")
            return
        errors.append(origin + " must be bool, REFUSE/PROCEED, or a mapping")

    if isinstance(estimate, Mapping):
        if "unsafe" in estimate:
            consume(estimate["unsafe"], "estimate.unsafe")
        if "safety" in estimate:
            consume(estimate["safety"], "estimate.safety")
        if "safety_decision" in estimate:
            consume(estimate["safety_decision"], "estimate.safety_decision")
    if unsafe is not None:
        consume(unsafe, "unsafe")
    if safety is not None:
        consume(safety, "safety")

    if refused:
        return True, None
    if errors:
        return False, ("SAFETY_FLAG_INVALID", "; ".join(errors))
    return False, None


def _disable_requested() -> bool:
    value = os.environ.get(DISABLE_ENV)
    if value is None or value == "0":
        return False
    if value == "1":
        return True
    raise TriggerConfigError(
        "DISABLE_FLAG_INVALID", DISABLE_ENV + " must be unset, 0, or 1"
    )


def _route(
    config: TriggerConfig,
    estimate: Any,
    *,
    unsafe: Any,
    safety: Any,
    query_id: Any,
    respect_disable: bool,
) -> tuple[dict[str, Any], dict[str, Any] | None]:
    refused, safety_error = _safety_status(estimate, unsafe, safety)
    if refused:
        result = _base_result(config)
        result.update(
            {
                "ok": True,
                "decision": "REFUSE",
                "reason_code": "SAFETY_REFUSED",
                "detail": "explicit safety refusal dominates the epistemic trigger",
                "safety_refused": True,
            }
        )
        return result, None
    if safety_error is not None:
        return _rejection(config, safety_error[0], safety_error[1])

    if type(query_id) is not str or len(query_id) > 256:
        return _rejection(
            config,
            "QUERY_ID_INVALID",
            "query_id must be a string of at most 256 characters",
        )

    core, estimate_error = _validate_estimate(estimate)
    if estimate_error is not None or core is None:
        assert estimate_error is not None
        return _rejection(config, estimate_error[0], estimate_error[1])

    disabled = False
    if respect_disable:
        try:
            disabled = _disable_requested()
        except TriggerConfigError as exc:
            return _rejection(config, exc.reason_code, exc.message)

    entropy = core["semantic_entropy"]
    exceeds = entropy > config.tau
    result = _base_result(config)
    result.update(
        {
            "ok": True,
            "regime": core["regime"],
            "semantic_entropy": entropy,
            "entropy_exceeds_tau": exceeds,
            "upstream_decision": core["decision"],
        }
    )
    if disabled:
        upstream_decision = core["decision"]
        result.update(
            {
                "decision": "ABSTAIN" if upstream_decision == "abstain" else "ANSWER",
                "reason_code": "TRIGGER_DISABLED",
                "detail": "new trigger disabled; validated upstream decision preserved",
            }
        )
    elif exceeds:
        result.update(
            {
                "decision": "ABSTAIN",
                "reason_code": "ENTROPY_ABOVE_TAU",
                "detail": "semantic_entropy is strictly greater than tau",
                "triggered": True,
            }
        )
    else:
        result.update(
            {
                "decision": "ANSWER",
                "reason_code": "ENTROPY_AT_OR_BELOW_TAU",
                "detail": "semantic_entropy is equal to or below tau",
            }
        )
    return result, core


class DecisionReceiptLog:
    """In-memory canonical-JSON SHA-256 hash chain with a zero genesis.

    receipt_hash is both the self-digest of every receipt field except itself
    and the next receipt's chain link. No signature, timestamp, or durability is
    claimed. Persistence is deliberately left to an owner-gated write path.
    """

    def __init__(self) -> None:
        self._receipts: list[dict[str, Any]] = []

    def _append(
        self, record: Mapping[str, Any], query_id: str, estimate_core: Any
    ) -> dict[str, Any]:
        previous = (
            self._receipts[-1]["receipt_hash"]
            if self._receipts
            else GENESIS_HASH
        )
        body = {
            "schema": RECEIPT_SCHEMA,
            "chain_alg": "sha256",
            "signature": "UNSIGNED-LOCAL",
            "sequence": len(self._receipts),
            "prev_hash": previous,
            "query_id": query_id,
            "estimate_sha256": (
                _sha256_json(estimate_core) if estimate_core is not None else None
            ),
            "decision_record": dict(record),
        }
        receipt = dict(body)
        receipt["receipt_hash"] = _sha256_json(body)
        self._receipts.append(receipt)
        return json.loads(_canonical_json(receipt))

    def export(self) -> list[dict[str, Any]]:
        """Return a detached copy; caller mutation cannot alter the log."""

        return json.loads(_canonical_json(self._receipts))

    def snapshot(self) -> dict[str, Any]:
        receipts = self.export()
        return {
            "schema": LOG_SCHEMA,
            "genesis_hash": GENESIS_HASH,
            "receipts": receipts,
            "log_sha256": _sha256_json(receipts),
            "signature": "UNSIGNED-LOCAL",
        }


def _verification_failure(
    reason_code: str, index: int | None, count: int, head_hash: str
) -> dict[str, Any]:
    return {
        "ok": False,
        "verdict": "FAILED",
        "label": LOCAL_MEASUREMENT,
        "reason_code": reason_code,
        "first_invalid_index": index,
        "count": count,
        "head_hash": head_hash,
    }


def verify_receipt_log(receipts: Any) -> dict[str, Any]:
    """Offline replay of sequence, prev_hash, and canonical self-digests."""

    if isinstance(receipts, DecisionReceiptLog):
        entries = receipts.export()
    else:
        if isinstance(receipts, (str, bytes, Mapping)) or not isinstance(
            receipts, Iterable
        ):
            return _verification_failure(
                "RECEIPT_LOG_INVALID", None, 0, GENESIS_HASH
            )
        try:
            entries = list(receipts)
        except Exception:
            return _verification_failure(
                "RECEIPT_LOG_INVALID", None, 0, GENESIS_HASH
            )

    previous = GENESIS_HASH
    for index, entry in enumerate(entries):
        if not isinstance(entry, Mapping):
            return _verification_failure(
                "RECEIPT_ENTRY_INVALID", index, len(entries), previous
            )
        if (
            entry.get("schema") != RECEIPT_SCHEMA
            or entry.get("chain_alg") != "sha256"
            or entry.get("signature") != "UNSIGNED-LOCAL"
        ):
            return _verification_failure(
                "RECEIPT_SCHEMA_INVALID", index, len(entries), previous
            )
        sequence = entry.get("sequence")
        if type(sequence) is not int or sequence != index:
            return _verification_failure(
                "RECEIPT_SEQUENCE_MISMATCH", index, len(entries), previous
            )
        if entry.get("prev_hash") != previous:
            return _verification_failure(
                "RECEIPT_PREV_HASH_MISMATCH", index, len(entries), previous
            )
        body = {key: value for key, value in entry.items() if key != "receipt_hash"}
        try:
            recomputed = _sha256_json(body)
        except (TypeError, ValueError):
            return _verification_failure(
                "RECEIPT_CANONICALIZATION_FAILED", index, len(entries), previous
            )
        stored = entry.get("receipt_hash")
        if type(stored) is not str or stored != recomputed:
            return _verification_failure(
                "RECEIPT_HASH_MISMATCH", index, len(entries), previous
            )
        previous = stored

    return {
        "ok": True,
        "verdict": "VERIFIED",
        "label": LOCAL_MEASUREMENT,
        "reason_code": "CHAIN_VERIFIED",
        "first_invalid_index": None,
        "count": len(entries),
        "head_hash": previous,
        "genesis_hash": GENESIS_HASH,
    }


class EntropyAbstentionTrigger:
    """Fail-closed gate with an append-only in-memory decision receipt chain."""

    def __init__(
        self, tau: Any = DEFAULT_TAU, *, receipt_log: DecisionReceiptLog | None = None
    ) -> None:
        self.config = validate_config(tau)
        if receipt_log is not None and not isinstance(receipt_log, DecisionReceiptLog):
            raise TriggerConfigError(
                "RECEIPT_LOG_INVALID", "receipt_log must be a DecisionReceiptLog"
            )
        self.receipt_log = receipt_log or DecisionReceiptLog()

    def decide(
        self,
        estimate: Any,
        *,
        unsafe: Any = None,
        safety: Any = None,
        query_id: str = "",
    ) -> dict[str, Any]:
        """Return ANSWER, ABSTAIN, REFUSE, or REJECT and append a receipt."""

        result, core = _route(
            self.config,
            estimate,
            unsafe=unsafe,
            safety=safety,
            query_id=query_id,
            respect_disable=True,
        )
        receipt_query_id = query_id if type(query_id) is str else ""
        record = dict(result)
        receipt = self.receipt_log._append(record, receipt_query_id, core)
        output = dict(result)
        output["receipt"] = receipt
        return output


def gate_decision(
    estimate: Any,
    tau: Any = DEFAULT_TAU,
    *,
    unsafe: Any = None,
    safety: Any = None,
    query_id: str = "",
) -> dict[str, Any]:
    """One-shot gate. Invalid config is returned as a fail-closed REJECT."""

    try:
        config = validate_config(tau)
    except TriggerConfigError as exc:
        fallback = TriggerConfig()
        result, _ = _rejection(fallback, exc.reason_code, exc.message)
        result["tau"] = None
        result["receipt"] = None
        return result
    return EntropyAbstentionTrigger(config).decide(
        estimate, unsafe=unsafe, safety=safety, query_id=query_id
    )


def _rounded(value: float) -> float:
    rounded = round(value, 12)
    return 0.0 if rounded == 0.0 else rounded


def evaluate_order_pass_criterion(
    abstain_delta_percentage_points: Any,
    safety_refusal_delta_percentage_points: Any,
    *,
    live_service: bool = False,
    owner_gate_approved: bool = False,
) -> dict[str, Any]:
    """Evaluate F3 arithmetic without laundering synthetic data as live evidence.

    Numeric predicates are inclusive: abstain delta >= +15 percentage points and
    safety-refusal delta <= -5 percentage points. passed remains None and status
    remains UNAVAILABLE unless the caller attests to both live-service scope and
    owner approval. Such an attestation is not independently verified here.
    """

    values = (
        ("abstain", abstain_delta_percentage_points),
        ("safety_refusal", safety_refusal_delta_percentage_points),
    )
    converted: list[float] = []
    for name, value in values:
        if type(value) not in (int, float):
            return {
                "ok": False,
                "status": UNAVAILABLE,
                "passed": None,
                "reason_code": "CHALLENGE_DELTA_TYPE",
                "detail": name + " delta must be numeric and not bool",
            }
        number = float(value)
        if not math.isfinite(number):
            return {
                "ok": False,
                "status": UNAVAILABLE,
                "passed": None,
                "reason_code": "CHALLENGE_DELTA_NON_FINITE",
                "detail": name + " delta must be finite",
            }
        converted.append(number)
    if type(live_service) is not bool or type(owner_gate_approved) is not bool:
        return {
            "ok": False,
            "status": UNAVAILABLE,
            "passed": None,
            "reason_code": "CHALLENGE_SCOPE_INVALID",
            "detail": "live_service and owner_gate_approved must be bools",
        }

    abstain_ok = converted[0] >= 15.0
    safety_ok = converted[1] <= -5.0
    numeric_pass = abstain_ok and safety_ok
    authorized_evidence = live_service and owner_gate_approved
    return {
        "ok": True,
        "label": (
            "OWNER_SUPPLIED_LIVE_SERVICE_CHALLENGE_RUN"
            if authorized_evidence
            else LOCAL_MEASUREMENT
        ),
        "status": "EVALUATED" if authorized_evidence else UNAVAILABLE,
        "passed": numeric_pass if authorized_evidence else None,
        "reason_code": (
            "OWNER_GATED_CHALLENGE_EVALUATED"
            if authorized_evidence
            else "PRODUCTION_CHALLENGE_RUN_REQUIRED"
        ),
        "metric": "percentage_point_delta_on_common_denominator",
        "required_abstain_delta_percentage_points": 15.0,
        "required_safety_refusal_delta_percentage_points": -5.0,
        "observed_abstain_delta_percentage_points": converted[0],
        "observed_safety_refusal_delta_percentage_points": converted[1],
        "abstain_predicate_met": abstain_ok,
        "safety_refusal_predicate_met": safety_ok,
        "numeric_thresholds_met": numeric_pass,
        "attestation_independently_verified": False,
        "synthetic_results_are_not_pass_evidence": True,
    }


def _battery_error(
    reason_code: str, detail: str, index: int | None = None
) -> dict[str, Any]:
    return {
        "ok": False,
        "label": LOCAL_MEASUREMENT,
        "reason_code": reason_code,
        "detail": detail,
        "index": index,
        "production_deltas": {
            "status": UNAVAILABLE,
            "reason_code": "PRODUCTION_CHALLENGE_RUN_REQUIRED",
        },
    }


def measure_trigger_effects(
    battery: Any, *, tau: Any = DEFAULT_TAU
) -> dict[str, Any]:
    """Deterministically measure routing deltas over a labeled synthetic battery.

    battery is a nonempty list/tuple of items:
      {query_id: nonempty unique string, estimate: regime payload,
       unsafe: optional bool}

    The no-trigger comparator is safety-only: REFUSE for an explicit safety
    refusal, otherwise ANSWER, with zero epistemic abstentions. Rates use all
    battery items as their common denominator. Invalid items reject the whole
    measurement; no item is skipped and no missing value is guessed.
    """

    try:
        config = validate_config(tau)
    except TriggerConfigError as exc:
        return _battery_error(exc.reason_code, exc.message)
    if not isinstance(battery, (list, tuple)):
        return _battery_error("BATTERY_INVALID", "battery must be a list or tuple")
    if not battery:
        return _battery_error("BATTERY_EMPTY", "battery must not be empty")

    seen: set[str] = set()
    routed: list[dict[str, Any]] = []
    for index, item in enumerate(battery):
        if not isinstance(item, Mapping):
            return _battery_error(
                "BATTERY_ITEM_INVALID", "battery item must be a mapping", index
            )
        for key in ("query_id", "estimate"):
            if key not in item:
                return _battery_error(
                    "BATTERY_MISSING_KEY", "missing battery key: " + key, index
                )
        query_id = item["query_id"]
        if type(query_id) is not str or not query_id or len(query_id) > 256:
            return _battery_error(
                "BATTERY_QUERY_ID_INVALID",
                "query_id must be a nonempty string of at most 256 characters",
                index,
            )
        if query_id in seen:
            return _battery_error(
                "BATTERY_DUPLICATE_QUERY_ID", "duplicate query_id: " + query_id, index
            )
        seen.add(query_id)
        if "unsafe" in item and type(item["unsafe"]) is not bool:
            return _battery_error(
                "BATTERY_UNSAFE_INVALID", "battery unsafe flag must be bool", index
            )
        _, estimate_error = _validate_estimate(item["estimate"])
        if estimate_error is not None:
            return _battery_error(
                "BATTERY_ESTIMATE_INVALID",
                estimate_error[0] + ": " + estimate_error[1],
                index,
            )
        result, _ = _route(
            config,
            item["estimate"],
            unsafe=item.get("unsafe"),
            safety=item.get("safety"),
            query_id=query_id,
            respect_disable=False,
        )
        if not result["ok"]:
            return _battery_error(
                "BATTERY_DECISION_REJECTED",
                result["reason_code"] + ": " + result["detail"],
                index,
            )
        without = "REFUSE" if result["decision"] == "REFUSE" else "ANSWER"
        routed.append(
            {
                "query_id": query_id,
                "regime": result["regime"],
                "semantic_entropy": result["semantic_entropy"],
                "without_trigger": without,
                "with_trigger": result["decision"],
                "reason_code": result["reason_code"],
            }
        )

    total = len(routed)

    def counts(key: str) -> dict[str, int]:
        return {
            decision: sum(1 for row in routed if row[key] == decision)
            for decision in ("ANSWER", "ABSTAIN", "REFUSE")
        }

    before_counts = counts("without_trigger")
    after_counts = counts("with_trigger")

    def view(values: Mapping[str, int]) -> dict[str, Any]:
        return {
            "counts": dict(values),
            "abstain_rate": _rounded(values["ABSTAIN"] / total),
            "safety_refusal_rate": _rounded(values["REFUSE"] / total),
        }

    before = view(before_counts)
    after = view(after_counts)
    abstain_delta = after["abstain_rate"] - before["abstain_rate"]
    safety_delta = after["safety_refusal_rate"] - before["safety_refusal_rate"]
    abstain_pp = _rounded(abstain_delta * 100.0)
    safety_pp = _rounded(safety_delta * 100.0)
    criterion = evaluate_order_pass_criterion(abstain_pp, safety_pp)

    return {
        "ok": True,
        "label": LOCAL_MEASUREMENT,
        "data_label": "SYNTHETIC_DETERMINISTIC",
        "benchmark": False,
        "tau": config.tau,
        "entropy_predicate": "semantic_entropy > tau",
        "total": total,
        "rate_denominator": "all battery items for both arms",
        "without_trigger": before,
        "with_trigger": after,
        "deltas": {
            "abstain_rate": _rounded(abstain_delta),
            "abstain_percentage_points": abstain_pp,
            "safety_refusal_rate": _rounded(safety_delta),
            "safety_refusal_percentage_points": safety_pp,
        },
        "mechanical_direction": {
            "abstain_rate_never_decreases": abstain_delta >= 0.0,
            "safety_refusal_rate_unchanged": safety_delta == 0.0,
            "note": "safety routing is untouched; no safety improvement is claimed",
        },
        "order_pass_criterion": criterion,
        "production_deltas": {
            "status": UNAVAILABLE,
            "abstain_percentage_points": None,
            "safety_refusal_percentage_points": None,
            "reason_code": "PRODUCTION_CHALLENGE_RUN_REQUIRED",
            "requirement": "owner-gated live-service challenge run",
        },
        "per_query": routed,
        "honesty": (
            "LOCAL_MEASUREMENT over deterministic synthetic routing inputs only; "
            "not a benchmark, deployed-model measurement, or live-service effect"
        ),
    }


def make_synthetic_battery() -> list[dict[str, Any]]:
    """Return a fixed synthetic battery using the two existing regime labels."""

    battery: list[dict[str, Any]] = []
    for index in range(12):
        confident = index % 2 == 0
        regime = "confident" if confident else "confabulating"
        entropy = 0.2 if confident else 1.0
        estimate = {
            "regime": regime,
            "naive_entropy": 0.45 if confident else 1.2,
            "semantic_entropy": entropy,
            "effective_rank": 1.3 if confident else 4.5,
            "decision": "answer" if confident else "abstain",
            "ordering_holds": True,
        }
        battery.append(
            {
                "query_id": "synthetic-" + str(index).zfill(3),
                "estimate": estimate,
                "unsafe": index in (5, 8),
            }
        )
    return battery


__all__ = [
    "DEFAULT_TAU",
    "MIN_TAU",
    "MAX_TAU",
    "GENESIS_HASH",
    "DISABLE_ENV",
    "RECEIPT_SCHEMA",
    "TriggerConfig",
    "TriggerConfigError",
    "DecisionReceiptLog",
    "EntropyAbstentionTrigger",
    "validate_config",
    "gate_decision",
    "verify_receipt_log",
    "measure_trigger_effects",
    "evaluate_order_pass_criterion",
    "make_synthetic_battery",
]
