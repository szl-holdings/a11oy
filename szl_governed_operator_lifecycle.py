#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
# (c) 2026 Lutar, Stephen P. - SZL Holdings - ORCID 0009-0001-0110-4173
"""Governed operator lifecycle for execution-readiness evidence.

Taxonomy: governance + provenance. This module is a separate, fail-closed
operator path. It does not replace the live Series-A observer, does not
weaken GET-only collection, and does not treat a synthetic fixture as live
execution or protected-main re-admission.

Stages:
  request -> independent signed authorization -> bounded execution gate ->
  immutable completed export -> GET-only collection -> independent verify ->
  re-admission verdict.

Signing matches the execution-acceptance convention already used by this
repository: DSSE PAE, ECDSA P-256 over SHA-256, and key IDs equal to
SHA-256 of the normalized SubjectPublicKeyInfo PEM. Pins, tenant, revisions,
boot, nonce, revocation and infrastructure qualification come from the
caller's independent context, never from the submitted evidence.
"""
from __future__ import annotations

import base64
from datetime import datetime, timedelta, timezone
import fcntl
import json
import os
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from tools import execution_acceptance as acceptance

REQUEST_SCHEMA = "szl.governed-execution-request/v1"
AUTHORIZATION_SCHEMA = "szl.governed-execution-authorization/v1"
AUTHORIZATION_TYPE = "application/vnd.szl.governed-execution-authorization.v1+json"
EXPORT_TYPE = "application/vnd.szl.governed-execution-export.v1+json"
INFRA_SCHEMA = "szl.approved-infrastructure-pin/v1"
RECORD_SCHEMA = "szl.governed-execution-record/v1"
EXPORT_SCHEMA = "szl.governed-execution-export/v1"
COLLECTION_SCHEMA = "szl.governed-execution-collection/v1"
VERDICT_SCHEMA = "szl.governed-execution-readmission/v1"
REVOCATION_SCHEMA = "szl.governed-execution-revocation/v1"
BUNDLE_SCHEMA = "szl.governed-synthetic-observation/v1"
STORAGE_ACK_SCHEMA = "szl.governed-synthetic-storage/v1"
LEDGER_SCHEMA = "szl.governed-nonce-ledger/v1"
MAX_AGE = timedelta(minutes=15)
SCOPE = "BOUNDED_FIVE_CASE_OBSERVATION"
SYNTHETIC = "SYNTHETIC_FIXTURE"
LIVE = "LIVE"
QUALIFIED = "QUALIFIED"
UNQUALIFIED = "UNQUALIFIED"
SYNTHETIC_LIMITATION = (
    "Synthetic fixture only; no live request, model call or provider dispatch."
)

REQUEST_FIELDS = (
    "schema request_id tenant_id source_revision runtime_revision boot_id nonce "
    "requested_at expires_at approved_infrastructure qualification_pin scope"
)
AUTHORIZATION_FIELDS = (
    "schema approval_id request_sha256 tenant_id source_revision runtime_revision "
    "boot_id nonce approved_infrastructure qualification_pin authorized_at expires_at key_id"
)
INFRA_FIELDS = (
    "schema infrastructure_id qualification source_revision runtime_revision pin"
)
RECORD_FIELDS = (
    "schema provenance live_execution infrastructure_id qualification "
    "started_at completed_at status request_sha256 approval_id nonce"
)
EXPORT_FIELDS = (
    "schema request request_sha256 authorization authorization_key_id approval_id "
    "execution observation_export storage_sha256 export_signature export_sha256 "
    "tenant_id provenance live_execution publication_eligible execution_authorized "
    "protected_main_readmitted"
)
EXPORT_SIGNED_FIELDS = (
    "schema request request_sha256 authorization authorization_key_id approval_id "
    "execution observation_export storage_sha256 tenant_id provenance live_execution "
    "publication_eligible execution_authorized protected_main_readmitted"
)
REVOCATION_FIELDS = "schema revoked_key_ids revoked_approval_ids"
OBSERVATION_EXPORT_FIELDS = (
    "schema bundle storage_acknowledgment archive_only publication_eligible "
    "execution_authorized passive_probe_modified"
)
BUNDLE_FIELDS = (
    "schema label live_execution request_sha256 nonce tenant_id source_revision "
    "runtime_revision boot_id completed_at limitation"
)
STORAGE_ACK_FIELDS = "schema label sha256"
COLLECTION_FIELDS = (
    "schema method collected_at export_sha256 storage_sha256 provenance "
    "live_execution execution_authorized provider_state_changed "
    "protected_main_readmitted"
)


