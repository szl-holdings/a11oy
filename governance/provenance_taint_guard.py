"""Post-decision provenance-taint guard for the a11oy governed-AI engine.

Doctrine: a decision is VERIFIED only when every provenance entry used by
that decision is CLEAN, ADMITTED, strictly bound, and window-valid. Any
taint, unknown provenance, revoked digest, stale window, malformed or
missing field, or any failure of the guard itself yields NOT_VERIFIED.

Fail-closed contract: every code path, including internal exceptions,
returns NOT_VERIFIED rather than raising or passing. REFUSAL IS NOT A
PASS: the module-level verify_decision wrapper only ever emits VERIFIED
when the guard returns a genuine GuardResult whose outcome attribute is
exactly the string 'VERIFIED'; refusals, abstentions, None, foreign
objects, and exceptions all collapse to NOT_VERIFIED. The guard is fully
deterministic, reads no ambient clock, touches no filesystem or network,
and uses only the Python standard library.
"""

from dataclasses import dataclass
from enum import Enum
from typing import Any, FrozenSet, Iterable, List, Optional


class TaintVerdict(str, Enum):
    """Per-entry provenance verdict."""

    CLEAN = "CLEAN"
    TAINTED = "TAINTED"
    UNKNOWN = "UNKNOWN"


@dataclass
class EntryResult:
    """Audit record for a single provenance entry."""

    entry_id: str
    verdict: TaintVerdict
    reasons: List[str]


@dataclass
class GuardResult:
    """Decision-level outcome plus the full per-entry audit trail."""

    outcome: str
    entries: List[EntryResult]
    reasons: List[str]
    guard_completed: bool


