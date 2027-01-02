# SPDX-License-Identifier: Apache-2.0
# (c) 2026 Lutar, Stephen P. - SZL Holdings - ORCID 0009-0001-0110-4173
"""Release Admission & Evidence Factory vNext (P0-P6).

Pure, fail-closed release-train controller:

* P0  operator lifecycle: registered operator identity, Ed25519 key rotation
      with an explicit grace/cutover window, revocation and expiry.
* P1  release train: batch only PRs that carry an independent approval bound
      to their exact head SHA and every required per-workflow check green on
      that exact head SHA. Merge groups are tested on the real target base
      (GitHub merge queue `merge_group` / `checks_requested`). Checks stay
      per workflow; nothing is collapsed into one omnibus verdict.
* P2  immutable candidate barrier with source + runtime parity and rollback
      detection.
* P3  execution proof bound to the exact candidate and served runtime.
* P4  publisher proof: a cancelled publisher is CANCELLED, never FAILED, and
      holds the barrier.
* P5  delayed authorization freshness: explicit expiry plus revalidation
      against the current target base and the exact candidate head.
* P6  merge-queue enablement on the protected branch. Enabling it needs a
      repo ruleset / branch protection on main, which stays off until the
      owner says yes, so P6 reports HOLD from this module.

Nothing here deploys, merges, publishes or writes to GitHub. Missing evidence
is NOT_RUN or HOLD; this module never emits LIVE or MEASURED.
"""
from __future__ import annotations

import base64
import hashlib
import json
import os
import re
import sys
from dataclasses import dataclass, field
from datetime import datetime, timezone
from functools import lru_cache
from pathlib import Path
from typing import Any, Callable, Iterable, Mapping, Optional

SCHEMA = "szl.release-admission.status.v1"
LEDGER_SCHEMA = "szl.release-admission.ledger.v1"
ROUTE = "/api/a11oy/v1/release-admission/status"
PAGE_ROUTE = "/release-admission"

# ---- terminal / non-terminal candidate states -------------------------------
QUEUED = "QUEUED"
TESTING = "TESTING"
PASSED = "PASSED"
PROMOTING = "PROMOTING"
VERIFIED = "VERIFIED"
SUPERSEDED = "SUPERSEDED"
FAILED = "FAILED"
CANCELLED = "CANCELLED"
TERMINAL_STATES = frozenset({VERIFIED, SUPERSEDED, FAILED, CANCELLED})
ACTIVE_DEPLOY_STATES = frozenset({PROMOTING})
STATES = (QUEUED, TESTING, PASSED, PROMOTING, VERIFIED, SUPERSEDED, FAILED, CANCELLED)

# ---- fixed refusal reasons --------------------------------------------------
REASONS = (
    "OPERATOR_UNVERIFIED",
    "OPERATOR_REVOKED",
    "OPERATOR_EXPIRED",
    "APPROVAL_NOT_INDEPENDENT",
    "APPROVAL_NOT_ON_EXACT_HEAD",
    "REQUIRED_CHECK_MISSING",
    "REQUIRED_CHECK_NOT_GREEN",
    "REQUIRED_CHECK_NOT_ON_EXACT_HEAD",
    "MERGE_GROUP_BASE_STALE",
    "MERGE_GROUP_CHECKS_NOT_GREEN",
    "CANDIDATE_IMMUTABLE",
    "CANDIDATE_UNKNOWN",
    "CANDIDATE_NOT_PASSED",
    "CANDIDATE_SUPERSEDED",
    "STALE_AUTHORIZATION",
    "OVERLAPPING_DEPLOY_BLOCKED",
    "PREVIOUS_PROMOTION_UNVERIFIED",
    "SOURCE_PARITY_MISMATCH",
    "RUNTIME_PARITY_MISMATCH",
    "RUNTIME_ROLLBACK_DETECTED",
    "EXECUTION_PROOF_MISSING",
    "EXECUTION_PROOF_STALE",
    "EXECUTION_PROOF_MISMATCH",
    "PUBLISHER_CANCELLED",
    "PUBLISHER_FAILED",
    "PUBLISHER_PROOF_MISSING",
    "ARTIFACT_DIGEST_MISMATCH",
)

GATE_LABELS = ("READY", "HOLD", "BLOCKED", "NOT_RUN")
_SHA_RE = re.compile(r"^[0-9a-f]{40}$")


class Refused(Exception):
    """Fail-closed refusal with one fixed reason code."""

    def __init__(self, reason: str, detail: str = "") -> None:
        if reason not in REASONS:
            raise ValueError(f"unknown refusal reason {reason!r}")
        super().__init__(f"{reason}: {detail}" if detail else reason)
        self.reason = reason
        self.detail = detail


def _now() -> datetime:
    return datetime.now(timezone.utc)


def parse_ts(value: Any) -> Optional[datetime]:
    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(tzinfo=timezone.utc)
    if not isinstance(value, str) or not value:
        return None
    try:
        dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def canonical(obj: Any) -> bytes:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode("ascii")


def digest(obj: Any) -> str:
    return "sha256:" + hashlib.sha256(canonical(obj)).hexdigest()


def _require_sha(value: Any, name: str) -> str:
    if not isinstance(value, str) or not _SHA_RE.match(value):
        raise ValueError(f"{name} must be a full 40-hex commit SHA")
    return value


# =============================================================================
# P0 operator lifecycle
# =============================================================================
def _load_ed25519(public_b64: str):
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

    return Ed25519PublicKey.from_public_bytes(base64.b64decode(public_b64))


def key_fingerprint(public_b64: str) -> str:
    return "sha256:" + hashlib.sha256(base64.b64decode(public_b64)).hexdigest()