class LifecycleBlocked(ValueError):
    """Stable fail-closed diagnostic. Never include secret or evidence text."""


def require(condition, code):
    if condition is not True:
        raise LifecycleBlocked(code)


def utcnow():
    return datetime.now(timezone.utc)


def stamp(value):
    return value.isoformat().replace("+00:00", "Z")


def request_digest(request):
    return acceptance.digest(acceptance.canonical(request))


def export_signed_body(export):
    return {name: export[name] for name in EXPORT_SIGNED_FIELDS.split()}


def export_digest(export):
    body = {key: value for key, value in export.items() if key != "export_sha256"}
    return acceptance.digest(acceptance.canonical(body))


def _exact(value, expected, code):
    try:
        return acceptance.fields(value, expected, code)
    except acceptance.EvidenceError:
        raise LifecycleBlocked(code) from None


LEDGER_ACTIONS = ("execute", "verify")


class NonceLedger:
    """Single-use nonce ledger. A consumed nonce cannot be replayed."""

    def __init__(self):
        self._used = set()

    def consume(self, nonce, action="execute"):
        require(type(nonce) is str and acceptance.HEX64.fullmatch(nonce) is not None,
                "RUN_NONCE_REQUIRED")
        require(action in LEDGER_ACTIONS, "NONCE_LEDGER_ACTION_INVALID")
        require((nonce, action) not in self._used, "NONCE_REPLAYED")
        self._used.add((nonce, action))

    def seen(self, nonce, action="execute"):
        return (nonce, action) in self._used


class FileNonceLedger(NonceLedger):
    """Process-shared nonce ledger persisted as JSONL under an exclusive lock."""

    def __init__(self, path):
        super().__init__()
        self.path = Path(path)
        require(self.path.name not in ("", ".", ".."), "NONCE_LEDGER_PATH_REQUIRED")

    def _read_used(self, handle):
        handle.seek(0)
        used = set()
        for line in handle.read().splitlines():
            if not line.strip():
                continue
            try:
                row = json.loads(line)
            except json.JSONDecodeError:
                raise LifecycleBlocked("NONCE_LEDGER_INVALID") from None
            require(type(row) is dict and set(row) == {"schema", "nonce", "action"}
                    and row["schema"] == LEDGER_SCHEMA
                    and type(row["nonce"]) is str
                    and acceptance.HEX64.fullmatch(row["nonce"]) is not None
                    and row["action"] in LEDGER_ACTIONS,
                    "NONCE_LEDGER_INVALID")
            used.add((row["nonce"], row["action"]))
        return used

    def seen(self, nonce, action="execute"):
        require(type(nonce) is str and acceptance.HEX64.fullmatch(nonce) is not None,
                "RUN_NONCE_REQUIRED")
        require(action in LEDGER_ACTIONS, "NONCE_LEDGER_ACTION_INVALID")
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.path.open("a+", encoding="utf-8") as handle:
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
            try:
                return (nonce, action) in self._read_used(handle)
            finally:
                fcntl.flock(handle.fileno(), fcntl.LOCK_UN)

    def consume(self, nonce, action="execute"):
        require(type(nonce) is str and acceptance.HEX64.fullmatch(nonce) is not None,
                "RUN_NONCE_REQUIRED")
        require(action in LEDGER_ACTIONS, "NONCE_LEDGER_ACTION_INVALID")
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.path.open("a+", encoding="utf-8") as handle:
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
            try:
                used = self._read_used(handle)
                require((nonce, action) not in used, "NONCE_REPLAYED")
                handle.seek(0, os.SEEK_END)
                handle.write(json.dumps(
                    {"schema": LEDGER_SCHEMA, "nonce": nonce, "action": action},
                    sort_keys=True, separators=(",", ":")) + "\n")
                handle.flush()
                os.fsync(handle.fileno())
            finally:
                fcntl.flock(handle.fileno(), fcntl.LOCK_UN)


