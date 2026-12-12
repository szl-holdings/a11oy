"""Deterministic, hash-chained receipt envelopes with offline verification."""

import hashlib
import json
from typing import Mapping, Optional, Sequence

DIGEST_FIELDS = (
    "calibration_digest", "policy_digest", "model_digest", "tool_digest",
    "executor_digest", "outcome_digest", "previous_receipt_digest",
)
GENESIS_DIGEST = "0" * 64


def _canonical(value: object) -> bytes:
    return json.dumps(
        value, sort_keys=True, separators=(",", ":"),
        ensure_ascii=True, allow_nan=False,
    ).encode("utf-8")


def _digest(value: object) -> str:
    return hashlib.sha256(_canonical(value)).hexdigest()


def _is_digest(value: object) -> bool:
    return (
        isinstance(value, str) and len(value) == 64
        and all(char in "0123456789abcdef" for char in value)
    )


def _required_fields() -> set:
    return {"receipt_id", "outcome", "receipt_digest", *DIGEST_FIELDS}


def build_receipt(
    receipt_id: str,
    outcome: Mapping[str, object],
    calibration_digest: str,
    policy_digest: str,
    model_digest: str,
    tool_digest: str,
    executor_digest: str,
    previous_receipt_digest: str = GENESIS_DIGEST,
) -> dict:
    """Build a receipt; the final digest binds every other envelope field."""
    if not isinstance(receipt_id, str) or not receipt_id.strip():
        raise ValueError("receipt_id must be non-empty")
    if not isinstance(outcome, Mapping) or not outcome:
        raise ValueError("outcome must be a non-empty mapping")
    supplied = (
        calibration_digest, policy_digest, model_digest, tool_digest,
        executor_digest, previous_receipt_digest,
    )
    if not all(_is_digest(value) for value in supplied):
        raise ValueError("receipt bindings must be lowercase SHA-256 digests")
    receipt = {
        "receipt_id": receipt_id,
        "calibration_digest": calibration_digest,
        "policy_digest": policy_digest,
        "model_digest": model_digest,
        "tool_digest": tool_digest,
        "executor_digest": executor_digest,
        "outcome": dict(outcome),
        "outcome_digest": _digest(dict(outcome)),
        "previous_receipt_digest": previous_receipt_digest,
    }
    receipt["receipt_digest"] = _digest(receipt)
    return receipt


def verify_chain(
    receipts: Sequence[Mapping[str, object]],
    expected_calibration_digest: Optional[str] = None,
) -> Mapping[str, object]:
    """Verify every link, all content bindings, and replay freedom.

    This verifies receipt integrity, not the truth of an asserted outcome.
    """
    def reject(index: int, reason: str) -> Mapping[str, object]:
        return {"valid": False, "index": index, "reason": reason}

    if not isinstance(receipts, (list, tuple)) or not receipts:
        return reject(0, "empty_chain")
    expected_previous = GENESIS_DIGEST
    seen_ids = set()
    for index, receipt in enumerate(receipts):
        if not isinstance(receipt, Mapping):
            return reject(index, "invalid_envelope")
        if set(receipt) != _required_fields():
            return reject(index, "schema_mismatch")
        receipt_id = receipt.get("receipt_id")
        if not isinstance(receipt_id, str) or not receipt_id.strip():
            return reject(index, "invalid_receipt_id")
        if receipt_id in seen_ids:
            return reject(index, "replay")
        seen_ids.add(receipt_id)
        if not isinstance(receipt.get("outcome"), Mapping) or not receipt["outcome"]:
            return reject(index, "omitted_outcome")
        if any(not _is_digest(receipt.get(field)) for field in DIGEST_FIELDS):
            return reject(index, "invalid_digest")
        if receipt["previous_receipt_digest"] != expected_previous:
            return reject(index, "broken_chain")
        if (
            expected_calibration_digest is not None
            and receipt["calibration_digest"] != expected_calibration_digest
        ):
            return reject(index, "calibration_mismatch")
        unsigned = {key: value for key, value in receipt.items()
                    if key != "receipt_digest"}
        try:
            if receipt["outcome_digest"] != _digest(receipt["outcome"]):
                return reject(index, "outcome_tamper")
            if receipt["receipt_digest"] != _digest(unsigned):
                return reject(index, "digest_tamper")
        except (TypeError, ValueError):
            return reject(index, "non_canonical_content")
        expected_previous = receipt["receipt_digest"]
    return {"valid": True, "count": len(receipts), "tip": expected_previous}