@dataclass
class OperatorRegistry:
    """Operator identities and their Ed25519 keys. Empty registry refuses everything."""

    operators: dict[str, dict[str, Any]] = field(default_factory=dict)

    @classmethod
    def from_doc(cls, doc: Optional[Mapping[str, Any]]) -> "OperatorRegistry":
        reg = cls()
        for op in (doc or {}).get("operators", []) or []:
            reg.operators[str(op["operator_id"])] = json.loads(json.dumps(op))
        return reg

    def to_doc(self) -> dict[str, Any]:
        return {"operators": [self.operators[k] for k in sorted(self.operators)]}

    def register(self, operator_id: str, key_id: str, public_b64: str, *, expires_at: str,
                 not_before: Optional[str] = None) -> None:
        if operator_id in self.operators:
            raise ValueError("operator already registered; rotate keys instead")
        self.operators[operator_id] = {
            "operator_id": operator_id,
            "status": "active",
            "expires_at": expires_at,
            "keys": [{
                "key_id": key_id,
                "public_key_b64": public_b64,
                "fingerprint": key_fingerprint(public_b64),
                "status": "active",
                "not_before": not_before or iso(_now()),
                "not_after": None,
            }],
        }

    def rotate(self, operator_id: str, new_key_id: str, new_public_b64: str, *, cutover_at: str,
               grace_until: str, now: Optional[datetime] = None) -> None:
        """Add a new key; the current key keeps working until grace_until, then stops."""
        now = now or _now()
        self.verify_identity(operator_id, None, now=now)
        op = self.operators[operator_id]
        cut, grace = parse_ts(cutover_at), parse_ts(grace_until)
        if cut is None or grace is None or grace < cut:
            raise ValueError("rotation needs cutover_at <= grace_until")
        for k in op["keys"]:
            if k["status"] == "active":
                k["status"] = "retiring"
                k["not_after"] = grace_until
        op["keys"].append({
            "key_id": new_key_id,
            "public_key_b64": new_public_b64,
            "fingerprint": key_fingerprint(new_public_b64),
            "status": "active",
            "not_before": cutover_at,
            "not_after": None,
        })

    def revoke(self, operator_id: str, *, key_id: Optional[str] = None, reason: str = "") -> None:
        op = self.operators.get(operator_id)
        if op is None:
            raise Refused("OPERATOR_UNVERIFIED", f"unknown operator {operator_id!r}")
        if key_id is None:
            op["status"] = "revoked"
            op["revocation_reason"] = reason
            return
        for k in op["keys"]:
            if k["key_id"] == key_id:
                k["status"] = "revoked"
                return
        raise Refused("OPERATOR_UNVERIFIED", f"unknown key {key_id!r}")

    def verify_identity(self, operator_id: str, key_id: Optional[str], *,
                        now: Optional[datetime] = None) -> dict[str, Any]:
        now = now or _now()
        op = self.operators.get(operator_id)
        if op is None:
            raise Refused("OPERATOR_UNVERIFIED", f"unknown operator {operator_id!r}")
        if op.get("status") == "revoked":
            raise Refused("OPERATOR_REVOKED", operator_id)
        exp = parse_ts(op.get("expires_at"))
        if exp is None:
            raise Refused("OPERATOR_UNVERIFIED", "operator has no expires_at")
        if now >= exp:
            raise Refused("OPERATOR_EXPIRED", f"{operator_id} expired {iso(exp)}")
        if key_id is None:
            return op
        for k in op["keys"]:
            if k["key_id"] != key_id:
                continue
            if k["status"] == "revoked":
                raise Refused("OPERATOR_REVOKED", f"key {key_id} revoked")
            nb = parse_ts(k.get("not_before"))
            if nb is not None and now < nb:
                raise Refused("OPERATOR_UNVERIFIED", f"key {key_id} not yet valid")
            na = parse_ts(k.get("not_after"))
            if na is not None and now >= na:
                raise Refused("OPERATOR_EXPIRED", f"key {key_id} past grace {iso(na)}")
            return k
        raise Refused("OPERATOR_UNVERIFIED", f"unknown key {key_id!r}")

    def verify_action(self, operator_id: str, key_id: str, action: Mapping[str, Any],
                      signature_b64: str, *, now: Optional[datetime] = None) -> dict[str, Any]:
        """Check identity lifecycle, then the Ed25519 signature over the canonical action."""
        key = self.verify_identity(operator_id, key_id, now=now)
        try:
            _load_ed25519(key["public_key_b64"]).verify(base64.b64decode(signature_b64), canonical(dict(action)))
        except Exception as exc:  # InvalidSignature, bad base64, bad key bytes
            raise Refused("OPERATOR_UNVERIFIED", f"signature check failed ({type(exc).__name__})") from None
        return {"operator_id": operator_id, "key_id": key_id, "fingerprint": key["fingerprint"],
                "verifier": "ed25519/cryptography"}


