from __future__ import annotations

"""
Additive, fail-closed abstention circuit breaker for the a11oy agent loop.

The enabled breaker starts CLOSED. Exactly two consecutive ABSTAIN observations
open it. The observation that reaches the threshold returns allow=False and
halt=True. While OPEN, every later admission or observation returns a HOLD
receipt; observations are not consumed while OPEN. Any valid non-ABSTAIN
outcome resets the consecutive counter. Invalid outcomes are rejected and do
not reset or advance that counter.

Receipts and exported logs use canonical JSON with sorted keys, compact
separators, ensure_ascii=True, and allow_nan=False. Each entry has a sha256
self-digest and links to the preceding entry. The first link is 64 zero
characters. The exported envelope also has a sha256 self-digest. There are no
timestamps, random identifiers, network calls, or other nondeterministic data.

This module is intentionally not imported by a11oy_agent_loop. The hash chain
is tamper-evident, not a digital signature: an actor able to replace the whole
log and recompute every digest can produce a different valid chain. Durable
storage, authenticity, and retention remain integration-owner concerns.
"""

import copy
import hashlib
import json
import os
from typing import Any

DISABLE_ENV = "A11OY_ABSTENTION_CB_DISABLE"
ABSTAIN_THRESHOLD = 2

STATE_CLOSED = "CLOSED"
STATE_OPEN = "OPEN"
STATE_DISABLED = "DISABLED_IN_CONFIG"
STATES = frozenset({STATE_CLOSED, STATE_OPEN, STATE_DISABLED})

OUTCOME_ABSTAIN = "ABSTAIN"
OUTCOME_ANSWER = "ANSWER"
OUTCOME_ERROR = "ERROR"
OUTCOME_LABELS = (OUTCOME_ABSTAIN, OUTCOME_ANSWER, OUTCOME_ERROR)
KNOWN_OUTCOMES = frozenset(OUTCOME_LABELS)

REASON_PASS = "PASS"
REASON_OUTCOME_INVALID = "OUTCOME_INVALID"
REASON_THRESHOLD = "ABSTENTION_THRESHOLD_REACHED"
REASON_HOLD = "HOLD_BREAKER_OPEN"
REASON_RESET = "OPERATOR_RESET"
REASON_DISABLED = "DISABLED_IN_CONFIG"
REJECT_REASON_CODES = frozenset({
    REASON_OUTCOME_INVALID,
    REASON_THRESHOLD,
    REASON_HOLD,
})

LOG_SCHEMA = "a11oy-abstention-circuit-breaker-log-v1"
GENESIS_SHA256 = "0" * 64
UNAVAILABLE = "UNAVAILABLE"

LOG_SCHEMA_INVALID = "LOG_SCHEMA_INVALID"
LOG_ENTRY_INVALID = "LOG_ENTRY_INVALID"
LOG_HASH_MISMATCH = "LOG_HASH_MISMATCH"
LOG_CHAIN_MISMATCH = "LOG_CHAIN_MISMATCH"
LOG_SEMANTICS_INVALID = "LOG_SEMANTICS_INVALID"
LOG_DIGEST_MISMATCH = "LOG_DIGEST_MISMATCH"
LOG_FAILURE_REASON_CODES = frozenset({
    LOG_SCHEMA_INVALID,
    LOG_ENTRY_INVALID,
    LOG_HASH_MISMATCH,
    LOG_CHAIN_MISMATCH,
    LOG_SEMANTICS_INVALID,
    LOG_DIGEST_MISMATCH,
})

_OPERATIONS = frozenset({"CHECK", "OBSERVE", "RESET"})
_COUNTER_KEYS = (
    "consecutive_abstentions",
    "observed",
    "abstentions",
    "non_abstentions",
    "invalid_outcomes",
    "holds",
    "trips",
    "resets",
)
_COUNTER_KEY_SET = frozenset(_COUNTER_KEYS)
_ENTRY_BODY_KEYS = frozenset({
    "schema_version",
    "sequence",
    "operation",
    "outcome",
    "previous_state",
    "state",
    "decision",
    "allow",
    "halt",
    "reason_code",
    "threshold",
    "counters",
    "previous_sha256",
})
_ENTRY_KEYS = _ENTRY_BODY_KEYS | {"sha256"}
_LOG_BODY_KEYS = frozenset({
    "schema",
    "initial_state",
    "genesis_sha256",
    "entries",
})
_LOG_KEYS = _LOG_BODY_KEYS | {"sha256"}