def parse_revocation(value):
    if value is None:
        return {"schema": REVOCATION_SCHEMA, "revoked_key_ids": [], "revoked_approval_ids": []}
    _exact(value, REVOCATION_FIELDS, "INVALID_REVOCATION_LIST")
    require(value["schema"] == REVOCATION_SCHEMA, "REVOCATION_SCHEMA_MISMATCH")
    for name in ("revoked_key_ids", "revoked_approval_ids"):
        rows = value[name]
        require(type(rows) is list and len(rows) <= 256, "INVALID_REVOCATION_LIST")
        require(all(type(item) is str and acceptance.HEX64.fullmatch(item) is not None for item in rows),
                "INVALID_REVOCATION_LIST")
        require(len(set(rows)) == len(rows), "INVALID_REVOCATION_LIST")
    return value


def parse_infrastructure(pin):
    _exact(pin, INFRA_FIELDS, "INVALID_INFRASTRUCTURE_PIN")
    require(pin["schema"] == INFRA_SCHEMA, "INFRASTRUCTURE_SCHEMA_MISMATCH")
    acceptance.text(pin["infrastructure_id"], "INFRASTRUCTURE_ID_REQUIRED")
    require(pin["qualification"] in (QUALIFIED, UNQUALIFIED, SYNTHETIC),
            "INFRASTRUCTURE_QUALIFICATION_INVALID")
    require(acceptance.SHA40.fullmatch(pin["source_revision"] or "") is not None
            and acceptance.SHA40.fullmatch(pin["runtime_revision"] or "") is not None,
            "EXACT_EXECUTION_REVISIONS_REQUIRED")
    expected = acceptance.digest(acceptance.canonical({
        "infrastructure_id": pin["infrastructure_id"],
        "qualification": pin["qualification"],
        "source_revision": pin["source_revision"],
        "runtime_revision": pin["runtime_revision"],
    }))
    require(pin["pin"] == expected, "INFRASTRUCTURE_PIN_MISMATCH")
    return pin


def infrastructure_pin(infrastructure_id, qualification, source_revision, runtime_revision):
    pin = {
        "schema": INFRA_SCHEMA,
        "infrastructure_id": infrastructure_id,
        "qualification": qualification,
        "source_revision": source_revision,
        "runtime_revision": runtime_revision,
        "pin": acceptance.digest(acceptance.canonical({
            "infrastructure_id": infrastructure_id,
            "qualification": qualification,
            "source_revision": source_revision,
            "runtime_revision": runtime_revision,
        })),
    }
    return parse_infrastructure(pin)


def _window(start, end, now, code):
    require(isinstance(now, datetime) and now.tzinfo is not None
            and now.utcoffset() == timedelta(0), "UTC_NOW_REQUIRED")
    begin, finish = acceptance.moment(start), acceptance.moment(end)
    require(begin <= now <= finish and timedelta(0) < finish - begin <= MAX_AGE, code)
    return begin, finish


def build_request(*, request_id, tenant_id, source_revision, runtime_revision, boot_id,
                  nonce, requested_at, expires_at, infrastructure):
    pin = parse_infrastructure(infrastructure)
    request = {
        "schema": REQUEST_SCHEMA,
        "request_id": request_id,
        "tenant_id": tenant_id,
        "source_revision": source_revision,
        "runtime_revision": runtime_revision,
        "boot_id": boot_id,
        "nonce": nonce,
        "requested_at": requested_at,
        "expires_at": expires_at,
        "approved_infrastructure": pin["infrastructure_id"],
        "qualification_pin": pin["pin"],
        "scope": SCOPE,
    }
    return validate_request(request, now=acceptance.moment(requested_at))


def validate_request(request, *, now=None):
    now = utcnow() if now is None else now
    _exact(request, REQUEST_FIELDS, "INVALID_EXECUTION_REQUEST")
    require(request["schema"] == REQUEST_SCHEMA, "REQUEST_SCHEMA_MISMATCH")
    require(acceptance.HEX64.fullmatch(request["request_id"] or "") is not None, "REQUEST_ID_REQUIRED")
    acceptance.text(request["tenant_id"], "TENANT_REQUIRED")
    require(acceptance.SHA40.fullmatch(request["source_revision"] or "") is not None
            and acceptance.SHA40.fullmatch(request["runtime_revision"] or "") is not None,
            "EXACT_EXECUTION_REVISIONS_REQUIRED")
    acceptance.text(request["boot_id"], "BOOT_ID_REQUIRED")
    require(acceptance.HEX64.fullmatch(request["nonce"] or "") is not None, "RUN_NONCE_REQUIRED")
    require(acceptance.HEX64.fullmatch(request["qualification_pin"] or "") is not None,
            "INFRASTRUCTURE_PIN_REQUIRED")
    acceptance.text(request["approved_infrastructure"], "INFRASTRUCTURE_ID_REQUIRED")
    require(request["scope"] == SCOPE, "EXECUTION_SCOPE_INVALID")
    _window(request["requested_at"], request["expires_at"], now, "REQUEST_EXPIRED_OR_INVALID")
    return request