# =============================================================================
# P1 release train eligibility
# =============================================================================
def pr_eligibility(pr: Mapping[str, Any], required_checks: Iterable[str]) -> dict[str, Any]:
    """Evaluate one PR. Returns per-check results; never collapses them."""
    head = pr.get("head_sha")
    author = str(pr.get("author") or "").lower()
    reasons: list[str] = []
    approval = None
    for rv in pr.get("approvals") or []:
        if str(rv.get("state")).upper() != "APPROVED":
            continue
        who = str(rv.get("reviewer") or "").lower()
        if not who or who == author or who in {str(x).lower() for x in pr.get("co_authors") or []}:
            continue
        if rv.get("commit_id") != head:
            continue
        approval = {"reviewer": rv.get("reviewer"), "commit_id": head}
        break
    if approval is None:
        approved_any = [rv for rv in pr.get("approvals") or [] if str(rv.get("state")).upper() == "APPROVED"]
        independent = [rv for rv in approved_any if str(rv.get("reviewer") or "").lower() not in {author, ""}]
        reasons.append("APPROVAL_NOT_ON_EXACT_HEAD" if independent else "APPROVAL_NOT_INDEPENDENT")
    checks_out: dict[str, Any] = {}
    observed = pr.get("checks") or {}
    for name in required_checks:
        c = observed.get(name)
        if c is None:
            checks_out[name] = {"state": "MISSING", "reason": "REQUIRED_CHECK_MISSING"}
            reasons.append("REQUIRED_CHECK_MISSING")
        elif c.get("head_sha") != head:
            checks_out[name] = {"state": "WRONG_HEAD", "reason": "REQUIRED_CHECK_NOT_ON_EXACT_HEAD",
                                "head_sha": c.get("head_sha")}
            reasons.append("REQUIRED_CHECK_NOT_ON_EXACT_HEAD")
        elif c.get("conclusion") != "success":
            checks_out[name] = {"state": str(c.get("conclusion") or "pending").upper(),
                                "reason": "REQUIRED_CHECK_NOT_GREEN"}
            reasons.append("REQUIRED_CHECK_NOT_GREEN")
        else:
            checks_out[name] = {"state": "SUCCESS", "head_sha": head}
    return {
        "number": pr.get("number"),
        "head_sha": head,
        "eligible": not reasons,
        "reasons": sorted(set(reasons)),
        "approval": approval,
        "checks": checks_out,
    }


def plan_batch(prs: Iterable[Mapping[str, Any]], required_checks: Iterable[str], *,
               max_batch: int = 5) -> dict[str, Any]:
    req = list(required_checks)
    evaluated = [pr_eligibility(pr, req) for pr in prs]
    eligible = [e for e in evaluated if e["eligible"]]
    eligible.sort(key=lambda e: (e["number"] or 0))
    return {
        "batched": eligible[:max_batch],
        "deferred": eligible[max_batch:],
        "rejected": [e for e in evaluated if not e["eligible"]],
        "required_checks": req,
    }


def evaluate_merge_group(merge_group: Mapping[str, Any], *, current_target_sha: str,
                         required_checks: Iterable[str]) -> dict[str, Any]:
    """A merge group is valid only if built on the live target base and every
    required workflow check is green on the merge-group SHA itself."""
    base = merge_group.get("base_sha")
    head = merge_group.get("head_sha")
    if base != current_target_sha:
        raise Refused("MERGE_GROUP_BASE_STALE", f"group base {base} != target {current_target_sha}")
    per: dict[str, str] = {}
    bad = False
    for name in required_checks:
        c = (merge_group.get("checks") or {}).get(name)
        if c is None or c.get("head_sha") != head:
            per[name] = "MISSING"
            bad = True
        elif c.get("conclusion") != "success":
            per[name] = str(c.get("conclusion") or "pending").upper()
            bad = True
        else:
            per[name] = "SUCCESS"
    if bad:
        err = Refused("MERGE_GROUP_CHECKS_NOT_GREEN", json.dumps(per, sort_keys=True))
        err.checks = per  # type: ignore[attr-defined]
        raise err
    return {"base_sha": base, "head_sha": head, "checks": per}


# =============================================================================
# P5 delayed authorization (expiry + revalidation)
# =============================================================================
def revalidate_authorization(auth: Mapping[str, Any], *, current_target_sha: str, candidate_head_sha: str,
                             now: Optional[datetime] = None) -> dict[str, Any]:
    now = now or _now()
    exp = parse_ts(auth.get("authorization_expires_at"))
    if exp is None:
        raise Refused("STALE_AUTHORIZATION", "NO_EXPIRY")
    if now >= exp:
        raise Refused("STALE_AUTHORIZATION", f"EXPIRED at {iso(exp)}")
    if auth.get("target_base_sha") != current_target_sha:
        raise Refused("STALE_AUTHORIZATION", "BASE_DRIFT")
    if auth.get("candidate_head_sha") != candidate_head_sha:
        raise Refused("STALE_AUTHORIZATION", "HEAD_DRIFT")
    return {"state": "FRESH", "authorization_expires_at": iso(exp)}


# =============================================================================
# P2-P4 immutable candidate barrier
# =============================================================================
_IMMUTABLE_FIELDS = ("candidate_id", "repo", "target_base_sha", "candidate_head_sha", "merge_group_sha",
                     "batched_prs", "artifact_digests", "created_at")