_Transition = tuple[
    str,
    dict[str, int],
    str | None,
    str,
    bool,
    bool,
    str,
]


def _canonical_json(value: Any) -> str:
    """Return the one canonical JSON encoding used by every receipt digest."""
    return json.dumps(
        value,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
        ensure_ascii=True,
    )


def _digest(value: Any) -> str:
    encoded = _canonical_json(value).encode("ascii")
    return hashlib.sha256(encoded).hexdigest()


def _is_sha256(value: Any) -> bool:
    return (
        type(value) is str
        and len(value) == 64
        and all(character in "0123456789abcdef" for character in value)
    )


def _zero_counters() -> dict[str, int]:
    return {key: 0 for key in _COUNTER_KEYS}


def _transition(
    state: str,
    counters: dict[str, int],
    operation: str,
    outcome: Any,
) -> _Transition:
    """Pure state transition shared by receipt creation and offline replay."""
    if operation not in _OPERATIONS:
        raise ValueError("unknown internal operation")
    updated = dict(counters)

    # Configuration rollback is terminal for this instance. It neither
    # validates nor consumes observations, and reset cannot re-enable it.
    if state == STATE_DISABLED:
        return (
            STATE_DISABLED,
            updated,
            None,
            "DISABLED",
            True,
            False,
            REASON_DISABLED,
        )

    # Reset is explicit and receipted. Lifetime counters and prior log entries
    # are retained; only the state and consecutive streak are reset.
    if operation == "RESET":
        if state not in (STATE_CLOSED, STATE_OPEN):
            raise ValueError("unknown prior state")
        updated["consecutive_abstentions"] = 0
        updated["resets"] += 1
        return (
            STATE_CLOSED,
            updated,
            None,
            "RESET",
            True,
            False,
            REASON_RESET,
        )

    # OPEN short-circuits before outcome validation. No supplied outcome can
    # clear the hold, advance observations, or reset the abstention streak.
    if state == STATE_OPEN:
        updated["holds"] += 1
        return (
            STATE_OPEN,
            updated,
            None,
            "HOLD",
            False,
            True,
            REASON_HOLD,
        )

    if state != STATE_CLOSED:
        raise ValueError("unknown prior state")

    if operation == "CHECK":
        return (
            STATE_CLOSED,
            updated,
            None,
            "PASS",
            True,
            False,
            REASON_PASS,
        )

    # OBSERVE is the only remaining operation. Exact type and label checks
    # intentionally reject case folding, whitespace trimming, bytes, booleans,
    # missing classifications, and caller-defined labels.
    if type(outcome) is not str or outcome not in KNOWN_OUTCOMES:
        updated["invalid_outcomes"] += 1
        return (
            STATE_CLOSED,
            updated,
            None,
            "REJECT",
            False,
            False,
            REASON_OUTCOME_INVALID,
        )

    updated["observed"] += 1
    if outcome == OUTCOME_ABSTAIN:
        updated["abstentions"] += 1
        updated["consecutive_abstentions"] += 1
        if updated["consecutive_abstentions"] >= ABSTAIN_THRESHOLD:
            updated["trips"] += 1
            return (
                STATE_OPEN,
                updated,
                outcome,
                "OPEN",
                False,
                True,
                REASON_THRESHOLD,
            )
    else:
        # Every valid non-ABSTAIN label has exactly the same reset semantics.
        updated["non_abstentions"] += 1
        updated["consecutive_abstentions"] = 0

    return (
        STATE_CLOSED,
        updated,
        outcome,
        "PASS",
        True,
        False,
        REASON_PASS,
    )


def _make_entry_body(
    sequence: int,
    previous_state: str,
    previous_sha256: str,
    operation: str,
    result: _Transition,
) -> dict[str, Any]:
    state, counters, outcome, decision, allow, halt, reason = result
    return {
        "schema_version": 1,
        "sequence": sequence,
        "operation": operation,
        "outcome": outcome,
        "previous_state": previous_state,
        "state": state,
        "decision": decision,
        "allow": allow,
        "halt": halt,
        "reason_code": reason,
        "threshold": ABSTAIN_THRESHOLD,
        "counters": dict(counters),
        "previous_sha256": previous_sha256,
    }


