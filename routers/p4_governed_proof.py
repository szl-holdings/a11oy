"""routers/p4_governed_proof.py — governed execution-proof verification for P4.

A caller cannot make an asset REAL_EXECUTION by saying so. A REAL_EXECUTION
proof must carry the #4825 runtime-signed outer DSSE envelope whose payload
is a ``szl.governed-operator-export/v1`` record. Verification checks the
runtime signature on that outer envelope against the pinned runtime public
key, then unwraps and verifies the inner export: closed field set, digest
bindings, custodian-signed authorization, runtime-signed native observation
bundle, response/readback hashes, and boot ID, nonce, tenant and
source-revision bindings.

The independent custodian ``approval_key_id`` and the runtime
``runtime_key_id`` must be distinct. Equal key IDs are refused. Nested
``authorization`` must be a custodian-signed DSSE envelope; an unsigned dict
or string is refused. The native observation bundle must carry
custodian-signed plan and runtime-signed receipts bound to the same nonce
and boot ID. Canonical acceptance checks the exact routes, request hashes,
timing, statuses and response/readback assertions against the signed plan.
Native flags ``execution_authorized``, ``publication_eligible`` and
``passive_probe_modified`` must stay false, and ``storage_acknowledgment``
must contain literal ``snapshot_confirmed: true``. PRODUCTION requires
``A11OY_P4_RUNTIME_BOOT_ID``, a fresh
qualification, an approved infrastructure target, and honors signed
authorization revocations when they are provided. When
``A11OY_P4_PRODUCTION`` is truthy, ``A11OY_P4_GOVERNED_REVOCATIONS`` must be
a parseable JSON list or verification fails closed with
REVOCATION_LIST_REQUIRED. Export ``completed_at`` must cover the sealed
runtime-signed observation receipt completion times and cannot be restated
earlier than those receipts. A verified ``(tenant_id, run_nonce)`` is
consumed once in the P4 proof write. Synthetic exports
(``execution_mode: SYNTHETIC_FIXTURE`` or ``synthetic: true``) are refused
with SYNTHETIC_EXPORT_NOT_LIVE and cannot reach VERIFIED.

Trust anchors come from the environment, never from the request:
  A11OY_P4_GOVERNED_EXPORT_PUBKEY_PEM   custodian / approval public key (PEM)
  A11OY_P4_GOVERNED_EXPORT_KEY_ID       sha256 of the normalized SPKI PEM
  A11OY_P4_RUNTIME_PUBKEY_PEM           runtime public key (PEM)
  A11OY_P4_RUNTIME_KEY_ID               sha256 of the normalized runtime SPKI PEM
  A11OY_P4_RUNTIME_BOOT_ID              required runtime boot ID in production
  A11OY_P4_GOVERNED_REVOKED_KEY_IDS     optional comma-separated key ids
  A11OY_P4_GOVERNED_REVOCATIONS         JSON list of signed revocations;
                                        required when A11OY_P4_PRODUCTION is truthy

SPDX-License-Identifier: Apache-2.0
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
import re
from datetime import datetime, timedelta, timezone
from typing import Any

from tools import execution_acceptance as acceptance

EXPORT_SCHEMA = "szl.governed-operator-export/v1"
EXPORT_TYPE = "application/vnd.szl.governed-operator-export.v1+json"
REQUEST_SCHEMA = "szl.governed-operator-request/v1"
AUTHORIZATION_SCHEMA = "szl.governed-operator-authorization/v1"
AUTHORIZATION_TYPE = "application/vnd.szl.governed-operator-authorization.v1+json"
REVOCATION_SCHEMA = "szl.governed-operator-revocation/v1"
REVOCATION_TYPE = "application/vnd.szl.governed-operator-revocation.v1+json"
QUALIFICATION_SCHEMA = "szl.infrastructure-qualification/v1"
QUALIFICATION_TYPE = "application/vnd.szl.infrastructure-qualification.v1+json"
CONTRACT_SCHEMA = "szl.governed-operator-execution-contract/v1"
NATIVE_EXPORT_SCHEMA = "szl.execution-observation-export/v1"
BUNDLE_SCHEMA = "szl.execution-acceptance-bundle/v1"
PLAN_SCHEMA = "szl.execution-acceptance-plan/v1"
RECEIPT_SCHEMA = "szl.execution-observation/v1"

FOREVER_HOME_INFRASTRUCTURE = "tailscale:forever-home/100.113.110.60"
APPROVED_INFRASTRUCTURE = frozenset({"hf-space:SZLHOLDINGS/a11oy", FOREVER_HOME_INFRASTRUCTURE})
MAX_QUALIFICATION_AGE = timedelta(hours=24)
MAX_QUALIFICATION_FUTURE_SKEW = timedelta(minutes=5)

EXPORT_FIELDS = frozenset(
    "schema request request_sha256 authorization authorization_sha256 execution_contract "
    "execution_contract_sha256 native_export native_export_sha256 storage_bracket "
    "storage_bracket_sha256 completed_at execution_mode synthetic production_execution "
    "publication_eligible execution_authorized".split()
)
REQUEST_FIELDS = frozenset(
    "schema request_id candidate_sha runtime_revision runtime_boot_id tenant_id "
    "infrastructure_target run_nonce issued_at expires_at execution_mode".split()
)
AUTHORIZATION_FIELDS = frozenset(
    "schema authorization_id request_id request_sha256 candidate_sha runtime_revision "
    "runtime_boot_id tenant_id infrastructure_target run_nonce approval_key_id "
    "issued_at expires_at decision max_requests retries execution_mode "
    "execution_contract_binding_sha256".split()
)
CONTRACT_FIELDS = frozenset(
    "schema authorization_id run_nonce candidate_sha runtime_revision runtime_boot_id tenant_id "
    "infrastructure_target max_requests retries expires_at execution_mode "
    "infrastructure_qualified qualification_sha256 qualification dispatched_by_this_module".split()
)
CONTRACT_BINDING_FIELDS = (
    "schema run_nonce candidate_sha runtime_revision runtime_boot_id tenant_id "
    "infrastructure_target max_requests retries expires_at execution_mode "
    "dispatched_by_this_module"
)
QUALIFICATION_FIELDS = frozenset(
    "schema infrastructure_target source_revision runtime_revision qualified "
    "qualified_at approval_key_id".split()
)
QUALIFICATION_OPTIONAL_FIELDS = frozenset({"hardware_id", "driver_version"})
REVOCATION_FIELDS = frozenset("schema authorization_id approval_key_id revoked_at reason_code".split())
NATIVE_EXPORT_FIELDS = frozenset(
    "schema bundle storage_acknowledgment archive_only publication_eligible "
    "execution_authorized passive_probe_modified".split()
)
BRACKET_FIELDS = frozenset(
    "source_revision runtime_revision runtime_boot_id storage_epoch storage_sequence "
    "store_snapshots series_store_id series_chain_head series_receipt_count series_last_sequence".split()
)
HEX64 = re.compile(r"[0-9a-f]{64}\Z")
ENVELOPE_FIELDS = frozenset({"payloadType", "payload", "signatures"})


class ProofRejected(Exception):
    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


def _require(cond: Any, code: str) -> None:
    if not cond:
        raise ProofRejected(code)


def _canonical(value: Any) -> bytes:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False).encode("utf-8")


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def request_digest(request: Any) -> str:
    return _sha(_canonical(request))


def export_digest(export: dict) -> str:
    return _sha(_canonical(export))


def _moment(value: Any) -> datetime:
    _require(isinstance(value, str) and value.endswith("Z"), "INVALID_TIME")
    try:
        result = datetime.fromisoformat(value[:-1] + "+00:00")
    except ValueError:
        raise ProofRejected("INVALID_TIME") from None
    _require(result.utcoffset() == timedelta(0), "INVALID_TIME")
    return result


def _production_mode() -> bool:
    flag = (os.environ.get("A11OY_P4_PRODUCTION") or "").strip().lower()
    if flag in {"1", "true", "yes"}:
        return True
    if os.environ.get("PYTEST_CURRENT_TEST"):
        return False
    return True


def _public_pem(key: Any) -> bytes:
    from cryptography.hazmat.primitives import serialization

    return key.public_bytes(serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo)


def _load_p256(pem: str, key_id: str, *, unconfigured: str, invalid: str, pin_mismatch: str) -> Any:
    _require(pem and key_id, unconfigured)
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import ec

    try:
        key = serialization.load_pem_public_key(pem.encode())
    except (ValueError, TypeError):
        raise ProofRejected(invalid) from None
    _require(
        isinstance(key, ec.EllipticCurvePublicKey) and isinstance(key.curve, ec.SECP256R1),
        invalid,
    )
    _require(_sha(_public_pem(key).strip()) == key_id, pin_mismatch)
    return key


def _trust_anchors() -> tuple[Any, str, Any, str, set[str]]:
    approval_pem = (os.environ.get("A11OY_P4_GOVERNED_EXPORT_PUBKEY_PEM") or "").strip()
    approval_key_id = (os.environ.get("A11OY_P4_GOVERNED_EXPORT_KEY_ID") or "").strip()
    runtime_pem = (os.environ.get("A11OY_P4_RUNTIME_PUBKEY_PEM") or "").strip()
    runtime_key_id = (os.environ.get("A11OY_P4_RUNTIME_KEY_ID") or "").strip()
    approval = _load_p256(
        approval_pem,
        approval_key_id,
        unconfigured="GOVERNED_EXPORT_TRUST_UNCONFIGURED",
        invalid="GOVERNED_EXPORT_TRUST_INVALID",
        pin_mismatch="GOVERNED_EXPORT_KEY_PIN_MISMATCH",
    )
    runtime = _load_p256(
        runtime_pem,
        runtime_key_id,
        unconfigured="RUNTIME_TRUST_UNCONFIGURED",
        invalid="RUNTIME_TRUST_INVALID",
        pin_mismatch="RUNTIME_KEY_PIN_MISMATCH",
    )
    _require(approval_key_id != runtime_key_id, "SEPARATE_APPROVAL_AUTHORITY_REQUIRED")
    revoked = {
        item.strip()
        for item in (os.environ.get("A11OY_P4_GOVERNED_REVOKED_KEY_IDS") or "").split(",")
        if item.strip()
    }
    return approval, approval_key_id, runtime, runtime_key_id, revoked


def _require_signed_envelope(envelope: Any, code: str) -> dict:
    """Refuse unsigned dicts, strings, and any non-DSSE nested payload."""
    _require(
        isinstance(envelope, dict)
        and set(envelope) == ENVELOPE_FIELDS
        and isinstance(envelope.get("payloadType"), str)
        and isinstance(envelope.get("payload"), str)
        and isinstance(envelope.get("signatures"), list)
        and len(envelope["signatures"]) == 1
        and isinstance(envelope["signatures"][0], dict)
        and set(envelope["signatures"][0]) == {"keyid", "sig"},
        code,
    )
    return envelope


def _verify_dsse(
    envelope: Any, payload_type: str, key: Any, key_id: str, *, mismatch: str, unsigned: str
) -> dict:
    _require_signed_envelope(envelope, unsigned)
    try:
        payload = acceptance.verify(envelope, payload_type, key, key_id)
    except acceptance.EvidenceError as exc:
        code = str(exc)
        if code in {"SIGNER_MISMATCH", "PAYLOAD_TYPE_MISMATCH"}:
            raise ProofRejected(mismatch if code == "SIGNER_MISMATCH" else "PAYLOAD_TYPE_MISMATCH") from None
        if code == "SIGNATURE_INVALID":
            raise ProofRejected("EXPORT_SIGNATURE_INVALID") from None
        raise ProofRejected("MALFORMED_EXPORT_SIGNATURE") from None
    _require(isinstance(payload, dict), "MALFORMED_EXPORT_SIGNATURE")
    return payload


def _fields(value: Any, expected: frozenset[str], code: str) -> dict:
    _require(isinstance(value, dict) and set(value) == expected, code)
    return value


def _decode_b64(value: Any) -> bytes:
    _require(isinstance(value, str), "INVALID_OBSERVATION")
    try:
        return base64.b64decode(value, validate=True)
    except (ValueError, TypeError):
        raise ProofRejected("INVALID_OBSERVATION") from None


def _storage_acknowledged(value: Any) -> bool:
    # An absent or truthy acknowledgment is not evidence of a completed snapshot.
    return isinstance(value, dict) and value.get("snapshot_confirmed") is True


def _production_flag() -> bool:
    return (os.environ.get("A11OY_P4_PRODUCTION") or "").strip().lower() in {"1", "true", "yes"}


def _check_revocations(authorization_id: str, approval: Any, approval_key_id: str) -> None:
    raw = (os.environ.get("A11OY_P4_GOVERNED_REVOCATIONS") or "").strip()
    if not raw:
        if _production_flag():
            raise ProofRejected("REVOCATION_LIST_REQUIRED")
        return
    try:
        revocations = json.loads(raw)
    except ValueError:
        raise ProofRejected("REVOCATION_LIST_REQUIRED" if _production_flag() else "REVOCATION_LIST_INVALID") from None
    _require(isinstance(revocations, list), "REVOCATION_LIST_INVALID")
    for envelope in revocations:
        payload = _verify_dsse(
            envelope,
            REVOCATION_TYPE,
            approval,
            approval_key_id,
            mismatch="KEY_ID_MISMATCH",
            unsigned="REVOCATION_RECORD_INVALID",
        )
        _fields(payload, REVOCATION_FIELDS, "REVOCATION_RECORD_INVALID")
        _require(
            payload["schema"] == REVOCATION_SCHEMA and payload["approval_key_id"] == approval_key_id,
            "REVOCATION_RECORD_INVALID",
        )
        _moment(payload["revoked_at"])
        _require(payload["authorization_id"] != authorization_id, "AUTHORIZATION_REVOKED")


def _unwrap_outer_export(export: Any, runtime: Any, runtime_key_id: str) -> dict:
    _require(isinstance(export, dict), "GOVERNED_EXPORT_REQUIRED")
    if set(export) != ENVELOPE_FIELDS:
        raise ProofRejected("SIGNED_EXPORT_ENVELOPE_REQUIRED")
    payload = _verify_dsse(
        export,
        EXPORT_TYPE,
        runtime,
        runtime_key_id,
        mismatch="RUNTIME_KEY_ID_MISMATCH",
        unsigned="SIGNED_EXPORT_ENVELOPE_REQUIRED",
    )
    return payload


def consume_run_nonce(conn: Any, *, tenant_id: str, run_nonce: str, asset_id: str, export_sha256: str) -> None:
    """Record single-use (tenant_id, run_nonce). A second insert is RUN_NONCE_REPLAY."""
    _require(isinstance(tenant_id, str) and tenant_id, "TENANT_MISMATCH")
    _require(isinstance(run_nonce, str) and HEX64.fullmatch(run_nonce) is not None, "RUN_NONCE_REQUIRED")
    _require(isinstance(asset_id, str) and asset_id, "MALFORMED_EXPORT")
    _require(isinstance(export_sha256, str) and HEX64.fullmatch(export_sha256) is not None, "MALFORMED_EXPORT")
    # ON CONFLICT keeps the surrounding proof-write transaction usable so the
    # 409 replay refusal can still be recorded against the idempotency key.
    inserted = conn.execute(
        """INSERT INTO p4_release.governed_run_nonces
           (tenant_id, run_nonce, asset_id, export_sha256)
           VALUES (%s, %s, %s, %s)
           ON CONFLICT (tenant_id, run_nonce) DO NOTHING
           RETURNING tenant_id""",
        (tenant_id, run_nonce, asset_id, export_sha256),
    ).fetchone()
    if inserted is None:
        raise ProofRejected("RUN_NONCE_REPLAY")


def verify_governed_export(export: Any, *, tenant_id: str, source_revision: str) -> dict[str, str]:
    """Return {export_sha256, key_id, run_nonce} for a live #4825 operator export bound to this asset."""
    approval, approval_key_id, runtime, runtime_key_id, revoked = _trust_anchors()
    submitted = export
    export = _unwrap_outer_export(export, runtime, runtime_key_id)
    _fields(export, EXPORT_FIELDS, "MALFORMED_EXPORT")
    _require(export["schema"] == EXPORT_SCHEMA, "EXPORT_SCHEMA_MISMATCH")
    _require(approval_key_id not in revoked and runtime_key_id not in revoked, "GOVERNED_EXPORT_KEY_REVOKED")

    request = _fields(export["request"], REQUEST_FIELDS, "MALFORMED_EXPORT")
    _require(request["schema"] == REQUEST_SCHEMA, "REQUEST_SCHEMA_MISMATCH")
    _require(export["request_sha256"] == request_digest(request), "REQUEST_DIGEST_MISMATCH")
    _require(export["authorization_sha256"] == _sha(_canonical(export["authorization"])), "AUTHORIZATION_DIGEST_MISMATCH")
    _require(
        export["execution_contract_sha256"] == _sha(_canonical(export["execution_contract"])),
        "EXECUTION_CONTRACT_DIGEST_MISMATCH",
    )
    _require(export["native_export_sha256"] == _sha(_canonical(export["native_export"])), "EXPORT_DIGEST_MISMATCH")
    _require(
        export["storage_bracket_sha256"] == _sha(_canonical(export["storage_bracket"])),
        "STORAGE_BRACKET_DIGEST_MISMATCH",
    )

    synthetic = request["execution_mode"] == "SYNTHETIC_FIXTURE"
    _require(export["execution_mode"] == request["execution_mode"], "EXPORT_CLAIMS_INVALID")
    _require(export["synthetic"] is synthetic, "EXPORT_CLAIMS_INVALID")
    _require(
        export["production_execution"] is False
        and export["publication_eligible"] is False
        and export["execution_authorized"] is False,
        "EXPORT_CLAIMS_INVALID",
    )
    _require(not synthetic and export["execution_mode"] == "PRODUCTION", "SYNTHETIC_EXPORT_NOT_LIVE")
    _require(request["infrastructure_target"] in APPROVED_INFRASTRUCTURE, "INFRASTRUCTURE_NOT_APPROVED")

    boot_id = request["runtime_boot_id"]
    nonce = request["run_nonce"]
    _require(isinstance(boot_id, str) and 0 < len(boot_id) <= 256 and boot_id == boot_id.strip(), "BOOT_ID_REQUIRED")
    _require(isinstance(nonce, str) and HEX64.fullmatch(nonce) is not None, "RUN_NONCE_REQUIRED")
    expected_boot = (os.environ.get("A11OY_P4_RUNTIME_BOOT_ID") or "").strip()
    if _production_mode():
        _require(expected_boot, "RUNTIME_BOOT_PIN_REQUIRED")
    if expected_boot:
        _require(boot_id == expected_boot, "BOOT_ID_MISMATCH")

    _require(request["tenant_id"] == tenant_id, "TENANT_MISMATCH")
    _require(request["candidate_sha"] == source_revision, "SOURCE_REVISION_MISMATCH")

    authorization = _verify_dsse(
        export["authorization"],
        AUTHORIZATION_TYPE,
        approval,
        approval_key_id,
        mismatch="KEY_ID_MISMATCH",
        unsigned="SIGNED_AUTHORIZATION_ENVELOPE_REQUIRED",
    )
    _fields(authorization, AUTHORIZATION_FIELDS, "INVALID_AUTHORIZATION")
    _require(authorization["schema"] == AUTHORIZATION_SCHEMA, "AUTHORIZATION_SCHEMA_MISMATCH")
    _require(authorization["approval_key_id"] == approval_key_id, "APPROVAL_KEY_ID_MISMATCH")
    _require(authorization["approval_key_id"] != runtime_key_id, "SEPARATE_APPROVAL_AUTHORITY_REQUIRED")
    _require(authorization["decision"] == "AUTHORIZE", "AUTHORIZATION_DECISION_INVALID")
    unsigned = {k: v for k, v in authorization.items() if k != "authorization_id"}
    _require(authorization["authorization_id"] == "goa-" + _sha(_canonical(unsigned))[:32], "AUTHORIZATION_ID_MISMATCH")
    _require(
        authorization["request_id"] == request["request_id"]
        and authorization["request_sha256"] == request_digest(request),
        "AUTHORIZATION_REQUEST_MISMATCH",
    )
    for name in (
        "candidate_sha",
        "runtime_revision",
        "runtime_boot_id",
        "infrastructure_target",
        "run_nonce",
        "execution_mode",
        "tenant_id",
    ):
        _require(authorization[name] == request[name], "AUTHORIZATION_BINDING_MISMATCH")
    _require(authorization["tenant_id"] == tenant_id, "TENANT_MISMATCH")
    _require(authorization["candidate_sha"] == source_revision, "SOURCE_REVISION_MISMATCH")
    _require(authorization["runtime_boot_id"] == boot_id, "BOOT_ID_MISMATCH")
    _require(authorization["run_nonce"] == nonce, "NONCE_MISMATCH")
    _require(authorization["infrastructure_target"] in APPROVED_INFRASTRUCTURE, "INFRASTRUCTURE_NOT_APPROVED")
    _check_revocations(authorization["authorization_id"], approval, approval_key_id)

    contract = _fields(export["execution_contract"], CONTRACT_FIELDS, "EXECUTION_CONTRACT_MISMATCH")
    _require(contract["schema"] == CONTRACT_SCHEMA, "EXECUTION_CONTRACT_MISMATCH")
    _require(contract["authorization_id"] == authorization["authorization_id"], "EXECUTION_CONTRACT_MISMATCH")
    _require(contract["run_nonce"] == nonce, "NONCE_MISMATCH")
    _require(contract["runtime_boot_id"] == boot_id, "BOOT_ID_MISMATCH")
    _require(contract["tenant_id"] == tenant_id, "TENANT_MISMATCH")
    _require(contract["candidate_sha"] == source_revision, "SOURCE_REVISION_MISMATCH")
    _require(contract["runtime_revision"] == request["runtime_revision"], "EXECUTION_CONTRACT_MISMATCH")
    _require(contract["infrastructure_target"] in APPROVED_INFRASTRUCTURE, "INFRASTRUCTURE_NOT_APPROVED")
    _require(contract["execution_mode"] == "PRODUCTION", "SYNTHETIC_EXPORT_NOT_LIVE")
    _require(contract["infrastructure_qualified"] is True, "EXECUTION_CONTRACT_MISMATCH")
    qualification = contract["qualification"]
    _require(qualification is not None and contract["qualification_sha256"] == _sha(_canonical(qualification)),
             "QUALIFICATION_DIGEST_MISMATCH")
    qualified = _verify_dsse(
        qualification,
        QUALIFICATION_TYPE,
        approval,
        approval_key_id,
        mismatch="KEY_ID_MISMATCH",
        unsigned="SIGNED_QUALIFICATION_ENVELOPE_REQUIRED",
    )
    _require(
        isinstance(qualified, dict)
        and QUALIFICATION_FIELDS <= set(qualified) <= (QUALIFICATION_FIELDS | QUALIFICATION_OPTIONAL_FIELDS),
        "QUALIFICATION_INVALID",
    )
    _require(
        qualified["schema"] == QUALIFICATION_SCHEMA
        and qualified["approval_key_id"] == approval_key_id
        and qualified["qualified"] is True
        and qualified["infrastructure_target"] == request["infrastructure_target"]
        and qualified["source_revision"] == source_revision
        and qualified["runtime_revision"] == request["runtime_revision"],
        "QUALIFICATION_INVALID",
    )
    now = datetime.now(timezone.utc)
    qualified_at = _moment(qualified["qualified_at"])
    _require(qualified_at <= now + MAX_QUALIFICATION_FUTURE_SKEW, "QUALIFICATION_FROM_FUTURE")
    _require(now - qualified_at <= MAX_QUALIFICATION_AGE, "QUALIFICATION_STALE")
    binding = {name: contract[name] for name in CONTRACT_BINDING_FIELDS.split()}
    _require(
        authorization["execution_contract_binding_sha256"] == _sha(_canonical(binding)),
        "EXECUTION_CONTRACT_BINDING_MISMATCH",
    )

    native = _fields(export["native_export"], NATIVE_EXPORT_FIELDS, "INVALID_COMPLETED_EXPORT")
    _require(native["schema"] == NATIVE_EXPORT_SCHEMA and native["archive_only"] is False, "CURRENT_BOOT_EXPORT_REQUIRED")
    _require(
        native["execution_authorized"] is False
        and native["publication_eligible"] is False
        and native["passive_probe_modified"] is False
        and _storage_acknowledged(native["storage_acknowledgment"]),
        "NATIVE_EXPORT_CLAIMS_INVALID",
    )
    bundle = native["bundle"]
    _require(isinstance(bundle, dict) and set(bundle) == {"schema", "plan", "observations"}, "INVALID_BUNDLE")
    _require(bundle["schema"] == BUNDLE_SCHEMA, "BUNDLE_SCHEMA_MISMATCH")
    plan = _verify_dsse(
        bundle["plan"],
        acceptance.PLAN_TYPE,
        approval,
        approval_key_id,
        mismatch="KEY_ID_MISMATCH",
        unsigned="SIGNED_PLAN_ENVELOPE_REQUIRED",
    )
    _require(plan.get("schema") == PLAN_SCHEMA, "PLAN_SCHEMA_MISMATCH")
    _require(plan.get("source_revision") == source_revision, "SOURCE_REVISION_MISMATCH")
    _require(plan.get("runtime_boot_id") == boot_id, "BOOT_ID_MISMATCH")
    _require(plan.get("run_nonce") == nonce, "NONCE_MISMATCH")
    _require(plan.get("runtime_revision") == request["runtime_revision"], "RUNTIME_REVISION_MISMATCH")
    observations = bundle["observations"]
    _require(isinstance(observations, list) and len(observations) == 5, "COMPLETE_EVIDENCE_REQUIRED")
    plan_hash = _sha(_canonical(plan))
    seen: set[str] = set()
    receipt_completed: list[datetime] = []
    for row in observations:
        _require(isinstance(row, dict) and set(row) == {"receipt", "response_b64", "readback_b64"}, "INVALID_OBSERVATION")
        receipt = _verify_dsse(
            row["receipt"],
            acceptance.RECEIPT_TYPE,
            runtime,
            runtime_key_id,
            mismatch="RUNTIME_KEY_ID_MISMATCH",
            unsigned="SIGNED_RUNTIME_RECEIPT_REQUIRED",
        )
        _require(receipt.get("schema") == RECEIPT_SCHEMA, "RECEIPT_SCHEMA_MISMATCH")
        _require(receipt.get("source_revision") == source_revision, "SOURCE_REVISION_MISMATCH")
        _require(receipt.get("runtime_boot_id") == boot_id, "BOOT_ID_MISMATCH")
        _require(receipt.get("run_nonce") == nonce, "NONCE_MISMATCH")
        _require(receipt.get("runtime_revision") == request["runtime_revision"], "RUNTIME_REVISION_MISMATCH")
        _require(receipt.get("plan_sha256") == plan_hash, "AUTHORITY_BINDING_MISMATCH")
        response = _decode_b64(row["response_b64"])
        readback = _decode_b64(row["readback_b64"])
        _require(receipt.get("response_sha256") == _sha(response), "RESPONSE_HASH_MISMATCH")
        _require(receipt.get("readback_sha256") == _sha(readback), "READBACK_HASH_MISMATCH")
        case_id = receipt.get("case_id")
        _require(isinstance(case_id, str) and case_id not in seen, "CASE_SET_MISMATCH")
        seen.add(case_id)
        receipt_completed.append(_moment(receipt.get("completed_at")))

    bracket = _fields(export["storage_bracket"], BRACKET_FIELDS, "STORAGE_BRACKET_REQUIRED")
    _require(bracket["source_revision"] == source_revision, "SOURCE_REVISION_MISMATCH")
    _require(bracket["runtime_revision"] == request["runtime_revision"], "RUNTIME_REVISION_MISMATCH")
    _require(bracket["runtime_boot_id"] == boot_id, "BOOT_ID_MISMATCH")

    completed = _moment(export["completed_at"])
    issued, expires = _moment(authorization["issued_at"]), _moment(authorization["expires_at"])
    _require(issued <= completed <= expires, "COMPLETION_OUTSIDE_APPROVAL_VALIDITY")
    _require(issued <= now <= expires, "APPROVAL_EXPIRED")
    # #4825 stamps export completed_at at seal time, which is at or after the
    # runtime-signed receipt completion times. A restated earlier stamp is refused.
    _require(receipt_completed and max(receipt_completed) <= completed <= now, "COMPLETED_AT_MISMATCH")

    # Use the asset, custodian-bound request and pinned keys, never the native
    # plan or its receipts, to establish the independent acceptance context.
    context = acceptance.AdmissionContext(
        source_revision=source_revision,
        runtime_revision=qualified["runtime_revision"],
        runtime_boot_id=boot_id,
        run_nonce=nonce,
        authority_public_key=_public_pem(approval),
        authority_key_id=approval_key_id,
        runtime_public_key=_public_pem(runtime),
        runtime_key_id=runtime_key_id,
    )
    try:
        acceptance.validate(bundle, context, now=now)
    except acceptance.EvidenceError as exc:
        raise ProofRejected(str(exc)) from None

    return {"export_sha256": export_digest(submitted), "key_id": approval_key_id, "run_nonce": nonce}