class ReleaseLedger:
    """Append-only candidate ledger. Immutable fields are frozen by digest."""

    def __init__(self, doc: Optional[Mapping[str, Any]] = None) -> None:
        doc = doc or {}
        self.candidates: dict[str, dict[str, Any]] = {c["candidate_id"]: dict(c) for c in doc.get("candidates", [])}
        self.events: list[dict[str, Any]] = list(doc.get("events", []))
        self.active_promotion: Optional[str] = doc.get("active_promotion")
        self.last_verified: Optional[str] = doc.get("last_verified")

    def to_doc(self) -> dict[str, Any]:
        return {"schema": LEDGER_SCHEMA, "candidates": list(self.candidates.values()), "events": self.events,
                "active_promotion": self.active_promotion, "last_verified": self.last_verified}

    # -- helpers --
    def _event(self, kind: str, candidate_id: str, now: datetime, **extra: Any) -> None:
        self.events.append({"at": iso(now), "event": kind, "candidate_id": candidate_id, **extra})

    def _get(self, candidate_id: str) -> dict[str, Any]:
        c = self.candidates.get(candidate_id)
        if c is None:
            raise Refused("CANDIDATE_UNKNOWN", candidate_id)
        if c["immutable_digest"] != digest({k: c[k] for k in _IMMUTABLE_FIELDS}):
            raise Refused("CANDIDATE_IMMUTABLE", f"{candidate_id} immutable fields changed")
        return c

    def _set_state(self, c: dict[str, Any], state: str, now: datetime, **extra: Any) -> None:
        if c["state"] in TERMINAL_STATES:
            raise Refused("CANDIDATE_IMMUTABLE", f"{c['candidate_id']} already terminal {c['state']}")
        c["state"] = state
        c["state_changed_at"] = iso(now)
        c.update(extra)
        self._event(state, c["candidate_id"], now, **extra)

    # -- record --
    def record_candidate(self, *, repo: str, target_base_sha: str, candidate_head_sha: str, merge_group_sha: str,
                         batched_prs: list[int], artifact_digests: Mapping[str, str],
                         now: Optional[datetime] = None) -> dict[str, Any]:
        now = now or _now()
        for name, value in (("target_base_sha", target_base_sha), ("candidate_head_sha", candidate_head_sha),
                            ("merge_group_sha", merge_group_sha)):
            _require_sha(value, name)
        frozen = {
            "repo": repo,
            "target_base_sha": target_base_sha,
            "candidate_head_sha": candidate_head_sha,
            "merge_group_sha": merge_group_sha,
            "batched_prs": sorted(int(n) for n in batched_prs),
            "artifact_digests": dict(sorted(artifact_digests.items())),
            "created_at": iso(now),
        }
        cid = "cand-" + hashlib.sha256(canonical({k: v for k, v in frozen.items() if k != "created_at"})).hexdigest()[:16]
        if cid in self.candidates:
            existing = self._get(cid)
            return existing  # idempotent: same immutable inputs, same candidate
        frozen["candidate_id"] = cid
        rec = dict(frozen)
        rec["immutable_digest"] = digest({k: frozen[k] for k in _IMMUTABLE_FIELDS})
        rec["state"] = QUEUED
        rec["superseded_by"] = None
        rec["publisher"] = None
        rec["execution_proof"] = None
        self.candidates[cid] = rec
        self._event("RECORDED", cid, now)
        # A newer candidate on the same repo supersedes any older one that has not
        # started promotion. Superseded is NOT failed; the pointer is kept.
        for other in self.candidates.values():
            if other is rec or other["repo"] != repo:
                continue
            if other["state"] in (QUEUED, TESTING, PASSED):
                self._set_state(other, SUPERSEDED, now, superseded_by=cid)
        return rec

    def mark_tested(self, candidate_id: str, *, passed: bool, cancelled: bool = False,
                    now: Optional[datetime] = None) -> dict[str, Any]:
        now = now or _now()
        c = self._get(candidate_id)
        if c["state"] == SUPERSEDED:
            raise Refused("CANDIDATE_SUPERSEDED", f"superseded_by {c['superseded_by']}")
        if cancelled:
            # A cancelled run says nothing about correctness: CANCELLED, not FAILED.
            self._set_state(c, CANCELLED, now)
        else:
            self._set_state(c, PASSED if passed else FAILED, now)
        return c

    def record_publisher(self, candidate_id: str, *, conclusion: str, artifact_digests: Mapping[str, str],
                         run_id: Any = None, now: Optional[datetime] = None) -> dict[str, Any]:
        now = now or _now()
        c = self._get(candidate_id)
        conc = str(conclusion).lower()
        c["publisher"] = {"conclusion": conc, "artifact_digests": dict(sorted(artifact_digests.items())),
                          "run_id": run_id, "at": iso(now)}
        self._event("PUBLISHER_" + conc.upper(), candidate_id, now, run_id=run_id)
        return c

    def begin_promotion(self, candidate_id: str, *, operator: Mapping[str, Any], registry: OperatorRegistry,
                        authorization: Mapping[str, Any], current_target_sha: str,
                        served_runtime_sha: Optional[str], now: Optional[datetime] = None) -> dict[str, Any]:
        now = now or _now()
        op = registry.verify_action(operator["operator_id"], operator["key_id"],
                                    {"action": "promote", "candidate_id": candidate_id},
                                    operator["signature_b64"], now=now)
        c = self._get(candidate_id)
        if c["state"] == SUPERSEDED:
            raise Refused("CANDIDATE_SUPERSEDED", f"superseded_by {c['superseded_by']}")
        if self.active_promotion is not None and self.active_promotion != candidate_id:
            raise Refused("OVERLAPPING_DEPLOY_BLOCKED", f"{self.active_promotion} awaits parity/proof")
        if c["state"] != PASSED:
            raise Refused("CANDIDATE_NOT_PASSED", c["state"])
        # The runtime must still serve the last verified candidate; otherwise the
        # estate rolled back (or drifted) and the barrier refuses the next promotion.
        if self.last_verified is not None:
            prev = self.candidates[self.last_verified]
            expected = prev["merge_group_sha"]
            if served_runtime_sha != expected:
                older = {x["merge_group_sha"] for x in self.candidates.values()
                         if x["state"] == VERIFIED or x.get("ever_verified")} - {expected}
                if served_runtime_sha in older or served_runtime_sha == prev["target_base_sha"]:
                    raise Refused("RUNTIME_ROLLBACK_DETECTED", f"served {served_runtime_sha} != verified {expected}")
                raise Refused("RUNTIME_PARITY_MISMATCH", f"served {served_runtime_sha} != verified {expected}")
        revalidate_authorization(authorization, current_target_sha=current_target_sha,
                                 candidate_head_sha=c["candidate_head_sha"], now=now)
        pub = c.get("publisher")
        if pub is None:
            raise Refused("PUBLISHER_PROOF_MISSING", candidate_id)
        if pub["conclusion"] == "cancelled":
            raise Refused("PUBLISHER_CANCELLED", f"run {pub.get('run_id')}")
        if pub["conclusion"] != "success":
            raise Refused("PUBLISHER_FAILED", pub["conclusion"])
        if pub["artifact_digests"] != c["artifact_digests"]:
            raise Refused("ARTIFACT_DIGEST_MISMATCH", candidate_id)
        self.active_promotion = candidate_id
        self._set_state(c, PROMOTING, now, promoted_by=op)
        return c

    def verify_barrier(self, candidate_id: str, *, source_head_sha: str, served_runtime_sha: Optional[str],
                       execution_receipt: Optional[Mapping[str, Any]], max_proof_age_s: int = 3600,
                       now: Optional[datetime] = None) -> dict[str, Any]:
        """Release the barrier only with source+runtime parity and a fresh, bound execution proof."""
        now = now or _now()
        c = self._get(candidate_id)
        if c["state"] != PROMOTING:
            raise Refused("CANDIDATE_NOT_PASSED", f"state {c['state']}")
        want = c["merge_group_sha"]
        if source_head_sha != want:
            raise Refused("SOURCE_PARITY_MISMATCH", f"source {source_head_sha} != candidate {want}")
        if served_runtime_sha != want:
            older = {x["merge_group_sha"] for x in self.candidates.values() if x.get("ever_verified")}
            if served_runtime_sha in older or served_runtime_sha == c["target_base_sha"]:
                raise Refused("RUNTIME_ROLLBACK_DETECTED", f"served {served_runtime_sha}")
            raise Refused("RUNTIME_PARITY_MISMATCH", f"served {served_runtime_sha} != {want}")
        check_execution_proof(execution_receipt, candidate_sha=want, runtime_sha=served_runtime_sha,
                              max_age_s=max_proof_age_s, now=now)
        c["execution_proof"] = {"digest": execution_receipt["digest"], "observed_at": execution_receipt["observed_at"]}
        self._set_state(c, VERIFIED, now, ever_verified=True)
        self.active_promotion = None
        self.last_verified = candidate_id
        return c

    def abort_promotion(self, candidate_id: str, *, cancelled: bool, now: Optional[datetime] = None) -> dict[str, Any]:
        """Deploy cancelled -> CANCELLED; deploy failed -> FAILED. Either frees the slot."""
        now = now or _now()
        c = self._get(candidate_id)
        self._set_state(c, CANCELLED if cancelled else FAILED, now)
        if self.active_promotion == candidate_id:
            self.active_promotion = None
        return c