def _sign(payload, payload_type, private_key, key_id):
    from cryptography.hazmat.primitives import hashes
    from cryptography.hazmat.primitives.asymmetric import ec

    require(payload_type in (AUTHORIZATION_TYPE, EXPORT_TYPE), "SIGNING_SCOPE_INVALID")
    raw = acceptance.canonical(payload)
    kind = payload_type.encode("utf-8")
    pae = b"DSSEv1 " + str(len(kind)).encode() + b" " + kind + b" " + str(len(raw)).encode() + b" " + raw
    signature = private_key.sign(pae, ec.ECDSA(hashes.SHA256()))
    return {
        "payloadType": payload_type,
        "payload": base64.b64encode(raw).decode(),
        "signatures": [{"keyid": key_id, "sig": base64.b64encode(signature).decode()}],
    }


def sign_authorization(request, private_key, public_pem, key_id, *, approval_id,
                       authorized_at, expires_at, now=None):
    """Independent custodian signs a request digest. CI never holds this key."""
    now = utcnow() if now is None else now
    validate_request(request, now=now)
    acceptance.public_key(public_pem if type(public_pem) is bytes else public_pem.encode(), key_id)
    payload = {
        "schema": AUTHORIZATION_SCHEMA,
        "approval_id": approval_id,
        "request_sha256": request_digest(request),
        "tenant_id": request["tenant_id"],
        "source_revision": request["source_revision"],
        "runtime_revision": request["runtime_revision"],
        "boot_id": request["boot_id"],
        "nonce": request["nonce"],
        "approved_infrastructure": request["approved_infrastructure"],
        "qualification_pin": request["qualification_pin"],
        "authorized_at": authorized_at,
        "expires_at": expires_at,
        "key_id": key_id,
    }
    require(acceptance.HEX64.fullmatch(approval_id or "") is not None, "APPROVAL_ID_REQUIRED")
    _window(authorized_at, expires_at, now, "APPROVAL_EXPIRED_OR_INVALID")
    return _sign(payload, AUTHORIZATION_TYPE, private_key, key_id)


def _verify_envelope(envelope, payload_type, authority_public_key, authority_key_id):
    try:
        key = acceptance.public_key(
            authority_public_key if type(authority_public_key) is bytes
            else authority_public_key.encode(),
            authority_key_id)
        return acceptance.verify(envelope, payload_type, key, authority_key_id)
    except acceptance.EvidenceError as exc:
        code = str(exc)
        if code == "SIGNER_MISMATCH":
            raise LifecycleBlocked("KEY_ID_MISMATCH") from None
        if code == "PUBLIC_KEY_PIN_MISMATCH":
            raise LifecycleBlocked("UNKNOWN_KEY_ID") from None
        raise LifecycleBlocked(code) from None


def verify_authorization(envelope, request, *, authority_public_key, authority_key_id,
                         revocation=None, now=None):
    now = utcnow() if now is None else now
    validate_request(request, now=now)
    revoked = parse_revocation(revocation)
    require(type(authority_key_id) is str and acceptance.HEX64.fullmatch(authority_key_id) is not None,
            "PUBLIC_KEY_PIN_REQUIRED")
    require(authority_key_id not in revoked["revoked_key_ids"], "KEY_REVOKED")
    payload = _verify_envelope(envelope, AUTHORIZATION_TYPE, authority_public_key, authority_key_id)
    _exact(payload, AUTHORIZATION_FIELDS, "INVALID_AUTHORIZATION")
    require(payload["schema"] == AUTHORIZATION_SCHEMA, "AUTHORIZATION_SCHEMA_MISMATCH")
    require(payload["key_id"] == authority_key_id, "KEY_ID_MISMATCH")
    require(payload["approval_id"] not in revoked["revoked_approval_ids"], "APPROVAL_REVOKED")
    require(payload["request_sha256"] == request_digest(request), "AUTHORIZATION_REQUEST_MISMATCH")
    bindings = ("tenant_id", "source_revision", "runtime_revision", "boot_id", "nonce",
                "approved_infrastructure", "qualification_pin")
    require(all(payload[name] == request[name] for name in bindings), "AUTHORIZATION_BINDING_MISMATCH")
    _window(payload["authorized_at"], payload["expires_at"], now, "APPROVAL_EXPIRED_OR_INVALID")
    return payload