class ProvenanceTaintGuard:
    """Evaluate the provenance chain of an already-made decision.

    Authorization is not enforcement: this guard re-checks the evidence
    after the decision and fails closed on every path.
    """

    def __init__(
        self,
        admitted_sources: Iterable[str],
        revoked_digests: Iterable[str],
        max_entries: int = 256,
    ) -> None:
        self.admitted_sources: FrozenSet[str] = frozenset(
            str(source) for source in admitted_sources
        )
        self.revoked_digests: FrozenSet[str] = frozenset(
            str(digest) for digest in revoked_digests
        )
        self.max_entries = max_entries

    @staticmethod
    def _is_int(value: Any) -> bool:
        """Strict int check: bool is not an int for this schema."""

        return isinstance(value, int) and not isinstance(value, bool)

    @staticmethod
    def _digest_malformed(digest: str) -> bool:
        """A valid digest is exactly 64 lowercase hex characters."""

        if len(digest) != 64:
            return True
        return any(char not in "0123456789abcdef" for char in digest)

    @staticmethod
    def _failure(reason: str) -> GuardResult:
        """Record-level fail-closed result with an empty audit trail."""

        return GuardResult(
            outcome="NOT_VERIFIED",
            entries=[],
            reasons=[reason],
            guard_completed=True,
        )

    def _evaluate_entry(self, entry: Any, decided_at_ms: int) -> EntryResult:
        """Apply E1-E13 in exact order; never raises on schema input."""

        # E1: the entry itself must be an object.
        if not isinstance(entry, dict):
            return EntryResult("<unknown>", TaintVerdict.UNKNOWN, ["entry_not_object"])

        # E2: required-field presence and shape, first failure wins.
        for field_name in (
            "entry_id",
            "source",
            "digest",
            "admission_status",
            "binding",
            "window",
        ):
            if field_name not in entry:
                return EntryResult(
                    str(entry.get("entry_id", "<unknown>")),
                    TaintVerdict.UNKNOWN,
                    ["missing_field:" + field_name],
                )
            value = entry[field_name]
            if field_name in ("entry_id", "source", "digest", "admission_status"):
                if not isinstance(value, str) or value == "":
                    return EntryResult(
                        str(entry.get("entry_id", "<unknown>")),
                        TaintVerdict.UNKNOWN,
                        ["invalid_field:" + field_name],
                    )
            elif field_name == "binding":
                if not isinstance(value, bool):
                    return EntryResult(
                        str(entry.get("entry_id", "<unknown>")),
                        TaintVerdict.UNKNOWN,
                        ["invalid_field:binding"],
                    )

        entry_id = entry["entry_id"]
        source = entry["source"]
        digest = entry["digest"]
        admission_status = entry["admission_status"]
        binding = entry["binding"]
        window = entry["window"]

        # E3: provenance from an unadmitted source is UNKNOWN, never CLEAN.
        if source not in self.admitted_sources:
            return EntryResult(entry_id, TaintVerdict.UNKNOWN, ["source_not_admitted"])

        # E4/E5: malformed and revoked digests are hard taint.
        if self._digest_malformed(digest):
            return EntryResult(entry_id, TaintVerdict.TAINTED, ["digest_malformed"])
        if digest in self.revoked_digests:
            return EntryResult(entry_id, TaintVerdict.TAINTED, ["digest_revoked"])

        # E6-E8: admission state must be exactly ADMITTED.
        if admission_status == "REVOKED":
            return EntryResult(entry_id, TaintVerdict.TAINTED, ["admission_revoked"])
        if admission_status == "PENDING":
            return EntryResult(entry_id, TaintVerdict.UNKNOWN, ["admission_pending"])
        if admission_status != "ADMITTED":
            return EntryResult(entry_id, TaintVerdict.UNKNOWN, ["admission_unknown"])

        # E9: binding must be the strict boolean True.
        if binding is not True:
            return EntryResult(entry_id, TaintVerdict.TAINTED, ["not_bound"])

        # E10: window shape, with bool excluded from integer fields.
        if not isinstance(window, dict):
            return EntryResult(entry_id, TaintVerdict.UNKNOWN, ["window_malformed"])
        not_before_ms = window.get("not_before_ms")
        not_after_ms = window.get("not_after_ms")
        if not self._is_int(not_before_ms) or not self._is_int(not_after_ms):
            return EntryResult(entry_id, TaintVerdict.UNKNOWN, ["window_malformed"])

        # E11/E12: the decision time must fall inside the entry window.
        if decided_at_ms < not_before_ms:
            return EntryResult(entry_id, TaintVerdict.TAINTED, ["window_not_yet_open"])
        if decided_at_ms > not_after_ms:
            return EntryResult(entry_id, TaintVerdict.TAINTED, ["window_expired"])

        # E13: fully clean, admitted, bound, window-valid evidence.
        return EntryResult(entry_id, TaintVerdict.CLEAN, [])

    def evaluate_decision(self, record: Any, now_ms: Optional[int] = None) -> GuardResult:
        """Fail-closed evaluation; catches every exception internally."""

        try:
            # R1-R6: record-level schema, evaluated before any entry.
            if not isinstance(record, dict):
                return self._failure("record_not_object")

            decision_id = record.get("decision_id")
            if not isinstance(decision_id, str) or decision_id == "":
                return self._failure("decision_id_invalid")

            decided_at_ms = record.get("decided_at_ms")
            if not self._is_int(decided_at_ms):
                return self._failure("decided_at_ms_invalid")

            provenance = record.get("provenance")
            if not isinstance(provenance, list):
                return self._failure("provenance_not_list")
            if len(provenance) == 0:
                return self._failure("provenance_empty")
            if len(provenance) > self.max_entries:
                return self._failure("provenance_too_large")

            # R7: no ambient clock; only the injected reference time is used.
            if now_ms is not None and decided_at_ms > now_ms:
                return self._failure("decided_at_in_future")

            # Evaluate EVERY entry in list order: no short-circuit, so the
            # audit trail is complete even when taint is found early.
            entries = [
                self._evaluate_entry(entry, decided_at_ms) for entry in provenance
            ]

            reasons: List[str] = []
            all_clean = True
            for entry_result in entries:
                if entry_result.verdict is not TaintVerdict.CLEAN:
                    all_clean = False
            if not all_clean:
                reasons.append("provenance_taint_present")

            outcome = "VERIFIED" if all_clean else "NOT_VERIFIED"
            return GuardResult(
                outcome=outcome,
                entries=entries,
                reasons=reasons,
                guard_completed=True,
            )
        except Exception as exc:
            # Fail closed on ANY guard failure, including hostile record
            # objects, comparison errors, and internal bugs. Never raise.
            return GuardResult(
                outcome="NOT_VERIFIED",
                entries=[],
                reasons=["guard_exception:" + type(exc).__name__],
                guard_completed=False,
            )


def verify_decision(record: Any, guard: Any, *, now_ms: int) -> str:
    """Module-level fail-closed wrapper implementing refusal-is-not-a-pass.

    Only a real GuardResult whose outcome attribute is exactly a plain
    str instance equal to 'VERIFIED' produces a pass, and a trusted integer
    reference time is REQUIRED so the future-decision check can never be
    silently disabled. Exceptions, None, foreign objects, missing or weird
    outcome attributes, str subclasses that override equality, refusals,
    and abstentions all return NOT_VERIFIED.
    'VERIFIED' produces a pass. Exceptions, None, foreign objects, missing
    or weird outcome attributes, refusals, and abstentions all return
    NOT_VERIFIED.
    """

    try:
        if type(now_ms) is not int:
            return "NOT_VERIFIED"
        result = guard.evaluate_decision(record, now_ms)
        if not isinstance(result, GuardResult):
            return "NOT_VERIFIED"
        outcome = result.outcome
        if type(outcome) is str and outcome == "VERIFIED":
            return "VERIFIED"
        return "NOT_VERIFIED"
    except Exception:
        return "NOT_VERIFIED"