def make_execution_receipt(*, candidate_sha: str, runtime_sha: str, observed_at: str,
                           probe: str = "healthz+smoke") -> dict[str, Any]:
    body = {"candidate_sha": candidate_sha, "runtime_sha": runtime_sha, "observed_at": observed_at, "probe": probe}
    return {**body, "digest": digest(body)}


def check_execution_proof(receipt: Optional[Mapping[str, Any]], *, candidate_sha: str, runtime_sha: Optional[str],
                          max_age_s: int, now: Optional[datetime] = None) -> None:
    now = now or _now()
    if not receipt:
        raise Refused("EXECUTION_PROOF_MISSING", "no receipt")
    body = {k: receipt.get(k) for k in ("candidate_sha", "runtime_sha", "observed_at", "probe")}
    if receipt.get("digest") != digest(body):
        raise Refused("EXECUTION_PROOF_MISMATCH", "receipt digest does not match its body")
    if body["candidate_sha"] != candidate_sha or body["runtime_sha"] != runtime_sha:
        raise Refused("EXECUTION_PROOF_MISMATCH", "receipt bound to another revision")
    at = parse_ts(body["observed_at"])
    if at is None or (now - at).total_seconds() > max_age_s or at > now:
        raise Refused("EXECUTION_PROOF_STALE", str(body["observed_at"]))


# =============================================================================
# Workflow contract lint (merge_group + queue:max rule)
# =============================================================================
def _on_block(doc: Mapping[str, Any]) -> Any:
    # PyYAML parses a bare `on:` key as boolean True.
    return doc.get("on", doc.get(True))


def _concurrency_blocks(doc: Mapping[str, Any]) -> list[tuple[str, Any]]:
    out = [("workflow", doc.get("concurrency"))]
    for jid, job in (doc.get("jobs") or {}).items():
        if isinstance(job, Mapping):
            out.append((f"jobs.{jid}", job.get("concurrency")))
    return [(w, c) for w, c in out if c is not None]


REVALIDATION_MARKER = "a11oy_release_admission.py revalidate"


def is_delayed_authorization(doc: Mapping[str, Any], text: str, declared: bool) -> bool:
    if declared:
        return True
    for job in (doc.get("jobs") or {}).values():
        if isinstance(job, Mapping) and job.get("environment"):
            return True
    return "authorization_expires_at" in text