def _valid_entry_shape(entry: Any) -> bool:
    if type(entry) is not dict or set(entry) != _ENTRY_KEYS:
        return False
    if type(entry["schema_version"]) is not int or entry["schema_version"] != 1:
        return False
    if type(entry["sequence"]) is not int or entry["sequence"] < 0:
        return False
    if type(entry["operation"]) is not str or entry["operation"] not in _OPERATIONS:
        return False
    outcome = entry["outcome"]
    if outcome is not None and type(outcome) is not str:
        return False
    if type(entry["previous_state"]) is not str or entry["previous_state"] not in STATES:
        return False
    if type(entry["state"]) is not str or entry["state"] not in STATES:
        return False
    if type(entry["decision"]) is not str or type(entry["reason_code"]) is not str:
        return False
    if type(entry["allow"]) is not bool or type(entry["halt"]) is not bool:
        return False
    if type(entry["threshold"]) is not int or entry["threshold"] != ABSTAIN_THRESHOLD:
        return False
    counters = entry["counters"]
    if type(counters) is not dict or set(counters) != _COUNTER_KEY_SET:
        return False
    if any(type(counters[key]) is not int or counters[key] < 0 for key in _COUNTER_KEYS):
        return False
    return _is_sha256(entry["previous_sha256"]) and _is_sha256(entry["sha256"])


def _verification_failure(
    reason_code: str,
    verified_entries: int,
    entry_index: int | None = None,
) -> dict[str, Any]:
    result: dict[str, Any] = {
        "ok": False,
        "reason_code": reason_code,
        "verified_entries": verified_entries,
        "final_state": UNAVAILABLE,
    }
    if entry_index is not None:
        result["entry_index"] = entry_index
    return result


