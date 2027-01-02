"""Read-only release reconciliation over verified public registry records.

Taxonomy home: provenance/services.  This module deliberately has no HTTP,
storage, signer, or effector dependencies.  A production caller supplies a
 signed DSSE registry envelope; the envelope and every service record are
 digest-bound before any graph node is emitted.

The committed A11oy release manifest is a placeholder, not a release evidence
registry.  This module therefore fails closed when no verified registry snapshot
is configured.  Test fixtures are synthetic and are never used by the route.
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit


REGISTRY_ENV = "SZL_RELEASE_REGISTRY_PATH"
DEFAULT_REGISTRY_NAME = "release-registry.json"
REGISTRY_ENVELOPE_SCHEMA = "szl.release-registry-envelope/v1"
REGISTRY_PAYLOAD_SCHEMA = "szl.release-registry-payload/v1"
REGISTRY_SCHEMA = "szl.release-registry/v1"
RECONCILIATION_KIND = "szl.release-reconciliation/v1"
STAGES = ("BUILD", "PUBLISH", "DEPLOY", "VERIFY")
REASON_CODES = frozenset({
    "PRODUCTION_READY",
    "PUBLICATION_LAG",
    "INTEGRITY_FAILURE",
    "NOT_READY",
    "STALE",
    "DENIED",
    "ROLLBACK_BLOCKED",
    "REGISTRY_UNAVAILABLE",
    "INVALID_PAGINATION",
    "REGISTRY_INVALID",
    "REGISTRY_VERIFICATION_FAILED",
    "REGISTRY_RECORD_INVALID",
    "REGISTRY_RECORD_UNVERIFIED",
    "REGISTRY_DIGEST_MISMATCH",
    "NO_VERIFIED_RECORDS",
    "OBSERVED_REVISION_UNKNOWN",
    "ARTIFACT_HASH_UNKNOWN",
    "PUBLISHER_UNKNOWN",
    "UPSTREAM_STATUS_UNKNOWN",
    "ROLLBACK_STATUS_UNKNOWN",
    "BUILD_STATUS_UNKNOWN",
    "FRESHNESS_UNKNOWN",
    "VERIFICATION_INCOMPLETE",
    "RECONCILIATION_REQUIRED",
    "RELEASE_CONFLICT",
    "RELEASE_CONFLICT_UNKNOWN",
    "STABLE_CONTENT_UNKNOWN",
    "RELEASE_IDENTITY_UNKNOWN",
    "PUBLICATION_DIFFERENCES_INVALID",
    "REVISION_RELATION_UNKNOWN",
})
class PaginationError(ValueError):
    """A caller-supplied pagination value is outside the bounded contract."""


MAX_REGISTRY_BYTES = 2 * 1024 * 1024
MAX_REGISTRY_RECORDS = 200
_MAX_LINK_CHARS = 2048
_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
_REVISION_RE = re.compile(r"^[0-9a-f]{40}$")
_SERVICE_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._/-]{0,127}$")
_REVISION_RELATIONS = frozenset({"same", "older", "newer", "diverged", "different"})
_PROVENANCE_KINDS = frozenset({"SLSA", "SIGSTORE", "GITHUB", "DSSE"})
_VOLATILE_DIFFERENCE_FIELDS = frozenset({
    "observed_hub_revision_before_binding",
    "hub_files",
    "runtime.inference.latency_ms",
    "runtime.inference.p50_latency_ms",
    "runtime.memory.value",
})


def _canonical(value: Any) -> bytes:
    return json.dumps(
        value,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
        allow_nan=False,
    ).encode("utf-8")


def _digest(value: Any) -> str:
    return hashlib.sha256(_canonical(value)).hexdigest()


def _coerce_now(value: Any = None) -> datetime:
    if value is None:
        return datetime.now(timezone.utc)
    if isinstance(value, datetime):
        parsed = value
    elif isinstance(value, str):
        parsed = _timestamp(value)
        if parsed is None:
            raise ValueError("now must be an ISO-8601 timestamp with timezone")
    else:
        raise ValueError("now must be a datetime or ISO-8601 timestamp")
    if parsed.tzinfo is None:
        raise ValueError("now must include a timezone")
    return parsed.astimezone(timezone.utc)


def _timestamp(value: Any) -> datetime | None:
    if not isinstance(value, str) or not value.strip():
        return None
    text = value.strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        parsed = datetime.fromisoformat(text)
    except (ValueError, OverflowError):
        return None
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        return None
    return parsed.astimezone(timezone.utc)


def _iso(value: datetime) -> str:
    return value.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


def _link(value: Any) -> str | None:
    if not isinstance(value, str) or not value or len(value) > _MAX_LINK_CHARS:
        return None
    if any(char.isspace() or ord(char) < 32 for char in value):
        return None
    try:
        parsed = urlsplit(value)
    except ValueError:
        return None
    if parsed.scheme != "https" or not parsed.netloc or parsed.username or parsed.password:
        return None
    return value


def _revision(value: Any) -> str | None:
    if isinstance(value, str) and _REVISION_RE.fullmatch(value.lower()):
        return value.lower()
    return None


def _sha256(value: Any) -> str | None:
    if isinstance(value, str) and _SHA256_RE.fullmatch(value.lower()):
        return value.lower()
    return None


def _service(value: Any) -> str | None:
    if isinstance(value, str) and _SERVICE_RE.fullmatch(value):
        return value
    return None


def _text(value: Any, max_length: int = 256) -> str | None:
    if not isinstance(value, str) or not value.strip() or len(value) > max_length:
        return None
    text = value.strip()
    if any(ord(char) < 32 for char in text):
        return None
    return text


def _criteria(value: Any) -> list[str] | None:
    if not isinstance(value, list) or not value or len(value) > 100:
        return None
    result: list[str] = []
    for item in value:
        text = _text(item, 32)
        if text is None or text in result:
            return None
        result.append(text)
    return result


def _unique_pairs(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate JSON object key")
        result[key] = value
    return result


def _nonfinite_json(value: str) -> None:
    raise ValueError("non-finite JSON number: " + value)


def _record_body(record: dict[str, Any]) -> dict[str, Any]:
    """Return the record body covered by registry_verification.record_sha256."""
    body = dict(record)
    verification = body.get("registry_verification")
    if isinstance(verification, dict):
        verification = dict(verification)
        verification.pop("record_sha256", None)
        body["registry_verification"] = verification
    return body


def record_digest(record: dict[str, Any]) -> str:
    """Digest the record body, excluding only the claimed digest field."""
    return _digest(_record_body(record))


def record_is_verified(record: Any) -> bool:
    """Whether a record has a valid approval and a matching registry digest."""
    if not isinstance(record, dict):
        return False
    if not _service(record.get("service")) or not _revision(record.get("expected_revision")):
        return False
    if not _link(record.get("evidence_link")):
        return False
    approval = record.get("approval")
    verification = record.get("registry_verification")
    if not isinstance(approval, dict) or not isinstance(verification, dict):
        return False
    if approval.get("status") != "APPROVED" or approval.get("visibility") != "public":
        return False
    if verification.get("status") != "VERIFIED":
        return False
    claimed = verification.get("record_sha256")
    if not isinstance(claimed, str) or not _SHA256_RE.fullmatch(claimed.lower()):
        return False
    return _sha256(claimed) == record_digest(record)


def _unknown_result(service: str, reason_code: str, detail: str) -> dict[str, Any]:
    return {
        "service": service,
        "registry_record_id": service,
        "revision": "UNKNOWN",
        "expected_revision": "UNKNOWN",
        "observed_revision": "UNKNOWN",
        "revision_match": None,
        "age": None,
        "age_seconds": None,
        "state": "UNKNOWN",
        "reason_code": reason_code,
        "reason": detail,
        "evidence_link": None,
        "freshness": {
            "state": "UNKNOWN",
            "observed_at": "UNKNOWN",
            "expires_at": "UNKNOWN",
            "last_successful_verification_at": "UNKNOWN",
        },
        "last_successful_verification": "UNKNOWN",
        "stages": {
            stage: {"state": "UNKNOWN", "revision": "UNKNOWN", "evidence_link": None}
            for stage in STAGES
        },
        "dependencies": [],
        "proofs": {"verified": "UNKNOWN"},
        "rollback": {"migration_compatible": None, "state": "UNKNOWN"},
        "idempotency": {
            "release_id": "UNKNOWN",
            "duplicate_publication": False,
            "replayed_release_ids": [],
            "side_effect": "NONE",
        },
        "evidence": [],
    }


def _stage_state(value: Any) -> str:
    if not isinstance(value, str):
        return "UNKNOWN"
    state = value.strip().upper()
    aliases = {
        "OK": "PASS",
        "SUCCESS": "PASS",
        "GREEN": "PASS",
        "PENDING": "NOT_READY",
        "RUNNING": "NOT_READY",
    }
    state = aliases.get(state, state)
    allowed = {"PASS", "FAIL", "DEGRADED", "STALE", "UNKNOWN", "DENIED", "NOT_READY"}
    return state if state in allowed else "UNKNOWN"


def _stages(record: dict[str, Any]) -> dict[str, Any]:
    raw = record.get("stages")
    raw = raw if isinstance(raw, dict) else {}
    result: dict[str, Any] = {}
    for name in STAGES:
        value = raw.get(name)
        value = value if isinstance(value, dict) else {}
        state = _stage_state(value.get("state"))
        revision = _revision(value.get("revision")) or "UNKNOWN"
        result[name] = {
            "state": state,
            "revision": revision or "UNKNOWN",
            "evidence_link": _link(value.get("evidence_link")),
        }
    return result


def _detailed_proof_status(proofs: Any) -> bool | None:
    if isinstance(proofs, list) and proofs:
        values = []
        for proof in proofs:
            if not isinstance(proof, dict):
                return False
            if "verified" in proof and not isinstance(proof.get("verified"), bool):
                return False
            if "state" in proof and not isinstance(proof.get("state"), str):
                return False
            verified = proof.get("verified")
            state = str(proof.get("state", "")).upper()
            if verified is False or state in {"FAIL", "FAILED", "DENIED", "STALE"}:
                values.append(False)
            elif verified is True or state in {"VERIFIED", "PASS"}:
                values.append(True)
            else:
                values.append(None)
        if any(value is False for value in values):
            return False
        if any(value is None for value in values):
            return None
        return all(values)
    if isinstance(proofs, dict) and proofs:
        values = []
        for proof in proofs.values():
            if isinstance(proof, dict):
                if "verified" in proof and not isinstance(proof.get("verified"), bool):
                    return False
                if "state" in proof and not isinstance(proof.get("state"), str):
                    return False
                verified = proof.get("verified")
                state = str(proof.get("state", "")).upper()
                if verified is False or state in {"FAIL", "FAILED", "DENIED", "STALE"}:
                    values.append(False)
                elif verified is True or state in {"VERIFIED", "PASS"}:
                    values.append(True)
                else:
                    values.append(None)
            elif proof is True:
                values.append(True)
            elif proof is False:
                values.append(False)
            else:
                values.append(None)
        if any(value is False for value in values):
            return False
        if any(value is None for value in values):
            return None
        return all(values)
    return None


def _proof_status(record: dict[str, Any]) -> bool | None:
    statuses: list[bool | None] = []
    if "proofs_verified" in record:
        value = record.get("proofs_verified")
        statuses.append(value if isinstance(value, bool) else None)
    detailed = _detailed_proof_status(record.get("proofs"))
    if "proofs" in record:
        # A present but unrecognized detailed proof is unknown evidence, not
        # permission to discard it and rely on the summary flag alone.
        statuses.append(detailed)
    if not statuses:
        return None
    if any(value is False for value in statuses):
        return False
    if any(value is None for value in statuses):
        return None
    return all(statuses)


def _rollback_status(record: dict[str, Any]) -> bool | None:
    statuses: list[bool | None] = []
    rollback = record.get("rollback")
    if isinstance(rollback, dict):
        recognized = False
        if "migration_compatible" in rollback:
            recognized = True
            value = rollback.get("migration_compatible")
            statuses.append(value if isinstance(value, bool) else None)
        if "state" in rollback:
            recognized = True
            raw_state = rollback.get("state")
            if not isinstance(raw_state, str):
                statuses.append(None)
            else:
                state = raw_state.upper()
                if state in {"ROLLBACK_BLOCKED", "INCOMPATIBLE", "FAIL", "FAILED"}:
                    statuses.append(False)
                elif state in {"COMPATIBLE", "PASS"}:
                    statuses.append(True)
                else:
                    # Unknown nested state is evidence failure, not compatibility.
                    statuses.append(None)
        if not recognized:
            statuses.append(None)
    if "rollback_migration_compatible" in record:
        value = record.get("rollback_migration_compatible")
        statuses.append(value if isinstance(value, bool) else None)
    if not statuses:
        return None
    if any(value is False for value in statuses):
        return False
    if any(value is None for value in statuses):
        return None
    return all(statuses)


def _accessibility_view(raw: Any) -> dict[str, Any] | None:
    if not isinstance(raw, dict):
        return None
    result = _text(raw.get("automated_result"), 16)
    result = result.upper() if result else None
    if result not in {"PASS", "FAIL"}:
        return None
    approved_at = _timestamp(raw.get("approved_at"))
    view = {
        "wcag_version": _text(raw.get("wcag_version"), 32),
        "criteria": _criteria(raw.get("criteria")),
        "automated_result": result,
        "automated_evidence_link": _link(raw.get("automated_evidence_link")),
        "manual_audit_link": _link(raw.get("manual_audit_link")),
        "monitoring_link": _link(raw.get("monitoring_link")),
        "owner": _text(raw.get("owner"), 128),
        "approved_by": _text(raw.get("approved_by"), 256),
        "approved_at": _iso(approved_at) if approved_at is not None else None,
    }
    required = (
        "wcag_version", "criteria", "automated_evidence_link", "manual_audit_link",
        "monitoring_link", "owner", "approved_by", "approved_at",
    )
    if any(view[key] is None for key in required):
        return None
    return view


def _accessibility_state(view: dict[str, Any] | None, current: datetime) -> str:
    if view is None:
        return "UNKNOWN"
    if view["automated_result"] == "FAIL":
        return "FAIL"
    approved_at = _timestamp(view["approved_at"])
    if approved_at is None or approved_at > current:
        return "UNKNOWN"
    return "PASS"


def _provenance_view(raw: Any) -> dict[str, Any] | None:
    if not isinstance(raw, dict) or not isinstance(raw.get("attestation"), dict):
        return None
    attestation = raw["attestation"]
    kind = _text(attestation.get("kind"), 32)
    kind = kind.upper() if kind else None
    if kind not in _PROVENANCE_KINDS:
        return None
    published_at = _timestamp(raw.get("published_at"))
    human_approved_at = _timestamp(raw.get("human_approved_at"))
    view = {
        "commit_sha": _revision(raw.get("commit_sha")),
        "artifact_sha256": _sha256(raw.get("artifact_sha256")),
        "attestation": {
            "kind": kind,
            "bundle_link": _link(attestation.get("bundle_link")),
            "bundle_sha256": _sha256(attestation.get("bundle_sha256")),
            "workflow_run_link": _link(attestation.get("workflow_run_link")),
            "sbom_sha256": _sha256(attestation.get("sbom_sha256")),
        },
        "published_by": _text(raw.get("published_by"), 256),
        "published_at": _iso(published_at) if published_at is not None else None,
        "human_approved_by": _text(raw.get("human_approved_by"), 256),
        "human_approved_at": _iso(human_approved_at) if human_approved_at is not None else None,
    }
    required = (
        "commit_sha", "artifact_sha256", "published_by", "published_at",
        "human_approved_by", "human_approved_at",
    )
    if any(view[key] is None for key in required):
        return None
    if any(value is None for value in view["attestation"].values()):
        return None
    return view


def _provenance_state(
    view: dict[str, Any] | None,
    expected: str,
    expected_hash: str,
    expected_publisher: str,
    current: datetime,
) -> str:
    if view is None:
        return "UNKNOWN"
    for key in ("published_at", "human_approved_at"):
        timestamp = _timestamp(view[key])
        if timestamp is None or timestamp > current:
            return "UNKNOWN"
    if expected == "UNKNOWN" or expected_hash == "UNKNOWN" or expected_publisher == "UNKNOWN":
        return "UNKNOWN"
    if view["commit_sha"] != expected or view["artifact_sha256"] != expected_hash:
        return "FAIL"
    if view["published_by"] != expected_publisher:
        return "DENIED"
    return "PASS"


def _publication_idempotency(record: dict[str, Any]) -> dict[str, Any]:
    receipts = record.get("publication_receipts")
    receipts = receipts if isinstance(receipts, list) else []
    release_id = record.get("release_id")
    if not isinstance(release_id, str) or not release_id:
        release_id = next(
            (receipt.get("release_id") for receipt in receipts
             if isinstance(receipt, dict) and isinstance(receipt.get("release_id"), str)),
            "UNKNOWN",
        )
    seen: set[str] = set()
    replayed: set[str] = set()
    for receipt in receipts:
        if not isinstance(receipt, dict):
            continue
        rid = receipt.get("release_id")
        if not isinstance(rid, str) or not rid:
            continue
        if rid in seen:
            replayed.add(rid)
        seen.add(rid)
    return {
        "release_id": release_id,
        "duplicate_publication": bool(replayed),
        "replayed_release_ids": sorted(replayed),
        "exact_byte_retry": record.get("exact_byte_readback_verified") is True and not record.get("publication_differences"),
        # Reconciliation is read-only by construction: replay never invokes an
        # effector and cannot create a second publication side effect.
        "side_effect": "NONE",
    }


def _volatile_difference(value: Any) -> bool:
    if not isinstance(value, dict) or not isinstance(value.get("field"), str):
        return False
    if "existing" not in value or "intended" not in value:
        return False
    return value.get("volatile") is True or value["field"] in _VOLATILE_DIFFERENCE_FIELDS


def _publication_assessment(record: dict[str, Any]) -> dict[str, Any]:
    raw_differences = record.get("publication_differences", [])
    invalid = not isinstance(raw_differences, list)
    differences = raw_differences if isinstance(raw_differences, list) else []
    expected_release_id = record.get("expected_release_id") or record.get("release_id")
    observed_release_id = record.get("observed_release_id")
    conflict = record.get("release_conflict") is True or (
        isinstance(expected_release_id, str) and expected_release_id
        and isinstance(observed_release_id, str) and observed_release_id
        and expected_release_id != observed_release_id
    )
    raw_conflict = record.get("release_conflict")
    exact_byte = record.get("exact_byte_readback_verified")
    identity_readback = record.get("release_identity_readback_verified")
    stable_content = record.get("stable_content_match")
    return {
        "expected_release_id": expected_release_id or "UNKNOWN",
        "observed_release_id": observed_release_id or "UNKNOWN",
        "release_conflict": conflict,
        "release_conflict_invalid": "release_conflict" in record and not isinstance(raw_conflict, bool),
        "exact_byte_readback_verified": exact_byte if isinstance(exact_byte, bool) else "UNKNOWN",
        "release_identity_readback_verified": identity_readback if isinstance(identity_readback, bool) else "UNKNOWN",
        "stable_content_match": stable_content if isinstance(stable_content, bool) else "UNKNOWN",
        "stable_content_invalid": "stable_content_match" in record and not isinstance(stable_content, bool),
        "differences": differences,
        "differences_invalid": invalid,
        "volatile_only": bool(differences) and all(_volatile_difference(item) for item in differences),
        "exact_byte_retry": exact_byte is True and not differences and not invalid,
    }


def reconcile_release_record(record: Any, *, now: Any = None) -> dict[str, Any]:
    """Reconcile one verified record without performing any side effect.

    Reason precedence is intentional and deterministic: authorization, record
    freshness, rollback compatibility, publication/integrity mismatches, then
    readiness.  Missing observations remain UNKNOWN; explicit upstream outage
    is NOT_READY.  UNKNOWN is never upgraded to PRODUCTION_READY.
    """
    current = _coerce_now(now)
    if not isinstance(record, dict):
        return _unknown_result("UNKNOWN", "REGISTRY_RECORD_INVALID", "registry record is not an object")

    service = _service(record.get("service")) or "UNKNOWN"
    expected = _revision(record.get("expected_revision")) or "UNKNOWN"
    observed_raw = record.get("observed_revision")
    observed = _revision(observed_raw) or "UNKNOWN"
    expected_hash = _sha256(record.get("expected_artifact_sha256")) or "UNKNOWN"
    observed_hash_raw = record.get("observed_artifact_sha256")
    observed_hash = _sha256(observed_hash_raw) or "UNKNOWN"
    raw_revision_relation = record.get("revision_relation")
    revision_relation = raw_revision_relation if isinstance(raw_revision_relation, str) else None
    revision_relation_invalid = (
        raw_revision_relation is not None
        and (
            not isinstance(raw_revision_relation, str)
            or raw_revision_relation not in _REVISION_RELATIONS
        )
    )
    expected_publisher = record.get("expected_publisher")
    observed_publisher = record.get("observed_publisher")
    expected_publisher = expected_publisher if isinstance(expected_publisher, str) and expected_publisher else "UNKNOWN"
    observed_publisher = observed_publisher if isinstance(observed_publisher, str) and observed_publisher else "UNKNOWN"
    evidence_link = _link(record.get("evidence_link"))
    observed_at = _timestamp(record.get("observed_at"))
    expires_at = _timestamp(record.get("expires_at"))
    last_verified = _timestamp(record.get("last_successful_verification_at"))
    age_seconds = None
    if observed_at is not None:
        age_seconds = max(0, int((current - observed_at).total_seconds()))

    freshness_state = "UNKNOWN"
    if observed_at is not None and expires_at is not None and observed_at <= current:
        freshness_state = "STALE" if expires_at <= current else "FRESH"
    if observed_at is not None and observed_at > current:
        freshness_state = "UNKNOWN"

    stages = _stages(record)
    proofs_verified = _proof_status(record)
    rollback_compatible = _rollback_status(record)
    idempotency = _publication_idempotency(record)
    publication = _publication_assessment(record)
    dependencies = record.get("dependencies")
    if not isinstance(dependencies, list):
        dependencies = []
    dependencies = [dep for dep in dependencies if _service(dep)]
    accessibility_view = _accessibility_view(record.get("accessibility"))
    accessibility_state = _accessibility_state(accessibility_view, current)
    provenance_view = _provenance_view(record.get("provenance"))
    provenance_state = _provenance_state(
        provenance_view,
        expected,
        expected_hash,
        expected_publisher,
        current,
    )
    accessibility_output = dict(accessibility_view or {})
    accessibility_output["state"] = accessibility_state
    provenance_output = dict(provenance_view or {})
    provenance_output["state"] = provenance_state

    base = {
        "service": service,
        "registry_record_id": record.get("registry_record_id") or service,
        "revision": observed,
        "expected_revision": expected,
        "observed_revision": observed,
        "revision_relation": revision_relation or "UNKNOWN",
        "revision_match": (
            True if expected != "UNKNOWN" and observed != "UNKNOWN" and expected == observed
            else False if expected != "UNKNOWN" and observed != "UNKNOWN" else None
        ),
        "expected_artifact_sha256": expected_hash,
        "observed_artifact_sha256": observed_hash,
        "artifact_match": (
            True if expected_hash != "UNKNOWN" and observed_hash != "UNKNOWN" and expected_hash == observed_hash
            else False if expected_hash != "UNKNOWN" and observed_hash != "UNKNOWN" else None
        ),
        "age": age_seconds,
        "age_seconds": age_seconds,
        "evidence_link": evidence_link,
        "freshness": {
            "state": freshness_state,
            "observed_at": _iso(observed_at) if observed_at else "UNKNOWN",
            "expires_at": _iso(expires_at) if expires_at else "UNKNOWN",
            "last_successful_verification_at": _iso(last_verified) if last_verified else "UNKNOWN",
            "age_seconds": age_seconds,
        },
        "last_successful_verification": _iso(last_verified) if last_verified else "UNKNOWN",
        "last_successful_verification_at": _iso(last_verified) if last_verified else "UNKNOWN",
        "stages": stages,
        "dependencies": dependencies,
        "proofs": {"verified": proofs_verified if proofs_verified is not None else "UNKNOWN"},
        "accessibility": accessibility_output,
        "provenance": provenance_output,
        "rollback": {
            "migration_compatible": rollback_compatible,
            "state": (
                "COMPATIBLE" if rollback_compatible is True
                else "ROLLBACK_BLOCKED" if rollback_compatible is False
                else "UNKNOWN"
            ),
        },
        "idempotency": idempotency,
        "publication": publication,
        "evidence": [],
    }

    def finish(state: str, reason_code: str, detail: str) -> dict[str, Any]:
        result = dict(base)
        result.update({"state": state, "reason_code": reason_code, "reason": detail})
        evidence = []
        if evidence_link:
            evidence.append({"kind": "REGISTRY", "state": state, "link": evidence_link})
        for stage_name, stage in stages.items():
            if stage["evidence_link"]:
                evidence.append({
                    "kind": stage_name,
                    "state": stage["state"],
                    "link": stage["evidence_link"],
                })
        if accessibility_view:
            for key, kind in (
                ("automated_evidence_link", "ACCESSIBILITY_AUTOMATED"),
                ("manual_audit_link", "ACCESSIBILITY_MANUAL"),
                ("monitoring_link", "ACCESSIBILITY_MONITORING"),
            ):
                if accessibility_view.get(key):
                    evidence.append({
                        "kind": kind,
                        "state": accessibility_state,
                        "link": accessibility_view[key],
                    })
        if provenance_view:
            attestation = provenance_view["attestation"]
            for key, kind in (
                ("bundle_link", "PROVENANCE_ATTESTATION"),
                ("workflow_run_link", "PROVENANCE_WORKFLOW"),
            ):
                if attestation.get(key):
                    evidence.append({
                        "kind": kind,
                        "state": provenance_state,
                        "link": attestation[key],
                    })
        result["evidence"] = evidence
        return result

    # A record that is not approved/public or not digest-verified is never a
    # graph node and cannot become a production readiness claim.
    approval = record.get("approval")
    if isinstance(approval, dict) and (
        approval.get("status") != "APPROVED" or approval.get("visibility") != "public"
    ):
        return finish("DENIED", "DENIED", "registry record is not approved for public release")
    if not record_is_verified(record):
        return finish("UNKNOWN", "REGISTRY_RECORD_UNVERIFIED", "registry record approval or digest is not verified")
    if freshness_state == "STALE":
        return finish("STALE", "STALE", "registry record expired before this observation")
    if expected_publisher == "UNKNOWN" or observed_publisher == "UNKNOWN":
        return finish("UNKNOWN", "PUBLISHER_UNKNOWN", "expected or observed publisher is missing")
    if observed_publisher != expected_publisher:
        return finish("DENIED", "DENIED", "observed publisher is not the authorized release publisher")
    if revision_relation_invalid:
        return finish("UNKNOWN", "REVISION_RELATION_UNKNOWN", "revision relation is not in the supported vocabulary")

    if publication["release_conflict"]:
        return finish("DENIED", "RELEASE_CONFLICT", "observed and intended release identities differ; refusing a blind overwrite")
    if publication["release_conflict_invalid"]:
        return finish("UNKNOWN", "RELEASE_CONFLICT_UNKNOWN", "release_conflict must be a boolean when supplied")
    if publication["stable_content_invalid"]:
        return finish("UNKNOWN", "STABLE_CONTENT_UNKNOWN", "stable_content_match must be a boolean when supplied")
    if publication["differences_invalid"]:
        return finish("UNKNOWN", "PUBLICATION_DIFFERENCES_INVALID", "publication_differences must be a list")
    if publication["stable_content_match"] is False:
        return finish("DEGRADED", "INTEGRITY_FAILURE", "same release identity has stable-content mismatch")
    if publication["differences"]:
        if publication["stable_content_match"] is not True:
            return finish("UNKNOWN", "STABLE_CONTENT_UNKNOWN", "stable-content equality is not established for publication differences")
        if publication["exact_byte_readback_verified"] is True:
            return finish("DEGRADED", "INTEGRITY_FAILURE", "exact-byte readback and publication differences disagree")
        if not publication["volatile_only"]:
            return finish("DEGRADED", "INTEGRITY_FAILURE", "publication differences include stable release content")
        if publication["release_identity_readback_verified"] is not True:
            return finish("UNKNOWN", "RELEASE_IDENTITY_UNKNOWN", "release identity readback is not verified for volatile-only differences")
        if (
            publication["expected_release_id"] == "UNKNOWN"
            or publication["observed_release_id"] == "UNKNOWN"
            or publication["expected_release_id"] != publication["observed_release_id"]
        ):
            return finish("UNKNOWN", "RELEASE_IDENTITY_UNKNOWN", "volatile-only differences require a known matching release identity")
        return finish("DEGRADED", "PUBLICATION_LAG", "volatile-only publication differences require reconciliation; exact existing/intended fields are retained")

    if rollback_compatible is False:
        return finish("DEGRADED", "ROLLBACK_BLOCKED", "rollback migration is incompatible with the observed revision")
    if rollback_compatible is None:
        return finish("UNKNOWN", "ROLLBACK_STATUS_UNKNOWN", "rollback migration compatibility is unknown")

    build_green = record.get("build_green")
    if not isinstance(build_green, bool):
        build_state = stages["BUILD"]["state"]
        build_green = True if build_state == "PASS" else False if build_state == "FAIL" else None

    if expected == "UNKNOWN" or observed == "UNKNOWN":
        return finish("UNKNOWN", "OBSERVED_REVISION_UNKNOWN", "expected or observed revision is missing or malformed")
    if observed == expected:
        if revision_relation in {"older", "newer", "diverged", "different"}:
            return finish("DENIED", "RELEASE_CONFLICT", "revision relation contradicts the observed revision equality")
        if revision_relation != "same":
            return finish("UNKNOWN", "REVISION_RELATION_UNKNOWN", "equal revisions require an explicit same relation")
    else:
        if revision_relation in {"same", "newer", "diverged", "different"}:
            return finish("DENIED", "RELEASE_CONFLICT", "revision relationship is not an older/publication-lag relationship")
        if revision_relation != "older":
            return finish("UNKNOWN", "REVISION_RELATION_UNKNOWN", "revision relation is required to classify a revision mismatch")
        if build_green is True:
            return finish("DEGRADED", "PUBLICATION_LAG", "build is green but the observed Hugging Face revision is older than the approved revision")
    if expected_hash == "UNKNOWN" or observed_hash == "UNKNOWN":
        return finish("UNKNOWN", "ARTIFACT_HASH_UNKNOWN", "expected or observed artifact hash is missing or malformed")
    if observed == expected and observed_hash != expected_hash:
        return finish("DEGRADED", "INTEGRITY_FAILURE", "Hugging Face revision matches but the artifact hash does not")
    if build_green is False:
        return finish("DEGRADED", "NOT_READY", "build is not green")
    if build_green is None:
        return finish("UNKNOWN", "BUILD_STATUS_UNKNOWN", "build status is unknown")

    if record.get("upstream_available") is False:
        return finish("DEGRADED", "NOT_READY", "correct artifact is present but the upstream registry is unavailable")
    if record.get("upstream_available") is not True:
        return finish("UNKNOWN", "UPSTREAM_STATUS_UNKNOWN", "upstream availability is unknown")

    if not all(stage["state"] == "PASS" for stage in stages.values()):
        if any(stage["state"] == "UNKNOWN" for stage in stages.values()):
            return finish("UNKNOWN", "VERIFICATION_INCOMPLETE", "one or more release stages have unknown evidence")
        return finish("DEGRADED", "NOT_READY", "one or more BUILD/PUBLISH/DEPLOY/VERIFY stages are not passing")
    if any(stage["revision"] == "UNKNOWN" for stage in stages.values()):
        return finish("UNKNOWN", "VERIFICATION_INCOMPLETE", "one or more passing stages lack an explicit revision")
    if any(stage["revision"] != expected for stage in stages.values()):
        return finish("DEGRADED", "INTEGRITY_FAILURE", "one or more stage revisions do not match the approved revision")
    if proofs_verified is not True:
        if proofs_verified is None:
            return finish("UNKNOWN", "VERIFICATION_INCOMPLETE", "proof verification status is unknown")
        return finish("DEGRADED", "VERIFICATION_INCOMPLETE", "not all release proofs are verified")
    if any(not stage["evidence_link"] for stage in stages.values()):
        return finish("UNKNOWN", "VERIFICATION_INCOMPLETE", "one or more release stages lack an evidence link")
    if last_verified is None or last_verified > current:
        return finish("UNKNOWN", "VERIFICATION_INCOMPLETE", "last successful verification timestamp is missing, invalid, or in the future")
    if freshness_state != "FRESH":
        return finish("UNKNOWN", "FRESHNESS_UNKNOWN", "registry freshness cannot be established")
    if provenance_state == "DENIED":
        return finish("DENIED", "DENIED", "provenance publisher is not the authorized release publisher")
    if accessibility_state == "FAIL":
        return finish("DEGRADED", "NOT_READY", "accessibility automated evidence failed")
    if provenance_state == "FAIL":
        return finish("DEGRADED", "INTEGRITY_FAILURE", "provenance commit or artifact does not match the approved release")
    if accessibility_state != "PASS":
        return finish("UNKNOWN", "VERIFICATION_INCOMPLETE", "accessibility evidence is missing, malformed, or not approved")
    if provenance_state != "PASS":
        return finish("UNKNOWN", "VERIFICATION_INCOMPLETE", "signed provenance or human publication approval is missing or invalid")
    return finish("PRODUCTION_READY", "PRODUCTION_READY", "all registry, artifact, stage, rollback, accessibility, provenance, and proof checks passed")


def _default_registry_verifier(
    envelope: dict[str, Any],
    *,
    runtime_verify_fn: Any = None,
) -> dict[str, Any]:
    from szl_public_verify import verify_receipt

    return verify_receipt(envelope=envelope, runtime_verify_fn=runtime_verify_fn)


def _verify_envelope(envelope: dict[str, Any], verifier: Any) -> tuple[bool, dict[str, Any]]:
    try:
        verdict = verifier(envelope)
    except Exception as exc:
        return False, {"error": type(exc).__name__}
    if not isinstance(verdict, dict):
        return False, {"error": "verifier returned a non-object"}
    checks = verdict.get("checks")
    if not isinstance(checks, list):
        return False, {"error": "verifier returned no checks"}
    by_name = {
        str(check.get("check")): check
        for check in checks if isinstance(check, dict)
    }
    signature = by_name.get("signature", {})
    payload_digest = by_name.get("payload_digest", {})
    if signature.get("status") != "VERIFIED" or payload_digest.get("status") != "VERIFIED":
        return False, {"error": "signature or payload digest is not verified", "verdict": verdict}
    for check in checks:
        if isinstance(check, dict) and check.get("status") in {"MISMATCH", "FAIL"}:
            return False, {"error": "registry verification contains a failed check", "verdict": verdict}
    return True, {"verdict": verdict}


def _decode_envelope_payload(envelope: dict[str, Any]) -> dict[str, Any]:
    payload = envelope.get("payload")
    if not isinstance(payload, str) or not payload:
        raise ValueError("DSSE payload is missing")
    translated = payload.replace("-", "+").replace("_", "/")
    translated += "=" * ((4 - len(translated) % 4) % 4)
    try:
        raw = base64.b64decode(translated, validate=True)
    except (ValueError, TypeError) as exc:
        raise ValueError("DSSE payload is not valid base64") from exc
    if not raw or len(raw) > MAX_REGISTRY_BYTES:
        raise ValueError("DSSE payload is empty or too large")
    value = json.loads(
        raw.decode("utf-8"),
        object_pairs_hook=_unique_pairs,
        parse_constant=_nonfinite_json,
    )
    if not isinstance(value, dict):
        raise ValueError("DSSE payload is not an object")
    return value


def _registry_error(status: str, reason_code: str, detail: str) -> dict[str, Any]:
    return {"status": status, "reason_code": reason_code, "detail": detail, "records": []}


def _validate_record(record: Any) -> None:
    if not isinstance(record, dict):
        raise ValueError("record is not an object")
    if not _service(record.get("service")):
        raise ValueError("record service is invalid")
    if not _revision(record.get("expected_revision")):
        raise ValueError("record expected_revision is invalid")
    if record.get("observed_revision") is not None and not _revision(record.get("observed_revision")):
        raise ValueError("record observed_revision is invalid")
    if not _sha256(record.get("expected_artifact_sha256")):
        raise ValueError("record expected_artifact_sha256 is invalid")
    if record.get("observed_artifact_sha256") is not None and not _sha256(record.get("observed_artifact_sha256")):
        raise ValueError("record observed_artifact_sha256 is invalid")
    relation = record.get("revision_relation")
    if not isinstance(relation, str) or relation not in _REVISION_RELATIONS:
        raise ValueError("record revision_relation is invalid")
    if "accessibility" in record and _accessibility_view(record.get("accessibility")) is None:
        raise ValueError("record accessibility evidence is invalid")
    if "provenance" in record and _provenance_view(record.get("provenance")) is None:
        raise ValueError("record provenance evidence is invalid")
    if not isinstance(record.get("expected_publisher"), str) or not record.get("expected_publisher"):
        raise ValueError("record expected_publisher is required")
    if not _link(record.get("evidence_link")):
        raise ValueError("record evidence_link must be an HTTPS URL")
    if _timestamp(record.get("observed_at")) is None or _timestamp(record.get("expires_at")) is None:
        raise ValueError("record timestamps must be timezone-aware ISO-8601 values")
    approval = record.get("approval")
    if not isinstance(approval, dict) or approval.get("status") != "APPROVED" or approval.get("visibility") != "public":
        raise ValueError("record must be approved and public")
    if not isinstance(approval.get("approved_by"), str) or not approval.get("approved_by"):
        raise ValueError("record approved_by is required")
    if _timestamp(approval.get("approved_at")) is None:
        raise ValueError("record approved_at is invalid")
    verification = record.get("registry_verification")
    if not isinstance(verification, dict) or verification.get("status") != "VERIFIED":
        raise ValueError("record registry_verification must be VERIFIED")
    if not isinstance(verification.get("verified_by"), str) or not verification.get("verified_by"):
        raise ValueError("record verified_by is required")
    if _timestamp(verification.get("verified_at")) is None:
        raise ValueError("record verified_at is invalid")
    if not isinstance(verification.get("record_sha256"), str) or not _SHA256_RE.fullmatch(verification["record_sha256"].lower()):
        raise ValueError("record digest is invalid")
    if not record_is_verified(record):
        raise ValueError("record digest does not match its contents")
    dependencies = record.get("dependencies", [])
    if not isinstance(dependencies, list) or any(not _service(dep) for dep in dependencies):
        raise ValueError("record dependencies are invalid")
    if len(set(dependencies)) != len(dependencies) or record["service"] in dependencies:
        raise ValueError("record dependencies must be unique and cannot self-reference")
    stages = record.get("stages")
    if not isinstance(stages, dict) or any(stage not in STAGES for stage in stages):
        raise ValueError("record stages use an unsupported stage name")
    for stage in stages.values():
        if not isinstance(stage, dict) or not isinstance(stage.get("state"), str):
            raise ValueError("record stage state is invalid")
        if stage.get("evidence_link") is not None and not _link(stage.get("evidence_link")):
            raise ValueError("record stage evidence link is invalid")
    receipts = record.get("publication_receipts", [])
    if not isinstance(receipts, list):
        raise ValueError("record publication_receipts must be a list")


def load_verified_release_registry(
    path: Any = None,
    *,
    verifier: Any = None,
    runtime_verify_fn: Any = None,
    now: Any = None,
) -> dict[str, Any]:
    """Load and authenticate a registry snapshot without network or writes.

    The outer file is ``{schema, envelope}``.  The signed payload is
    ``{schema, body, payload_digest}`` where ``body`` contains
    ``{schema, registry_id, records_sha256, records}``.  This matches the
    existing public DSSE verifier's body-digest contract.  A missing file is
    UNKNOWN; a configured but unverified or digest-mismatched file is DENIED.
    """
    del now  # freshness is evaluated per record at request time
    configured = os.getenv(REGISTRY_ENV, "").strip()
    target = Path(path) if path is not None else (
        Path(configured) if configured else Path(__file__).with_name(DEFAULT_REGISTRY_NAME)
    )
    try:
        with target.open("rb") as handle:
            raw = handle.read(MAX_REGISTRY_BYTES + 1)
    except FileNotFoundError:
        return _registry_error("UNKNOWN", "REGISTRY_UNAVAILABLE", "verified release registry is not configured")
    except OSError:
        return _registry_error("UNKNOWN", "REGISTRY_UNAVAILABLE", "verified release registry cannot be read")
    if len(raw) > MAX_REGISTRY_BYTES:
        return _registry_error("DENIED", "REGISTRY_INVALID", "registry snapshot exceeds the bounded size")
    try:
        outer = json.loads(
            raw.decode("utf-8"),
            object_pairs_hook=_unique_pairs,
            parse_constant=_nonfinite_json,
        )
    except (UnicodeError, ValueError, TypeError):
        return _registry_error("UNKNOWN", "REGISTRY_INVALID", "registry snapshot is not strict JSON")
    if not isinstance(outer, dict) or outer.get("schema") != REGISTRY_ENVELOPE_SCHEMA or not isinstance(outer.get("envelope"), dict):
        return _registry_error("DENIED", "REGISTRY_INVALID", "registry envelope schema is invalid")

    if verifier is not None:
        verify = verifier
    else:
        verify = lambda envelope: _default_registry_verifier(
            envelope,
            runtime_verify_fn=runtime_verify_fn,
        )
    verified, verification = _verify_envelope(outer["envelope"], verify)
    if not verified:
        return _registry_error("DENIED", "REGISTRY_VERIFICATION_FAILED", "registry DSSE verification failed")
    try:
        envelope_payload = _decode_envelope_payload(outer["envelope"])
    except (UnicodeError, ValueError, TypeError, json.JSONDecodeError):
        return _registry_error("DENIED", "REGISTRY_INVALID", "registry DSSE payload cannot be decoded")
    body = envelope_payload.get("body")
    if envelope_payload.get("schema") != REGISTRY_PAYLOAD_SCHEMA or not isinstance(body, dict):
        return _registry_error("DENIED", "REGISTRY_INVALID", "registry payload schema is invalid")
    declared_body_digest = envelope_payload.get("payload_digest")
    if not isinstance(declared_body_digest, str) or not _SHA256_RE.fullmatch(declared_body_digest.lower()):
        return _registry_error("DENIED", "REGISTRY_DIGEST_MISMATCH", "payload_digest is invalid")
    if _digest(body) != declared_body_digest.lower():
        return _registry_error("DENIED", "REGISTRY_DIGEST_MISMATCH", "registry body does not match payload_digest")
    payload = body
    if payload.get("schema") != REGISTRY_SCHEMA or not isinstance(payload.get("records"), list):
        return _registry_error("DENIED", "REGISTRY_INVALID", "registry payload schema is invalid")
    records = payload["records"]
    if len(records) > MAX_REGISTRY_RECORDS:
        return _registry_error("DENIED", "REGISTRY_INVALID", "registry snapshot contains too many records")
    if not isinstance(payload.get("registry_id"), str) or not payload.get("registry_id"):
        return _registry_error("DENIED", "REGISTRY_INVALID", "registry_id is required")
    claimed_digest = payload.get("records_sha256")
    if not isinstance(claimed_digest, str) or not _SHA256_RE.fullmatch(claimed_digest.lower()):
        return _registry_error("DENIED", "REGISTRY_DIGEST_MISMATCH", "records_sha256 is invalid")
    if _digest(records) != claimed_digest.lower():
        return _registry_error("DENIED", "REGISTRY_DIGEST_MISMATCH", "registry records do not match records_sha256")
    try:
        for record in records:
            _validate_record(record)
        services = [record["service"] for record in records]
        if len(set(services)) != len(services):
            raise ValueError("duplicate service registry records")
    except ValueError:
        return _registry_error("DENIED", "REGISTRY_RECORD_INVALID", "one or more registry records are invalid")
    return {
        "status": "VERIFIED",
        "reason_code": "VERIFIED",
        "registry_id": payload["registry_id"],
        "snapshot_sha256": claimed_digest.lower(),
        "records": records,
        "verification": verification,
    }


def release_reconciliation_payload(
    *,
    registry_path: Any = None,
    now: Any = None,
    limit: int = 50,
    offset: int = 0,
    _verifier: Any = None,
    _runtime_verify_fn: Any = None,
) -> dict[str, Any]:
    """Build a paginated response from a registry loaded and verified here.

    There is deliberately no caller-supplied registry or verdict argument.
    The underscored hooks exist only for offline tests; production routes pass
    neither a registry nor a verification verdict.
    """
    current = _coerce_now(now)
    if not isinstance(limit, int) or isinstance(limit, bool) or not 1 <= limit <= 100:
        raise PaginationError("limit must be an integer from 1 to 100")
    if not isinstance(offset, int) or isinstance(offset, bool) or offset < 0:
        raise PaginationError("offset must be a non-negative integer")

    registry = load_verified_release_registry(
        path=registry_path,
        verifier=_verifier,
        runtime_verify_fn=_runtime_verify_fn,
        now=current,
    )
    if not isinstance(registry, dict):
        registry = _registry_error("UNKNOWN", "REGISTRY_INVALID", "registry loader returned an invalid result")

    registry_status = registry.get("status", "UNKNOWN")
    source_records = registry.get("records", []) if registry_status == "VERIFIED" else []
    if not isinstance(source_records, list):
        source_records = []
    if registry_status == "VERIFIED" and not all(record_is_verified(record) for record in source_records):
        registry_status = "UNKNOWN"
        registry = dict(registry)
        registry["status"] = "UNKNOWN"
        registry["reason_code"] = "REGISTRY_RECORD_UNVERIFIED"
        source_records = []
    if registry_status == "VERIFIED":
        services = [record["service"] for record in source_records]
        if len(set(services)) != len(services):
            registry_status = "DENIED"
            registry = dict(registry)
            registry["status"] = "DENIED"
            registry["reason_code"] = "REGISTRY_RECORD_INVALID"
            source_records = []

    all_items = [reconcile_release_record(record, now=current) for record in source_records]
    total = len(all_items)
    page_items = all_items[offset:offset + limit]
    page_records = source_records[offset:offset + limit]
    verified_records = [record for record in page_records if record_is_verified(record)]
    verified_by_service = {
        record["service"]: record for record in verified_records if _service(record.get("service"))
    }
    nodes = []
    for record in verified_records:
        item = reconcile_release_record(record, now=current)
        service = item["service"]
        nodes.append({
            "id": service,
            "service": service,
            "state": item["state"],
            "reason_code": item["reason_code"],
            "expected_revision": item["expected_revision"],
            "observed_revision": item["observed_revision"],
            "evidence_link": item["evidence_link"],
        })
    nodes.sort(key=lambda node: node["id"])
    edges = []
    unresolved = []
    for record in verified_records:
        source = record.get("service")
        for target in record.get("dependencies", []):
            if target in verified_by_service:
                edges.append({"source": source, "target": target})
            else:
                # The target may be off-page or unknown. It is reported rather
                # than inventing a node outside the paginated table fallback.
                unresolved.append({"source": source, "target": target})
    edges = sorted({(edge["source"], edge["target"]): edge for edge in edges}.values(), key=lambda edge: (edge["source"], edge["target"]))
    unresolved = sorted({(item["source"], item["target"]): item for item in unresolved}.values(), key=lambda item: (item["source"], item["target"]))

    state_counts: dict[str, int] = {}
    for item in all_items:
        state_counts[item["state"]] = state_counts.get(item["state"], 0) + 1
    if registry_status != "VERIFIED":
        overall_state = registry_status if registry_status in {"UNKNOWN", "DENIED"} else "UNKNOWN"
        overall_reason = registry.get("reason_code", "REGISTRY_UNAVAILABLE")
    elif not all_items:
        overall_state = "UNKNOWN"
        overall_reason = "NO_VERIFIED_RECORDS"
    else:
        # Preserve the most severe explicit state instead of flattening every
        # non-ready result into a generic DEGRADED response.
        overall_state = next(
            (state for state in ("DENIED", "STALE", "UNKNOWN", "DEGRADED") if state_counts.get(state)),
            "PRODUCTION_READY",
        )
        overall_reason = next(
            (item["reason_code"] for item in all_items if item["state"] == overall_state),
            overall_state,
        )

    return {
        "kind": RECONCILIATION_KIND,
        "state": overall_state,
        "reason_code": overall_reason,
        "observed_at": _iso(current),
        "registry": {
            "status": registry_status,
            "reason_code": registry.get("reason_code", "UNKNOWN"),
            "registry_id": registry.get("registry_id", "UNKNOWN"),
            "snapshot_sha256": registry.get("snapshot_sha256", "UNKNOWN"),
            "record_count": total,
        },
        "items": page_items,
        "pagination": {
            "limit": limit,
            "offset": offset,
            "total": total,
            "count": len(page_items),
            "has_more": offset + len(page_items) < total,
        },
        "graph": {
            "nodes": nodes,
            "edges": edges,
            "unresolved_dependencies": unresolved,
            "verified_only": True,
            "scope": "page",
        },
        "state_counts": state_counts,
        "honesty": {
            "read_only": True,
            "graph_nodes_verified_only": True,
            "placeholder_data": False,
            "unknown_never_passes": True,
            "side_effect": "NONE",
        },
    }


__all__ = [
    "DEFAULT_REGISTRY_NAME",
    "PaginationError",
    "REASON_CODES",
    "RECONCILIATION_KIND",
    "REGISTRY_ENV",
    "REGISTRY_PAYLOAD_SCHEMA",
    "REGISTRY_SCHEMA",
    "STAGES",
    "load_verified_release_registry",
    "record_digest",
    "record_is_verified",
    "reconcile_release_record",
    "release_reconciliation_payload",
]