def lint_workflow(path: str, text: str, *, required: bool, declared_delayed: bool) -> list[str]:
    import yaml  # PyYAML; CI already installs it for workflow tests

    problems: list[str] = []
    doc = yaml.safe_load(text) or {}
    on = _on_block(doc) or {}
    if required:
        if not isinstance(on, Mapping) or "merge_group" not in on:
            problems.append(f"{path}: required check workflow lacks merge_group trigger")
        else:
            mg = on.get("merge_group") or {}
            if not isinstance(mg, Mapping) or list(mg.get("types") or []) != ["checks_requested"]:
                problems.append(f"{path}: merge_group must declare types: [checks_requested]")
        if isinstance(on, Mapping) and "pull_request" not in on:
            problems.append(f"{path}: required check workflow lacks pull_request trigger")
        for where, conc in _concurrency_blocks(doc):
            if isinstance(conc, Mapping) and conc.get("cancel-in-progress") is True:
                problems.append(f"{path}: {where} cancel-in-progress: true would cancel merge_group checks; "
                                "gate it with github.event_name != 'merge_group'")
    delayed = is_delayed_authorization(doc, text, declared_delayed)
    for where, conc in _concurrency_blocks(doc):
        if isinstance(conc, Mapping) and str(conc.get("queue", "")).strip().lower() == "max" and delayed:
            if REVALIDATION_MARKER not in text or "authorization_expires_at" not in text:
                problems.append(f"{path}: {where} uses queue: max on a delayed authorization job without "
                                "expiry + revalidation (STALE_AUTHORIZATION guard)")
    return problems


def lint_repo(root: str | Path, config: Mapping[str, Any]) -> list[str]:
    root = Path(root)
    wf_dir = root / ".github" / "workflows"
    required = set(config.get("required_workflows") or [])
    declared = set(config.get("delayed_authorization_workflows") or [])
    problems: list[str] = []
    for name in sorted(required - {p.name for p in wf_dir.glob("*.y*ml")}):
        problems.append(f".github/workflows/{name}: required workflow missing")
    for p in sorted(wf_dir.glob("*.y*ml")):
        text = p.read_text(encoding="utf-8")
        try:
            problems += lint_workflow(f".github/workflows/{p.name}", text, required=p.name in required,
                                      declared_delayed=p.name in declared)
        except Exception as exc:  # unparsable YAML is a contract failure for required ones only
            if p.name in required or p.name in declared:
                problems.append(f".github/workflows/{p.name}: unparsable ({type(exc).__name__})")
    return problems


# =============================================================================
# Status producer (P0-P6), read-only
# =============================================================================
def load_config(root: str | Path) -> dict[str, Any]:
    p = Path(root) / "config" / "release-admission.v1.json"
    return json.loads(p.read_text(encoding="utf-8")) if p.is_file() else {}


def build_status(*, config: Mapping[str, Any], ledger_doc: Optional[Mapping[str, Any]],
                 registry_doc: Optional[Mapping[str, Any]], lint_problems: Optional[list[str]] = None,
                 now: Optional[datetime] = None) -> dict[str, Any]:
    now = now or _now()
    ledger = ReleaseLedger(ledger_doc) if ledger_doc else None
    registry = OperatorRegistry.from_doc(registry_doc)

    operators = []
    for op in registry.operators.values():
        try:
            registry.verify_identity(op["operator_id"], None, now=now)
            state = "ACTIVE"
        except Refused as r:
            state = r.reason
        operators.append({"operator_id": op["operator_id"], "state": state,
                          "keys": [{"key_id": k["key_id"], "fingerprint": k["fingerprint"], "status": k["status"],
                                    "not_after": k.get("not_after")} for k in op["keys"]]})

    candidates = list(ledger.candidates.values()) if ledger else []
    events = ledger.events[-50:] if ledger else []
    active = ledger.active_promotion if ledger else None

    def gate(gid: str, title: str, label: str, why: str) -> dict[str, Any]:
        return {"id": gid, "title": title, "label": label, "reason": why}

    gates = []
    if not registry.operators:
        gates.append(gate("P0", "Operator lifecycle", "NOT_RUN", "No operator registered; every admission refuses OPERATOR_UNVERIFIED."))
    elif any(o["state"] == "ACTIVE" for o in operators):
        gates.append(gate("P0", "Operator lifecycle", "READY", "At least one active operator with a valid key window."))
    else:
        gates.append(gate("P0", "Operator lifecycle", "BLOCKED", "No active operator (revoked or expired)."))
    if lint_problems is None:
        gates.append(gate("P1", "Release train + merge_group contract", "NOT_RUN", "Workflow lint not run in this process."))
    elif lint_problems:
        gates.append(gate("P1", "Release train + merge_group contract", "BLOCKED", f"{len(lint_problems)} workflow contract problem(s)."))
    else:
        gates.append(gate("P1", "Release train + merge_group contract", "READY", "Required workflows trigger on merge_group checks_requested; no unguarded queue: max."))
    if not candidates:
        for gid, title in (("P2", "Immutable candidate + source/runtime parity"), ("P3", "Execution proof"),
                           ("P4", "Publisher proof"), ("P5", "Delayed authorization freshness")):
            gates.append(gate(gid, title, "NOT_RUN", "No candidate recorded."))
    else:
        verified = [c for c in candidates if c["state"] == VERIFIED]
        gates.append(gate("P2", "Immutable candidate + source/runtime parity",
                          "HOLD" if active else ("READY" if verified else "NOT_RUN"),
                          f"Active promotion {active} awaits parity/proof." if active else
                          ("Last verified candidate matched source and runtime." if verified else "No verified candidate.")))
        gates.append(gate("P3", "Execution proof", "READY" if verified and not active else ("HOLD" if active else "NOT_RUN"),
                          "Bound execution receipt recorded." if verified else "No execution receipt yet."))
        pubs = [c.get("publisher") for c in candidates if c.get("publisher")]
        last_pub = pubs[-1] if pubs else None
        if last_pub is None:
            gates.append(gate("P4", "Publisher proof", "NOT_RUN", "No publisher run recorded."))
        elif last_pub["conclusion"] == "success":
            gates.append(gate("P4", "Publisher proof", "READY", "Last publisher succeeded with recorded digests."))
        elif last_pub["conclusion"] == "cancelled":
            gates.append(gate("P4", "Publisher proof", "HOLD", "Last publisher was CANCELLED (not failed); barrier held."))
        else:
            gates.append(gate("P4", "Publisher proof", "BLOCKED", f"Last publisher {last_pub['conclusion']}."))
        gates.append(gate("P5", "Delayed authorization freshness", "HOLD",
                          "Authorizations are revalidated at promotion time; none is pre-trusted."))
    gates.append(gate("P6", "Native GitHub merge queue on main", "HOLD",
                      "Requires a repo ruleset/branch protection on main; off until the owner's named yes."))

    return {
        "ok": True,
        "schema": SCHEMA,
        "generated_at": iso(now),
        "evidence_label": "OBSERVED_LEDGER" if ledger else "NOT_RUN",
        "states": list(STATES),
        "reasons": list(REASONS),
        "operators": operators,
        "release_train": {
            "required_checks": list(config.get("required_checks") or []),
            "required_workflows": list(config.get("required_workflows") or []),
            "merge_group_trigger": "merge_group: { types: [checks_requested] }",
            "queue": [c for c in candidates if c["state"] in (QUEUED, TESTING, PASSED)],
        },
        "barrier": {
            "active_promotion": active,
            "last_verified": ledger.last_verified if ledger else None,
            "candidates": candidates,
        },
        "events": events,
        "gates": gates,
        "workflow_lint": lint_problems,
    }