class AbstentionCircuitBreaker:
    """Ordered in-memory abstention breaker with an exportable receipt chain.

    Construction checks A11OY_ABSTENTION_CB_DISABLE exactly once. Presence of
    the variable, including an empty value, selects DISABLED_IN_CONFIG for the
    lifetime of that instance. Disabled calls return explicit DISABLED receipts
    with allow=True for rollback compatibility, consume no outcomes, and never
    open or reset the breaker. Later environment changes have no effect.

    Owner-gated AgentLoop integration, described here only and NOT wired:
    construct one breaker per observed agent run; call before_step() immediately
    before each governed loop transition and halt through the loop's existing
    HALT path unless allow is True. After the controller explicitly classifies
    an observed outcome, call observe() exactly once in stream order. An
    unavailable or ambiguous classification must not be guessed: invalid input
    returns OUTCOME_INVALID with allow=False and must not be treated as a
    successful observation. The second consecutive ABSTAIN, and every later
    HOLD, require the owner integration to halt rather than continue silently.
    reset() is reserved for an explicit operator or test action.
    """

    def __init__(self) -> None:
        self._disabled = DISABLE_ENV in os.environ
        self._initial_state = STATE_DISABLED if self._disabled else STATE_CLOSED
        self._state = self._initial_state
        self._counters = _zero_counters()
        self._entries: list[dict[str, Any]] = []
        self._head_sha256 = GENESIS_SHA256

    def _append(self, operation: str, outcome: Any = None) -> dict[str, Any]:
        previous_state = self._state
        result = _transition(previous_state, self._counters, operation, outcome)
        body = _make_entry_body(
            len(self._entries),
            previous_state,
            self._head_sha256,
            operation,
            result,
        )
        entry = dict(body)
        entry["sha256"] = _digest(body)

        # Commit only after canonicalization and hashing succeed.
        self._state = result[0]
        self._counters = dict(result[1])
        self._entries.append(entry)
        self._head_sha256 = entry["sha256"]
        return copy.deepcopy(entry)

    def before_step(self) -> dict[str, Any]:
        """Admit a step only while CLOSED, or explicitly report config rollback."""
        return self._append("CHECK")

    def observe(self, outcome: Any) -> dict[str, Any]:
        """Validate and consume one outcome, or reject without consuming it."""
        return self._append("OBSERVE", outcome)

    def reset(self) -> dict[str, Any]:
        """Receipt an explicit reset without erasing history or lifetime totals."""
        return self._append("RESET")

    def status(self) -> dict[str, Any]:
        """Return a detached configuration, state, counter, and chain snapshot."""
        if self._state == STATE_DISABLED:
            reason_code = REASON_DISABLED
        elif self._state == STATE_OPEN:
            reason_code = REASON_HOLD
        else:
            reason_code = REASON_PASS
        return {
            "state": self._state,
            "disabled": self._disabled,
            "reason_code": reason_code,
            "threshold": ABSTAIN_THRESHOLD,
            "disable_env": DISABLE_ENV,
            "disable_checked_at": "CONSTRUCTION",
            "counters": dict(self._counters),
            "log_length": len(self._entries),
            "head_sha256": self._head_sha256,
        }

    def counters(self) -> dict[str, Any]:
        """Return status so counter reads also expose DISABLED_IN_CONFIG."""
        return self.status()

    def export_log(self) -> dict[str, Any]:
        """Export a detached, self-digested log envelope for offline storage."""
        body = {
            "schema": LOG_SCHEMA,
            "initial_state": self._initial_state,
            "genesis_sha256": GENESIS_SHA256,
            "entries": copy.deepcopy(self._entries),
        }
        exported = dict(body)
        exported["sha256"] = _digest(body)
        return exported

    def export_log_json(self) -> str:
        """Return the canonical JSON representation of export_log()."""
        return _canonical_json(self.export_log())

    @staticmethod
    def verify_log(log: Any) -> dict[str, Any]:
        """Offline structural, digest, chain, and exact state-machine replay.

        The input is normally json.loads(export_log_json()). Verification does
        not read the environment or require a breaker instance. On failure the
        final state is UNAVAILABLE rather than inferred from a partial replay.
        """
        if type(log) is not dict or set(log) != _LOG_KEYS:
            return _verification_failure(LOG_SCHEMA_INVALID, 0)
        if log["schema"] != LOG_SCHEMA or type(log["schema"]) is not str:
            return _verification_failure(LOG_SCHEMA_INVALID, 0)
        if log["initial_state"] not in (STATE_CLOSED, STATE_DISABLED):
            return _verification_failure(LOG_SCHEMA_INVALID, 0)
        if type(log["initial_state"]) is not str:
            return _verification_failure(LOG_SCHEMA_INVALID, 0)
        if log["genesis_sha256"] != GENESIS_SHA256:
            return _verification_failure(LOG_SCHEMA_INVALID, 0)
        if type(log["entries"]) is not list or not _is_sha256(log["sha256"]):
            return _verification_failure(LOG_SCHEMA_INVALID, 0)

        state = log["initial_state"]
        counters = _zero_counters()
        previous_sha256 = GENESIS_SHA256

        for index, entry in enumerate(log["entries"]):
            if not _valid_entry_shape(entry):
                return _verification_failure(LOG_ENTRY_INVALID, index, index)

            body = {key: value for key, value in entry.items() if key != "sha256"}
            try:
                actual_entry_digest = _digest(body)
            except (TypeError, ValueError):
                return _verification_failure(LOG_ENTRY_INVALID, index, index)
            if actual_entry_digest != entry["sha256"]:
                return _verification_failure(LOG_HASH_MISMATCH, index, index)
            if entry["previous_sha256"] != previous_sha256:
                return _verification_failure(LOG_CHAIN_MISMATCH, index, index)

            try:
                result = _transition(
                    state,
                    counters,
                    entry["operation"],
                    entry["outcome"],
                )
                expected_body = _make_entry_body(
                    index,
                    state,
                    previous_sha256,
                    entry["operation"],
                    result,
                )
            except (TypeError, ValueError):
                return _verification_failure(LOG_SEMANTICS_INVALID, index, index)
            if body != expected_body:
                return _verification_failure(LOG_SEMANTICS_INVALID, index, index)

            state = result[0]
            counters = dict(result[1])
            previous_sha256 = entry["sha256"]

        log_body = {key: value for key, value in log.items() if key != "sha256"}
        try:
            actual_log_digest = _digest(log_body)
        except (TypeError, ValueError):
            return _verification_failure(LOG_SCHEMA_INVALID, len(log["entries"]))
        if actual_log_digest != log["sha256"]:
            return _verification_failure(
                LOG_DIGEST_MISMATCH,
                len(log["entries"]),
            )

        return {
            "ok": True,
            "reason_code": "LOG_VERIFIED",
            "entry_count": len(log["entries"]),
            "verified_entries": len(log["entries"]),
            "final_state": state,
            "counters": dict(counters),
            "head_sha256": previous_sha256,
        }