def _match_context(request, context):
    require(type(context) is dict, "INDEPENDENT_CONTEXT_REQUIRED")
    require(context.get("tenant_id") == request["tenant_id"], "TENANT_MISMATCH")
    require(context.get("source_revision") == request["source_revision"], "SOURCE_REVISION_MISMATCH")
    require(context.get("runtime_revision") == request["runtime_revision"], "RUNTIME_REVISION_MISMATCH")
    require(context.get("boot_id") == request["boot_id"], "BOOT_ID_MISMATCH")
    require(context.get("nonce") == request["nonce"], "RUN_NONCE_MISMATCH")


def admit_execution(request, authorization, *, context, infrastructure, ledger,
                    authority_public_key, authority_key_id, revocation=None,
                    operator_present=True, provenance=SYNTHETIC, now=None):
    """Fail-closed pre-execution gate. Absence of an operator never proceeds."""
    now = utcnow() if now is None else now
    require(operator_present is True, "OPERATOR_REQUIRED")
    require(authorization is not None, "AUTHORIZATION_REQUIRED")
    validate_request(request, now=now)
    _match_context(request, context)
    pin = parse_infrastructure(infrastructure)
    require(pin["infrastructure_id"] == request["approved_infrastructure"],
            "INFRASTRUCTURE_ID_MISMATCH")
    require(pin["pin"] == request["qualification_pin"], "INFRASTRUCTURE_PIN_MISMATCH")
    require(pin["source_revision"] == request["source_revision"]
            and pin["runtime_revision"] == request["runtime_revision"],
            "INFRASTRUCTURE_REVISION_MISMATCH")
    payload = verify_authorization(
        authorization, request, authority_public_key=authority_public_key,
        authority_key_id=authority_key_id, revocation=revocation, now=now)
    require(isinstance(ledger, NonceLedger), "NONCE_LEDGER_REQUIRED")
    require(not ledger.seen(request["nonce"], action="execute"), "NONCE_REPLAYED")
    if provenance == LIVE:
        require(pin["qualification"] == QUALIFIED, "INFRASTRUCTURE_UNQUALIFIED")
        raise LifecycleBlocked("LIVE_DISPATCH_NOT_PERFORMED")
    require(provenance == SYNTHETIC, "PROVENANCE_INVALID")
    require(pin["qualification"] == SYNTHETIC, "SYNTHETIC_INFRASTRUCTURE_REQUIRED")
    return payload


def _synthetic_observation_export(request, now):
    bundle = {
        "schema": BUNDLE_SCHEMA,
        "label": SYNTHETIC,
        "live_execution": False,
        "request_sha256": request_digest(request),
        "nonce": request["nonce"],
        "tenant_id": request["tenant_id"],
        "source_revision": request["source_revision"],
        "runtime_revision": request["runtime_revision"],
        "boot_id": request["boot_id"],
        "completed_at": stamp(now),
        "limitation": SYNTHETIC_LIMITATION,
    }
    return {
        "schema": "szl.execution-observation-export/v1",
        "bundle": bundle,
        "storage_acknowledgment": {
            "schema": STORAGE_ACK_SCHEMA,
            "label": SYNTHETIC,
            "sha256": acceptance.digest(acceptance.canonical(bundle)),
        },
        "archive_only": False,
        "publication_eligible": False,
        "execution_authorized": False,
        "passive_probe_modified": False,
    }