def _read_json(path: Optional[str]) -> Optional[dict[str, Any]]:
    if not path:
        return None
    p = Path(path)
    if not p.is_file():
        return None
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


_P1_CONFIG = "config/release-admission.v1.json"
_P1_WORKFLOWS = ".github/workflows"
_P1_CONTRACT = "release-admission-contract.yml"


def _p1_tree(root: Path) -> dict[str, str]:
    """Pin the local CI inputs once, before registering the read-only endpoint.

    A packaged runtime without source cannot infer P1 from a config or an
    arbitrary subset of workflows. Git must not fetch missing objects.
    """
    import subprocess

    if not (root / ".git").exists() or not (root / _P1_WORKFLOWS).is_dir():
        return {}

    def git(*args: str) -> bytes:
        return subprocess.check_output(
            ["git", "--no-replace-objects", *args], cwd=root, timeout=3, stderr=subprocess.DEVNULL,
            env={"PATH": os.defpath, "GIT_ALLOW_PROTOCOL": "", "GIT_NO_LAZY_FETCH": "1",
                 "GIT_OPTIONAL_LOCKS": "0", "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": os.devnull},
        )

    try:
        revision = git("rev-parse", "--verify", "HEAD").decode("ascii").strip()
        if not re.fullmatch("[0-9a-f]{40}", revision) or any(
            os.getenv(key, revision) != revision for key in ("SZL_GIT_SHA", "A11OY_GIT_SHA")
        ):
            return {}
        tree = {}
        for entry in git("ls-tree", "-rz", revision, "--", _P1_CONFIG, _P1_WORKFLOWS).split(b"\0"):
            if not entry:
                continue
            meta, name = entry.decode("utf-8").split("\t", 1)
            if name != _P1_CONFIG and not name.endswith((".yaml", ".yml")):
                continue
            mode, kind, oid = meta.split()
            if mode not in ("100644", "100755") or kind != "blob":
                return {}
            tree[name] = oid
        return tree
    except (OSError, ValueError, subprocess.SubprocessError):
        return {}


def _p1_config(raw: bytes) -> dict[str, Any]:
    def unique(pairs):
        values = dict(pairs)
        if len(values) != len(pairs):
            raise ValueError
        return values

    cfg = json.loads(raw, object_pairs_hook=unique)
    if not isinstance(cfg, dict) or cfg.get("schema") != "szl.release-admission.config.v1":
        raise ValueError
    for key in ("required_workflows", "required_checks", "delayed_authorization_workflows"):
        rows = cfg.get(key)
        if not isinstance(rows, list) or (not rows and key != "delayed_authorization_workflows"):
            raise ValueError
        if any(not isinstance(s, str) or not s or s.strip() != s or not s.isprintable()
               or (key != "required_checks" and not re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_.-]*\.ya?ml", s))
               for s in rows) or len(rows) != len(set(rows)):
            raise ValueError
    queue = cfg.get("native_merge_queue")
    if (not isinstance(queue, dict) or type(queue.get("enabled")) is not bool
            or queue.get("owner_gate") is not True or not isinstance(queue.get("requires"), str)
            or not queue["requires"].strip() or len(cfg["required_checks"]) < 3):
        raise ValueError
    if _P1_CONTRACT not in cfg["required_workflows"] or any(
        type(cfg.get(k)) is not int or cfg[k] < 1 for k in ("max_batch", "max_execution_proof_age_s")
    ):
        raise ValueError
    return cfg


def _p1_read(path: Path, limit: int) -> bytes:
    if path.is_symlink() or not path.is_file():
        raise OSError
    with path.open("rb") as stream:
        raw = stream.read(limit + 1)
    if len(raw) > limit:
        raise OSError
    return raw


