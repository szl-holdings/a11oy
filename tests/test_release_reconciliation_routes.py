""" Lightweight in-process route contracts; no network or production writes. """

from __future__ import annotations

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

import szl_release_reconciliation as srr
from routers import build_receipt
from tests.test_release_reconciliation import make_envelope, make_record


def _client():
    app = FastAPI()
    build_receipt.register(app)
    return TestClient(app)


def _verified_registry(records):
    return {
        "status": "VERIFIED",
        "reason_code": "VERIFIED",
        "registry_id": "synthetic-test-registry",
        "snapshot_sha256": "0" * 64,
        "records": records,
    }


def test_registry_envelope_matches_existing_public_payload_digest_verifier():
    from szl_public_verify import _check_payload_digest

    outer = make_envelope([make_record()])
    result = _check_payload_digest(outer["envelope"])
    assert result["status"] == "VERIFIED"


def test_reconciliation_route_is_paginated_read_only_and_no_store(monkeypatch):
    records = [make_record("service-a"), make_record("service-b")]
    monkeypatch.setattr(srr, "load_verified_release_registry", lambda: _verified_registry(records))
    client = _client()
    response = client.get("/api/a11oy/v1/release/reconciliation?limit=1&offset=1")
    assert response.status_code == 200
    assert response.headers["cache-control"] == "no-store"
    payload = response.json()
    assert payload["pagination"]["total"] == 2
    assert payload["pagination"]["count"] == 1
    assert payload["items"][0]["service"] == "service-b"
    assert payload["graph"]["verified_only"] is True
    assert client.post("/api/a11oy/v1/release/reconciliation", json={}).status_code == 405


def test_reconciliation_route_aliases_and_invalid_pagination(monkeypatch):
    monkeypatch.setattr(srr, "load_verified_release_registry", lambda: _verified_registry([]))
    client = _client()
    alias = client.get("/api/build/reconciliation?limit=1&offset=0")
    assert alias.status_code == 200
    assert alias.json()["state"] == "UNKNOWN"
    invalid = client.get("/api/a11oy/v1/release/reconciliation?limit=0")
    assert invalid.status_code == 400
    assert invalid.json()["reason_code"] == "INVALID_PAGINATION"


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