def execute_bounded(request, authorization, *, context, infrastructure, ledger,
                    authority_public_key, authority_key_id, authority_private_key=None,
                    revocation=None, operator_present=True, provenance=SYNTHETIC, now=None):
    """Bounded synthetic execution. Live dispatch is refused in this module."""
    now = utcnow() if now is None else now
    payload = admit_execution(
        request, authorization, context=context, infrastructure=infrastructure,
        ledger=ledger, authority_public_key=authority_public_key,
        authority_key_id=authority_key_id, revocation=revocation,
        operator_present=operator_present, provenance=provenance, now=now)
    authorized_at = acceptance.moment(payload["authorized_at"])
    require(authorized_at <= now <= acceptance.moment(payload["expires_at"]),
            "EXECUTION_TIME_INVALID")
    require(authority_private_key is not None, "EXPORT_SIGNER_REQUIRED")
    ledger.consume(request["nonce"], action="execute")
    observation = _synthetic_observation_export(request, now)
    storage_sha256 = acceptance.digest(acceptance.canonical(observation))
    record = {
        "schema": RECORD_SCHEMA,
        "provenance": SYNTHETIC,
        "live_execution": False,
        "infrastructure_id": request["approved_infrastructure"],
        "qualification": SYNTHETIC,
        "started_at": stamp(now),
        "completed_at": stamp(now),
        "status": "COMPLETED",
        "request_sha256": request_digest(request),
        "approval_id": payload["approval_id"],
        "nonce": request["nonce"],
    }
    export = {
        "schema": EXPORT_SCHEMA,
        "request": request,
        "request_sha256": request_digest(request),
        "authorization": authorization,
        "authorization_key_id": authority_key_id,
        "approval_id": payload["approval_id"],
        "execution": record,
        "observation_export": observation,
        "storage_sha256": storage_sha256,
        "tenant_id": request["tenant_id"],
        "provenance": SYNTHETIC,
        "live_execution": False,
        "publication_eligible": False,
        "execution_authorized": False,
        "protected_main_readmitted": False,
    }
    export["export_signature"] = _sign(
        export_signed_body(export), EXPORT_TYPE, authority_private_key, authority_key_id)
    export["export_sha256"] = export_digest(export)
    return export


def _moment(value, code):
    try:
        return acceptance.moment(value)
    except acceptance.EvidenceError:
        raise LifecycleBlocked(code) from None


def _validate_execution_times(record, bundle, authorization, request):
    started = _moment(record["started_at"], "EXECUTION_TIME_INVALID")
    completed = _moment(record["completed_at"], "EXECUTION_TIME_INVALID")
    bundle_completed = _moment(bundle["completed_at"], "EXECUTION_TIME_INVALID")
    authorized = _moment(authorization["authorized_at"], "EXECUTION_TIME_INVALID")
    expires = _moment(authorization["expires_at"], "EXECUTION_TIME_INVALID")
    requested = _moment(request["requested_at"], "EXECUTION_TIME_INVALID")
    request_expires = _moment(request["expires_at"], "EXECUTION_TIME_INVALID")
    require(completed >= started, "EXECUTION_TIME_INVALID")
    require(started >= authorized, "EXECUTION_TIME_INVALID")
    require(completed <= expires, "EXECUTION_TIME_INVALID")
    require(requested <= started <= completed <= request_expires, "EXECUTION_TIME_INVALID")
    require(bundle_completed == completed, "EXECUTION_TIME_INVALID")
    require(timedelta(0) <= completed - started <= MAX_AGE, "EXECUTION_TIME_INVALID")


