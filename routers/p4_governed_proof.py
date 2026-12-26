"""routers/p4_governed_proof.py — governed execution-proof verification for P4.

A caller cannot make an asset REAL_EXECUTION by saying so. A REAL_EXECUTION
proof must carry a governed execution export
(``szl.governed-execution-export/v1``, the P0 governed operator lifecycle
contract) whose DSSE envelope is signed by the configured custodian
ECDSA P-256 key, whose export digest matches, and which is bound to this
tenant and source revision.

The governed lifecycle currently labels every export it produces
``SYNTHETIC_FIXTURE`` with ``live_execution: false``. Such an export is valid
evidence of the synthetic lifecycle only, so it is refused here with
SYNTHETIC_EXPORT_NOT_LIVE. Until a live, custodian-signed export exists,
REAL_EXECUTION stays unreachable and VERIFIED stays NOT_VERIFIED.

Trust anchors come from the environment, never from the request:
  A11OY_P4_GOVERNED_EXPORT_PUBKEY_PEM   custodian public key (PEM)
  A11OY_P4_GOVERNED_EXPORT_KEY_ID       sha256 of the normalized SPKI PEM
  A11OY_P4_GOVERNED_REVOKED_KEY_IDS     optional comma-separated key ids

SPDX-License-Identifier: Apache-2.0
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import json
import os
from typing import Any

EXPORT_SCHEMA = "szl.governed-execution-export/v1"
EXPORT_TYPE = "application/vnd.szl.governed-execution-export.v1+json"
EXPORT_FIELDS = frozenset(
    "schema request request_sha256 authorization authorization_key_id approval_id "
    "execution observation_export storage_sha256 export_signature export_sha256 "
    "tenant_id provenance live_execution publication_eligible execution_authorized "
    "protected_main_readmitted".split()
)
EXPORT_SIGNED_FIELDS = tuple(
    "schema request request_sha256 authorization authorization_key_id approval_id "
    "execution observation_export storage_sha256 tenant_id provenance live_execution "
    "publication_eligible execution_authorized protected_main_readmitted".split()
)
LIVE = "LIVE"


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
    return _sha(_canonical({k: v for k, v in export.items() if k != "export_sha256"}))


def _b64(value: Any, limit: int) -> bytes:
    _require(isinstance(value, str) and len(value) <= limit * 2, "MALFORMED_EXPORT_SIGNATURE")
    try:
        return base64.b64decode(value, validate=True)
    except (binascii.Error, ValueError):
        raise ProofRejected("MALFORMED_EXPORT_SIGNATURE") from None


def _trust_anchor() -> tuple[Any, str, set[str]]:
    pem = (os.environ.get("A11OY_P4_GOVERNED_EXPORT_PUBKEY_PEM") or "").strip()
    key_id = (os.environ.get("A11OY_P4_GOVERNED_EXPORT_KEY_ID") or "").strip()
    _require(pem and key_id, "GOVERNED_EXPORT_TRUST_UNCONFIGURED")
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import ec

    try:
        key = serialization.load_pem_public_key(pem.encode())
    except (ValueError, TypeError):
        raise ProofRejected("GOVERNED_EXPORT_TRUST_INVALID") from None
    _require(
        isinstance(key, ec.EllipticCurvePublicKey) and isinstance(key.curve, ec.SECP256R1),
        "GOVERNED_EXPORT_TRUST_INVALID",
    )
    normalized = key.public_bytes(
        serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo
    ).strip()
    _require(_sha(normalized) == key_id, "GOVERNED_EXPORT_KEY_PIN_MISMATCH")
    revoked = {
        item.strip()
        for item in (os.environ.get("A11OY_P4_GOVERNED_REVOKED_KEY_IDS") or "").split(",")
        if item.strip()
    }
    return key, key_id, revoked


def verify_governed_export(export: Any, *, tenant_id: str, source_revision: str) -> dict[str, str]:
    """Return {export_sha256, key_id} for a live, custodian-signed export bound to this asset."""
    key, key_id, revoked = _trust_anchor()
    _require(isinstance(export, dict), "GOVERNED_EXPORT_REQUIRED")
    _require(set(export) == EXPORT_FIELDS, "MALFORMED_EXPORT")
    _require(export["schema"] == EXPORT_SCHEMA, "EXPORT_SCHEMA_MISMATCH")
    _require(key_id not in revoked, "GOVERNED_EXPORT_KEY_REVOKED")
    _require(export["authorization_key_id"] == key_id, "KEY_ID_MISMATCH")

    envelope = export["export_signature"]
    _require(isinstance(envelope, dict) and set(envelope) == {"payloadType", "payload", "signatures"},
             "MALFORMED_EXPORT_SIGNATURE")
    _require(envelope["payloadType"] == EXPORT_TYPE, "PAYLOAD_TYPE_MISMATCH")
    sigs = envelope["signatures"]
    _require(isinstance(sigs, list) and len(sigs) == 1 and isinstance(sigs[0], dict)
             and set(sigs[0]) == {"keyid", "sig"}, "ONE_SIGNATURE_REQUIRED")
    _require(sigs[0]["keyid"] == key_id, "KEY_ID_MISMATCH")
    body = _b64(envelope["payload"], 1 << 20)
    signature = _b64(sigs[0]["sig"], 128)
    kind = EXPORT_TYPE.encode()
    pae = b"DSSEv1 " + str(len(kind)).encode() + b" " + kind + b" " + str(len(body)).encode() + b" " + body
    from cryptography.exceptions import InvalidSignature
    from cryptography.hazmat.primitives import hashes
    from cryptography.hazmat.primitives.asymmetric import ec

    try:
        key.verify(signature, pae, ec.ECDSA(hashes.SHA256()))
    except (InvalidSignature, ValueError):
        raise ProofRejected("EXPORT_SIGNATURE_INVALID") from None
    try:
        signed = json.loads(body)
    except ValueError:
        raise ProofRejected("MALFORMED_EXPORT_SIGNATURE") from None
    _require(signed == {name: export[name] for name in EXPORT_SIGNED_FIELDS}, "EXPORT_SIGNATURE_MISMATCH")

    _require(export["export_sha256"] == export_digest(export), "EXPORT_DIGEST_MISMATCH")
    request = export["request"]
    _require(isinstance(request, dict), "MALFORMED_EXPORT")
    _require(export["request_sha256"] == request_digest(request), "REQUEST_DIGEST_MISMATCH")
    observation = export["observation_export"]
    _require(isinstance(observation, dict), "MALFORMED_EXPORT")
    _require(export["storage_sha256"] == _sha(_canonical(observation)), "STORAGE_DRIFT")

    _require(export["tenant_id"] == tenant_id and request.get("tenant_id") == tenant_id, "TENANT_MISMATCH")
    _require(request.get("source_revision") == source_revision, "SOURCE_REVISION_MISMATCH")
    record = export["execution"]
    _require(isinstance(record, dict) and record.get("status") == "COMPLETED", "EXECUTION_NOT_COMPLETED")

    # Synthetic lifecycle exports are never live execution evidence.
    _require(export["provenance"] == LIVE and export["live_execution"] is True, "SYNTHETIC_EXPORT_NOT_LIVE")
    _require(record.get("provenance") == LIVE and record.get("live_execution") is True,
             "SYNTHETIC_EXPORT_NOT_LIVE")
    return {"export_sha256": export["export_sha256"], "key_id": key_id}
