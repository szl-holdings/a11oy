""" Lightweight in-process route contracts; no network or production writes. """

from __future__ import annotations

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

import szl_release_reconciliation as srr
from routers import build_receipt
from tests.test_release_reconciliation import NOW, _digest, make_envelope, make_record


def _client():
    app = FastAPI()
    build_receipt.register(app)
    return TestClient(app)


def _verified_registry(records):
    return {
        "status": "VERIFIED",
        "reason_code": "VERIFIED",
        "registry_id": "synthetic-test-registry",
        "snapshot_sha256": _digest(records),
        "records": records,
        "verification": {"verdict": {"checks": [
            {"check": "signature", "status": "VERIFIED"},
            {"check": "payload_digest", "status": "VERIFIED"},
            {"check": "hash_chain", "status": "UNAVAILABLE"},
        ]}},
    }


def test_registry_envelope_matches_existing_public_payload_digest_verifier():
    from szl_public_verify import _check_payload_digest

    outer = make_envelope([make_record()])
    result = _check_payload_digest(outer["envelope"])
    assert result["status"] == "VERIFIED"


def test_reconciliation_route_is_paginated_read_only_and_no_store(monkeypatch):
    records = [make_record("service-a"), make_record("service-b")]
    monkeypatch.setattr(srr, "load_verified_release_registry", lambda **kwargs: _verified_registry(records))
    client = _client()
    response = client.get("/api/a11oy/v1/release/reconciliation?limit=1&offset=1")
    assert response.status_code == 200
    assert response.headers["cache-control"] == "no-store"
    payload = response.json()
    assert payload["pagination"]["total"] == 2
    assert payload["pagination"]["count"] == 1
    assert payload["items"][0]["service"] == "service-b"
    assert payload["items"][0]["accessibility"]["state"] == "PASS"
    assert payload["items"][0]["provenance"]["state"] == "PASS"
    assert payload["items"][0]["provenance"]["attestation"]["kind"] == "SLSA"
    assert payload["graph"]["verified_only"] is True
    assert client.post("/api/a11oy/v1/release/reconciliation", json={}).status_code == 405


def test_reconciliation_route_aliases_and_invalid_pagination(monkeypatch):
    monkeypatch.setattr(srr, "load_verified_release_registry", lambda **kwargs: _verified_registry([]))
    client = _client()
    alias = client.get("/api/build/reconciliation?limit=1&offset=0")
    assert alias.status_code == 200
    assert alias.json()["state"] == "UNKNOWN"
    invalid = client.get("/api/a11oy/v1/release/reconciliation?limit=0")
    assert invalid.status_code == 400
    assert invalid.json()["reason_code"] == "INVALID_PAGINATION"


def test_noninteger_pagination_is_rejected_by_fastapi(monkeypatch):
    monkeypatch.setattr(srr, "load_verified_release_registry", lambda **kwargs: _verified_registry([]))
    client = _client()
    for query in ("limit=not-a-number", "offset=not-a-number"):
        response = client.get("/api/a11oy/v1/release/reconciliation?" + query)
        assert response.status_code == 422


def test_route_forwards_runtime_verifier_callback(monkeypatch):
    captured = {}

    def loader(**kwargs):
        captured.update(kwargs)
        return _verified_registry([])

    monkeypatch.setattr(srr, "load_verified_release_registry", loader)
    app = FastAPI()
    callback = lambda envelope: {"checks": []}
    app.state.szl_verify_receipt = callback
    build_receipt.register(app)
    response = TestClient(app).get("/api/a11oy/v1/release/reconciliation")
    assert response.status_code == 200
    assert captured["runtime_verify_fn"] is callback


def test_reconciliation_route_missing_registry_is_honest_unknown(monkeypatch, tmp_path):
    monkeypatch.setenv(srr.REGISTRY_ENV, str(tmp_path / "not-configured.json"))
    client = _client()
    response = client.get("/api/a11oy/v1/release/reconciliation")
    assert response.status_code == 200
    payload = response.json()
    assert payload["state"] == "UNKNOWN"
    assert payload["reason_code"] == "REGISTRY_UNAVAILABLE"
    assert payload["items"] == []
    assert payload["graph"]["nodes"] == []
    assert payload["honesty"]["placeholder_data"] is False


def _signed_registry_envelope(records, monkeypatch):
    """Create a real ephemeral ECDSA DSSE envelope for verification tests."""
    import base64
    import json

    import szl_dsse
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec

    monkeypatch.setattr(szl_dsse, "_RUNTIME_PUBLIC_KEYS", dict(szl_dsse._RUNTIME_PUBLIC_KEYS))
    monkeypatch.setattr(
        szl_dsse,
        "_ACTIVE_RUNTIME_KEYID",
        getattr(szl_dsse, "_ACTIVE_RUNTIME_KEYID", None),
    )
    private_key = ec.generate_private_key(ec.SECP256R1())
    public_pem = private_key.public_key().public_bytes(
        serialization.Encoding.PEM,
        serialization.PublicFormat.SubjectPublicKeyInfo,
    ).decode("ascii")
    body = {
        "schema": srr.REGISTRY_SCHEMA,
        "registry_id": "synthetic-test-registry",
        "records_sha256": _digest(records),
        "records": records,
    }
    payload = {
        "schema": srr.REGISTRY_PAYLOAD_SCHEMA,
        "body": body,
        "payload_digest": _digest(body),
    }
    raw = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    payload_type = "application/json"
    signature = private_key.sign(
        szl_dsse.pae(payload_type, raw),
        ec.ECDSA(hashes.SHA256()),
    )
    keyid = szl_dsse.keyid_for_public_pem(public_pem)
    szl_dsse.configure_runtime_public_key(public_pem)
    return {
        "schema": srr.REGISTRY_ENVELOPE_SCHEMA,
        "envelope": {
            "payloadType": payload_type,
            "payload": base64.b64encode(raw).decode("ascii"),
            "signatures": [{
                "sig": base64.b64encode(signature).decode("ascii"),
                "keyid": keyid,
            }],
        },
    }


def test_real_dsse_signature_verifies_registry(monkeypatch, tmp_path):
    import json

    outer = _signed_registry_envelope([make_record()], monkeypatch)
    path = tmp_path / "signed-registry.json"
    path.write_text(json.dumps(outer), encoding="utf-8")
    registry = srr.load_verified_release_registry(path)
    assert registry["status"] == "VERIFIED"
    assert registry["records"][0]["service"] == "a11oy"


def test_real_dsse_payload_route_emits_verified_ready_graph(monkeypatch, tmp_path):
    import json

    outer = _signed_registry_envelope([make_record()], monkeypatch)
    path = tmp_path / "signed-registry.json"
    path.write_text(json.dumps(outer), encoding="utf-8")
    monkeypatch.setenv(srr.REGISTRY_ENV, str(path))
    # Fixed clock is test-only; the production route exposes no clock input.
    monkeypatch.setattr(srr, "_coerce_now", lambda _value=None: NOW)
    response = _client().get("/api/a11oy/v1/release/reconciliation?limit=50&offset=0")
    assert response.status_code == 200
    payload = response.json()
    assert payload["state"] == "PRODUCTION_READY"
    assert payload["items"][0]["state"] == "PRODUCTION_READY"
    assert [node["id"] for node in payload["graph"]["nodes"]] == ["a11oy"]
    assert payload["graph"]["verified_only"] is True