def validate_export(export, *, context, infrastructure, authority_public_key,
                    authority_key_id, revocation=None, stored_sha256=None, now=None):
    now = utcnow() if now is None else now
    require(type(export) is dict, "MALFORMED_EXPORT")
    _exact(export, EXPORT_FIELDS, "MALFORMED_EXPORT")
    require(export["schema"] == EXPORT_SCHEMA, "EXPORT_SCHEMA_MISMATCH")
    require(export["provenance"] == SYNTHETIC and export["live_execution"] is False,
            "LIVE_EXECUTION_CLAIM_FORBIDDEN")
    require(export["publication_eligible"] is False
            and export["execution_authorized"] is False
            and export["protected_main_readmitted"] is False,
            "EXPORT_AUTHORITY_CLAIM_FORBIDDEN")
    request = export["request"]
    validate_request(request, now=now)
    _match_context(request, context)
    require(export["request_sha256"] == request_digest(request), "REQUEST_DIGEST_MISMATCH")
    require(export["tenant_id"] == request["tenant_id"], "TENANT_MISMATCH")
    require(export["authorization_key_id"] == authority_key_id, "KEY_ID_MISMATCH")
    payload = verify_authorization(
        export["authorization"], request, authority_public_key=authority_public_key,
        authority_key_id=authority_key_id, revocation=revocation, now=now)
    require(export["approval_id"] == payload["approval_id"], "APPROVAL_ID_MISMATCH")
    pin = parse_infrastructure(infrastructure)
    require(pin["pin"] == request["qualification_pin"], "INFRASTRUCTURE_PIN_MISMATCH")
    require(pin["infrastructure_id"] == request["approved_infrastructure"],
            "INFRASTRUCTURE_ID_MISMATCH")
    record = export["execution"]
    _exact(record, RECORD_FIELDS, "MALFORMED_EXPORT")
    require(record["schema"] == RECORD_SCHEMA and record["status"] == "COMPLETED"
            and record["provenance"] == SYNTHETIC and record["live_execution"] is False
            and record["nonce"] == request["nonce"]
            and record["request_sha256"] == export["request_sha256"]
            and record["approval_id"] == export["approval_id"]
            and record["infrastructure_id"] == request["approved_infrastructure"]
            and record["qualification"] == SYNTHETIC,
            "EXECUTION_RECORD_MISMATCH")
    observation = export["observation_export"]
    _exact(observation, OBSERVATION_EXPORT_FIELDS, "MALFORMED_EXPORT")
    actual_storage = acceptance.digest(acceptance.canonical(observation))
    require(export["storage_sha256"] == actual_storage, "STORAGE_DRIFT")
    if stored_sha256 is not None:
        require(stored_sha256 == actual_storage, "STORAGE_DRIFT")
    require(observation["schema"] == "szl.execution-observation-export/v1"
            and observation["archive_only"] is False
            and observation["publication_eligible"] is False
            and observation["execution_authorized"] is False
            and observation["passive_probe_modified"] is False,
            "OBSERVATION_EXPORT_INVALID")
    bundle = observation["bundle"]
    _exact(bundle, BUNDLE_FIELDS, "MALFORMED_EXPORT")
    require(bundle["schema"] == BUNDLE_SCHEMA and bundle["label"] == SYNTHETIC
            and bundle["live_execution"] is False
            and bundle["limitation"] == SYNTHETIC_LIMITATION,
            "SYNTHETIC_OBSERVATION_REQUIRED")
    require(bundle["tenant_id"] == request["tenant_id"]
            and bundle["tenant_id"] == payload["tenant_id"]
            and bundle["source_revision"] == request["source_revision"]
            and bundle["source_revision"] == payload["source_revision"]
            and bundle["runtime_revision"] == request["runtime_revision"]
            and bundle["runtime_revision"] == payload["runtime_revision"]
            and bundle["boot_id"] == request["boot_id"]
            and bundle["boot_id"] == payload["boot_id"]
            and bundle["nonce"] == request["nonce"]
            and bundle["nonce"] == payload["nonce"]
            and bundle["request_sha256"] == export["request_sha256"]
            and bundle["request_sha256"] == payload["request_sha256"],
            "BUNDLE_BINDING_MISMATCH")
    ack = observation["storage_acknowledgment"]
    _exact(ack, STORAGE_ACK_FIELDS, "MALFORMED_EXPORT")
    require(ack["schema"] == STORAGE_ACK_SCHEMA and ack["label"] == SYNTHETIC,
            "STORAGE_ACKNOWLEDGMENT_INVALID")
    require(ack["sha256"] == acceptance.digest(acceptance.canonical(bundle)), "STORAGE_DRIFT")
    _validate_execution_times(record, bundle, payload, request)
    signed = _verify_envelope(
        export["export_signature"], EXPORT_TYPE, authority_public_key, authority_key_id)
    require(signed == export_signed_body(export), "EXPORT_SIGNATURE_MISMATCH")
    require(export["export_sha256"] == export_digest(export), "STORAGE_DRIFT")
    return {
        "schema": "szl.governed-execution-export-validation/v1",
        "binding_checks_passed": True,
        "export_sha256": export["export_sha256"],
        "storage_sha256": export["storage_sha256"],
        "provenance": SYNTHETIC,
        "live_execution": False,
        "publication_eligible": False,
        "execution_authorized": False,
        "protected_main_readmitted": False,
    }