def _p1_status(root: Path, tree: Mapping[str, str]) -> tuple[dict, Optional[list[str]]]:
    try:
        if (root / "config").is_symlink():
            return {}, None
        raw = _p1_read(root / _P1_CONFIG, 65536)
        cfg = _p1_config(raw)
    except OSError:
        return {}, None
    except (ValueError, RecursionError):
        return {}, ["INVALID_WORKFLOW_CONFIGURATION"]
    directory = root / _P1_WORKFLOWS
    if not tree or (root / ".github").is_symlink() or directory.is_symlink():
        return cfg, None
    try:
        names = {p.name for p in directory.iterdir() if p.suffix in (".yaml", ".yml")}
        expected = set(cfg["required_workflows"] + cfg["delayed_authorization_workflows"])
        if not expected <= names or len(names) > 1024:
            return cfg, None
        files = {_P1_CONFIG: raw}
        remaining = 8 * 1024 * 1024
        for name in sorted(names):
            data = _p1_read(directory / name, min(remaining, 1024 * 1024))
            files[f"{_P1_WORKFLOWS}/{name}"] = data
            remaining -= len(data)
        # Compare the exact bytes supplied to the linter, even on a cache hit.
        observed = {path: hashlib.sha1(b"blob %d\0" % len(data) + data, usedforsecurity=False).hexdigest()
                    for path, data in files.items()}
        if observed != tree:
            return cfg, None
        return cfg, _p1_lint(tuple(files.items()))
    except (OSError, ImportError):
        return cfg, None


@lru_cache(maxsize=1)
def _p1_lint(inputs: tuple[tuple[str, bytes], ...]) -> list[str]:
    import yaml

    files = dict(inputs)
    cfg = _p1_config(files.pop(_P1_CONFIG))
    problems = []
    for path, raw in files.items():
        name = Path(path).name
        try:
            text = raw.decode("utf-8")
            required = name in cfg["required_workflows"]
            if required:
                jobs = yaml.safe_load(text)["jobs"]
                if not isinstance(jobs, dict) or not jobs or any(
                    not isinstance(job, dict) or not (job.get("steps") or job.get("uses"))
                    for job in jobs.values()
                ):
                    return ["INVALID_WORKFLOW_JOBS"]
                if name == _P1_CONTRACT and [job.get("name") for job in jobs.values()] != cfg["required_checks"]:
                    return ["WORKFLOW_CHECKS_MISMATCH"]
            findings = lint_workflow(path, text, required=required,
                                     declared_delayed=name in cfg["delayed_authorization_workflows"])
            problems.extend("WORKFLOW_CONTRACT_VIOLATION" for _ in findings)
        except (yaml.YAMLError, AttributeError, KeyError, TypeError, ValueError, RecursionError):
            return ["INVALID_WORKFLOW_SOURCE"]
    return problems


def register(app: Any, *, root: Optional[str | Path] = None, ledger_path_fn: Optional[Callable[[], Optional[str]]] = None,
             registry_path_fn: Optional[Callable[[], Optional[str]]] = None, pages_dir: Optional[Path] = None) -> dict[str, str]:
    """Register the read-only status route and the console page. No write routes."""
    from fastapi.responses import FileResponse, JSONResponse, Response

    root = Path(root or Path(__file__).resolve().parent)
    ledger_path_fn = ledger_path_fn or (lambda: os.environ.get("A11OY_RELEASE_ADMISSION_LEDGER"))
    registry_path_fn = registry_path_fn or (lambda: os.environ.get("A11OY_RELEASE_ADMISSION_OPERATORS"))
    pages = Path(pages_dir or (root / "pages"))

    tree = _p1_tree(root)

    def _status() -> Response:
        cfg, problems = _p1_status(root, tree)
        body = build_status(config=cfg, ledger_doc=_read_json(ledger_path_fn()),
                            registry_doc=_read_json(registry_path_fn()), lint_problems=problems)
        return JSONResponse(body, headers={"cache-control": "no-store"})

    async def _page() -> Response:
        f = pages / "release-admission.html"
        if f.is_file():
            return FileResponse(f, media_type="text/html")
        return JSONResponse({"ok": False, "reason": "PAGE_NOT_SHIPPED"}, status_code=404)

    app.add_api_route(ROUTE, _status, methods=["GET"], include_in_schema=False)
    app.add_api_route(PAGE_ROUTE, _page, methods=["GET", "HEAD"], include_in_schema=False)
    return {"route": ROUTE, "page": PAGE_ROUTE}


# =============================================================================
# CLI (used by the workflow)
# =============================================================================
def main(argv: Optional[list[str]] = None) -> int:
    import argparse

    ap = argparse.ArgumentParser(prog="a11oy_release_admission.py")
    sub = ap.add_subparsers(dest="cmd", required=True)
    lw = sub.add_parser("lint-workflows")
    lw.add_argument("--root", default=".")
    rv = sub.add_parser("revalidate")
    rv.add_argument("--authorization", required=True)
    rv.add_argument("--target-base-sha", required=True)
    rv.add_argument("--candidate-head-sha", required=True)
    st = sub.add_parser("status")
    st.add_argument("--root", default=".")
    st.add_argument("--ledger")
    st.add_argument("--operators")
    a = ap.parse_args(argv)
    if a.cmd == "lint-workflows":
        problems = lint_repo(a.root, load_config(a.root))
        for line in problems:
            print("CONTRACT_FAIL", line)
        print(json.dumps({"workflow_contract": "PASS" if not problems else "FAIL", "problems": len(problems)}))
        return 1 if problems else 0
    if a.cmd == "revalidate":
        auth = _read_json(a.authorization)
        try:
            out = revalidate_authorization(auth or {}, current_target_sha=a.target_base_sha,
                                           candidate_head_sha=a.candidate_head_sha)
        except Refused as r:
            print(json.dumps({"state": "REFUSED", "reason": r.reason, "detail": r.detail}))
            return 3
        print(json.dumps(out))
        return 0
    root = a.root
    body = build_status(config=load_config(root), ledger_doc=_read_json(a.ledger), registry_doc=_read_json(a.operators),
                        lint_problems=lint_repo(root, load_config(root)))
    print(json.dumps(body, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    sys.exit(main())