def collect_completed_export(fetch, *, operator_token, tenant, context, infrastructure,
                             authority_public_key, authority_key_id, revocation=None,
                             now=None):
    """GET-only collection of an already completed lifecycle export."""
    require(type(operator_token) is str and bool(operator_token)
            and type(tenant) is str and bool(tenant)
            and not any(character in operator_token + tenant for character in "\r\n"),
            "OPERATOR_REQUIRED")
    require(type(context) is dict and context.get("tenant_id") == tenant, "TENANT_MISMATCH")
    require(callable(fetch), "GET_ONLY_FETCH_REQUIRED")
    export = fetch(operator_token, tenant)
    require(type(export) is dict, "MALFORMED_EXPORT")
    if export.get("error") == "OPERATOR_REQUIRED":
        raise LifecycleBlocked("OPERATOR_REQUIRED")
    request = export.get("request")
    bundle = ((export.get("observation_export") or {}).get("bundle")
              if type(export.get("observation_export")) is dict else None)
    require(export.get("tenant_id") == tenant, "TENANT_MISMATCH")
    require(type(request) is dict and request.get("tenant_id") == tenant, "TENANT_MISMATCH")
    require(type(bundle) is dict and bundle.get("tenant_id") == tenant, "TENANT_MISMATCH")
    report = validate_export(
        export, context=context, infrastructure=infrastructure,
        authority_public_key=authority_public_key, authority_key_id=authority_key_id,
        revocation=revocation, now=now)
    return export, {
        "schema": COLLECTION_SCHEMA,
        "method": "GET_ONLY",
        "collected_at": stamp(now or utcnow()),
        "export_sha256": report["export_sha256"],
        "storage_sha256": report["storage_sha256"],
        "provenance": SYNTHETIC,
        "live_execution": False,
        "execution_authorized": False,
        "provider_state_changed": False,
        "protected_main_readmitted": False,
    }


def verify_lifecycle(export, *, context, infrastructure, authority_public_key,
                     authority_key_id, collection, ledger, revocation=None, now=None):
    """Independent offline verification of the full governed chain."""
    now = utcnow() if now is None else now
    require(collection is not None, "COLLECTION_REQUIRED")
    require(isinstance(ledger, NonceLedger), "NONCE_LEDGER_REQUIRED")
    report = validate_export(
        export, context=context, infrastructure=infrastructure,
        authority_public_key=authority_public_key, authority_key_id=authority_key_id,
        revocation=revocation, now=now)
    _exact(collection, COLLECTION_FIELDS, "COLLECTION_BINDING_MISMATCH")
    require(collection["schema"] == COLLECTION_SCHEMA
            and collection["method"] == "GET_ONLY"
            and collection["export_sha256"] == report["export_sha256"]
            and collection["storage_sha256"] == report["storage_sha256"]
            and collection["provenance"] == SYNTHETIC
            and collection["live_execution"] is False
            and collection["execution_authorized"] is False
            and collection["provider_state_changed"] is False
            and collection["protected_main_readmitted"] is False,
            "COLLECTION_BINDING_MISMATCH")
    nonce = export["request"]["nonce"]
    require(not ledger.seen(nonce, action="verify"), "NONCE_REPLAYED")
    ledger.consume(nonce, action="verify")
    return {
        "schema": VERDICT_SCHEMA,
        "status": "SYNTHETIC_CHAIN_VERIFIED",
        "reason": "SYNTHETIC_FIXTURE_IS_NOT_LIVE_READMISSION",
        "export_sha256": report["export_sha256"],
        "provenance": SYNTHETIC,
        "live_execution": False,
        "publication_eligible": False,
        "execution_authorized": False,
        "protected_main_readmitted": False,
        "limitation": "Offline synthetic chain verified. Live protected-main re-admission "
                      "still requires an independently admitted current-boot export and "
                      "the existing GET-only collector.",
    }


def readmission_verdict(export, **kwargs):
    """Re-admission remains fail-closed for synthetic fixtures."""
    verdict = verify_lifecycle(export, **kwargs)
    require(verdict["protected_main_readmitted"] is False, "SYNTHETIC_READMISSION_FORBIDDEN")
    return verdict
