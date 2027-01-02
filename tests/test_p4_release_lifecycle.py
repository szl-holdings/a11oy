"""E2E tests for the P4 typed release lifecycle API and distinct UI states."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

DSN = os.environ.get(
    "A11OY_P4_TEST_DATABASE_URL",
    "postgresql://p4@/postgres?host=/tmp/p4-pg&port=55471",
)

SHA_A = "a" * 64
SHA_B = "b" * 64
SHA_P = "c" * 64


@pytest.fixture(scope="session")
def db(pytestconfig):
    import psycopg

    if DSN == os.environ.get("A11OY_P4_DATABASE_URL"):
        pytest.fail("Use a disposable test database separate from the runtime")
    params = psycopg.conninfo.conninfo_to_dict(DSN)
    host = params.get("host", "")
    if (not (host == "127.0.0.1" or (host.startswith("/") and "," not in host))
            or "hostaddr" in params or "service" in params
            or os.environ.get("PGHOSTADDR") or os.environ.get("PGSERVICE")):
        pytest.fail("The P4 test database must use a local socket or IPv4 loopback")
    # pytest can register this imported session fixture in both P4 modules.
    # Check the empty-database precondition exactly once per test session.
    if getattr(pytestconfig, "_p4_fixture_dsn", None) == DSN:
        yield DSN
        return
    with psycopg.connect(DSN, autocommit=True) as conn:
        if conn.execute("SELECT to_regnamespace('p4_release')").fetchone()[0] is not None:
            pytest.fail("P4 tests require an empty disposable database")
    from routers.release_lifecycle import apply_and_verify

    assert apply_and_verify(DSN).ok
    pytestconfig._p4_fixture_dsn = DSN
    yield DSN


@pytest.fixture()
def client(db, monkeypatch):
    monkeypatch.setenv("A11OY_P4_DATABASE_URL", db)
    monkeypatch.setenv(
        "A11OY_P4_TENANT_TOKENS",
        json.dumps({"token-a": "tenant-a", "token-b": "tenant-b"}),
    )
    monkeypatch.setenv("A11OY_P4_TEST_MODE", "1")
    monkeypatch.delenv("A11OY_P4_PRODUCTION", raising=False)
    monkeypatch.setenv("A11OY_P4_GPU_AVAILABLE", "1")
    pem, key_id = test_key_material()
    runtime_pem, runtime_key_id = runtime_key_material()
    monkeypatch.setenv("A11OY_P4_GOVERNED_EXPORT_PUBKEY_PEM", pem)
    monkeypatch.setenv("A11OY_P4_GOVERNED_EXPORT_KEY_ID", key_id)
    monkeypatch.setenv("A11OY_P4_RUNTIME_PUBKEY_PEM", runtime_pem)
    monkeypatch.setenv("A11OY_P4_RUNTIME_KEY_ID", runtime_key_id)
    monkeypatch.setenv("A11OY_P4_RUNTIME_BOOT_ID", TEST_BOOT_ID)
    monkeypatch.delenv("A11OY_P4_GOVERNED_REVOKED_KEY_IDS", raising=False)
    monkeypatch.delenv("A11OY_P4_GPU_PROBE_URL", raising=False)
    # Both modules now share the same database. The quota test sets its own limit.
    monkeypatch.setenv("A11OY_P4_MAX_ASSETS", "100")
    monkeypatch.setenv("A11OY_P4_MAX_OPEN_JOBS", "10")
    monkeypatch.setenv("A11OY_P4_MAX_GPU_UNITS", "4")
    from fastapi.testclient import TestClient
    from routers.release_lifecycle import create_app

    with TestClient(create_app()) as c:
        yield c



# Readiness must describe both an available schema and usable authentication.
@pytest.mark.parametrize("raw", [
    None, "", "{not-json", "null", "[]", "{}", '"not-a-map"', "42",
    json.dumps({"": "tenant-a"}),
    json.dumps({"token-a": ""}),
    json.dumps({"token-a": 17}),
    json.dumps({"   ": "tenant-a"}),
    json.dumps({" token-a": "tenant-a"}),
    json.dumps({"token-a ": "tenant-a"}),
    json.dumps({"tökén": "tenant-a"}),
    json.dumps({"bad\u0000key": "tenant-a"}),
    json.dumps({"bad\tkey": "tenant-a"}),
    json.dumps({"token-a": "tenant\x00bad"}),
    json.dumps({"token-a": "tenant\ud800"}),
    json.dumps({"token-a": "tenant\udfff"}),
    "[" * 1500 + "]" * 1500,
])
def test_ready_refuses_unusable_tenant_auth(client, monkeypatch, raw):
    if raw is None:
        monkeypatch.delenv("A11OY_P4_TENANT_TOKENS", raising=False)
    else:
        monkeypatch.setenv("A11OY_P4_TENANT_TOKENS", raw)
    response = client.get("/api/a11oy/v1/release-lifecycle/ready")
    assert response.status_code == 503
    assert response.json()["ok"] is False
    assert response.json()["schema"]["ok"] is True
    assert response.json()["auth"] == {"state": "TENANT_AUTH_UNCONFIGURED"}
    assert response.headers["cache-control"] == "no-store, private"
    # Schema observability and unauthenticated service availability stay distinct.
    assert client.get("/api/a11oy/v1/release-lifecycle/schema").status_code == 200
    assets = client.get("/api/a11oy/v1/release-lifecycle/assets",
                        headers={"Authorization": "Bearer token-a"})
    assert assets.status_code == 503
    assert assets.json()["error"] == "TENANT_AUTH_UNCONFIGURED"


def test_ready_preserves_valid_bearer_and_unicode_tenant(client, monkeypatch):
    token, tenant = "valid-token", "org-ñ"
    monkeypatch.setenv("A11OY_P4_TENANT_TOKENS", json.dumps({
        "tökén": "unusable-unicode-key",
        " bad": "unusable-whitespace-key",
        "bad\u0000key": "unusable-control-key",
        "nul-tenant": "bad\x00tenant",
        "surrogate-tenant": "bad\ud800tenant",
        token: tenant,
    }))
    from routers.release_lifecycle import tenant_tokens
    assert tenant_tokens() == {token: tenant}
    response = client.get("/api/a11oy/v1/release-lifecycle/ready")
    assert response.status_code == 200
    assert response.json()["ok"] is True
    assert response.json()["auth"] == {"state": "TENANT_AUTH_CONFIGURED"}
    assert response.headers["cache-control"] == "no-store, private"
    # The public readiness projection contains no identifiers, values or counts.
    for value in (token, tenant, "tökén", "unusable-unicode-key",
                  "unusable-whitespace-key", "unusable-control-key"):
        assert value not in response.text
    assets = client.get("/api/a11oy/v1/release-lifecycle/assets",
                        headers={"Authorization": "Bearer " + token})
    assert assets.status_code == 200
    assert assets.json()["tenant_id"] == tenant
    assert client.get("/api/a11oy/v1/release-lifecycle/assets",
                      headers={"Authorization": "Bearer rejected"}).status_code == 401


def test_ready_rechecks_removed_configuration(client, monkeypatch):
    assert client.get("/api/a11oy/v1/release-lifecycle/ready").status_code == 200
    monkeypatch.setenv("A11OY_P4_TENANT_TOKENS", "{not valid json")
    response = client.get("/api/a11oy/v1/release-lifecycle/ready")
    assert response.status_code == 503
    assert response.json()["ok"] is False
    assert response.json()["schema"]["ok"] is True
    assert response.json()["auth"] == {"state": "TENANT_AUTH_UNCONFIGURED"}
    assert response.headers["cache-control"] == "no-store, private"


def test_ready_requires_schema_even_with_configured_auth(client, monkeypatch):
    import routers.release_lifecycle as lifecycle
    monkeypatch.setattr(lifecycle, "verify_schema", lambda _dsn: lifecycle.SchemaStatus(
        ok=False, state="DB_UNAVAILABLE", expected_versions=list(lifecycle.EXPECTED_VERSIONS),
        applied_versions=[], detail="test database unavailable",
    ))
    response = client.get("/api/a11oy/v1/release-lifecycle/ready")
    assert response.status_code == 503
    assert response.json()["ok"] is False
    assert response.json()["schema"]["ok"] is False
    assert response.json()["auth"] == {"state": "TENANT_AUTH_CONFIGURED"}
    assert response.headers["cache-control"] == "no-store, private"



@pytest.mark.parametrize("value", [
    b"Bearer token-\xff", b"Bearer bad\x00key", b"Bearer ",
    b"Bearer token-a\t", b"Bearer \ttoken-a",
    b"Bearer token-a\xa0", b"Bearer \xa0token-a",
    b"Bearer token-a\x00", b"Bearer \x00token-a",
])
def test_unusable_request_bearer_is_rejected(client, value):
    response = client.get("/api/a11oy/v1/release-lifecycle/assets",
                          headers=[(b"authorization", value)])
    assert response.status_code == 401
    assert response.json()["error"] == "TENANT_AUTH_INVALID"



def test_ascii_space_bearer_normalization_remains_supported(client):
    response = client.get("/api/a11oy/v1/release-lifecycle/assets",
                          headers={"Authorization": "Bearer  token-a  "})
    assert response.status_code == 200
    assert response.json()["tenant_id"] == "tenant-a"


@pytest.mark.parametrize("decoder_error", [ValueError, RecursionError])
def test_ready_refuses_decoder_failures(client, monkeypatch, decoder_error):
    from types import SimpleNamespace
    import routers.release_lifecycle as lifecycle
    def unusable_decoder(_raw):
        raise decoder_error("invalid configured JSON")
    monkeypatch.setattr(lifecycle, "json", SimpleNamespace(
        loads=unusable_decoder, dumps=json.dumps,
    ))
    response = client.get("/api/a11oy/v1/release-lifecycle/ready")
    assert response.status_code == 503
    assert response.json()["ok"] is False
    assert response.json()["schema"]["ok"] is True
    assert response.json()["auth"] == {"state": "TENANT_AUTH_UNCONFIGURED"}


def auth(token="token-a", key=None):
    headers = {"Authorization": f"Bearer {token}"}
    if key:
        headers["Idempotency-Key"] = key
    return headers


def new_key():
    return "k-" + uuid.uuid4().hex


def create(client, asset_id, token="token-a", rev="rev-1", sha=SHA_A, key=None):
    return client.post(
        "/api/a11oy/v1/release-lifecycle/assets",
        headers=auth(token, key or new_key()),
        json={
            "asset_id": asset_id,
            "kind": "model",
            "source_revision": rev,
            "artifact_sha256": sha,
        },
    )


def states(payload):
    asset = payload["asset"] if "asset" in payload else payload
    return {s["name"]: s["value"] for s in asset["states"]}


def post(client, asset_id, action, body, token="token-a", key=None):
    return client.post(
        f"/api/a11oy/v1/release-lifecycle/assets/{asset_id}/{action}",
        headers=auth(token, key or new_key()),
        json=body,
    )

def finish_run(client, run_response, worker="worker-finish"):
    """Claim and complete a queued run with the current fence."""
    assert run_response.status_code == 202, run_response.text
    job = run_response.json()["job_id"]
    claimed = client.post(
        f"/api/a11oy/v1/release-lifecycle/jobs/{job}/claim",
        headers=auth(key=new_key()),
        json={"worker_id": worker},
    )
    assert claimed.status_code == 200, claimed.text
    done = client.post(
        f"/api/a11oy/v1/release-lifecycle/jobs/{job}/complete",
        headers=auth(key=new_key()),
        json={"worker_id": worker, "fence": claimed.json()["fence"], "outcome": "COMPLETED"},
    )
    assert done.status_code == 200, done.text
    return done

# --- governed export fixture (TEST ONLY; signed by ephemeral test keys) ---
_TEST_KEY = None
_TEST_RUNTIME_KEY = None
TEST_BOOT_ID = "p4-test-boot"
TEST_SOURCE_REVISION = "12" * 20
TEST_RUNTIME_REVISION = "34" * 20
TEST_NONCE = "11" * 32


def _test_key():
    global _TEST_KEY
    if _TEST_KEY is None:
        from cryptography.hazmat.primitives.asymmetric import ec

        _TEST_KEY = ec.generate_private_key(ec.SECP256R1())
    return _TEST_KEY


def _runtime_key():
    global _TEST_RUNTIME_KEY
    if _TEST_RUNTIME_KEY is None:
        from cryptography.hazmat.primitives.asymmetric import ec

        _TEST_RUNTIME_KEY = ec.generate_private_key(ec.SECP256R1())
    return _TEST_RUNTIME_KEY


def _pem_and_id(private_key):
    from cryptography.hazmat.primitives import serialization
    import hashlib

    pem = private_key.public_key().public_bytes(
        serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo
    )
    return pem.decode(), hashlib.sha256(pem.strip()).hexdigest()


def test_key_material():
    return _pem_and_id(_test_key())


def runtime_key_material():
    return _pem_and_id(_runtime_key())


def _dsse(payload, payload_type, key, key_id):
    from cryptography.hazmat.primitives import hashes
    from cryptography.hazmat.primitives.asymmetric import ec
    import base64
    from routers import p4_governed_proof as gp

    raw = gp._canonical(payload)
    kind = payload_type.encode()
    pae = b"DSSEv1 " + str(len(kind)).encode() + b" " + kind + b" " + str(len(raw)).encode() + b" " + raw
    sig = key.sign(pae, ec.ECDSA(hashes.SHA256()))
    return {
        "payloadType": payload_type,
        "payload": base64.b64encode(raw).decode(),
        "signatures": [{"keyid": key_id, "sig": base64.b64encode(sig).decode()}],
    }


def signed_live_export(
    *,
    tenant,
    source_revision=TEST_SOURCE_REVISION,
    provenance="LIVE",
    live=True,
    key=None,
    tamper=None,
    runtime_key=None,
    same_key_ids=False,
    boot_id=TEST_BOOT_ID,
    nonce=None,
    infrastructure_target=None,
    qualified_at=None,
    wrap=True,
):
    """Build a #4825 runtime-signed outer envelope around a governed export.

    LIVE/PRODUCTION here is a signed TEST fixture, not evidence of real execution.
    """
    from datetime import datetime, timedelta, timezone
    from tools import execution_acceptance as acceptance
    from routers import p4_governed_proof as gp

    nonce = nonce or __import__("secrets").token_hex(32)
    now = datetime.now(timezone.utc)
    issued = (now - timedelta(minutes=2)).isoformat().replace("+00:00", "Z")
    expires = (now + timedelta(minutes=10)).isoformat().replace("+00:00", "Z")
    completed = (now - timedelta(seconds=5)).isoformat().replace("+00:00", "Z")
    approval_signer = key or _test_key()
    _, approval_key_id = _pem_and_id(approval_signer)
    runtime_signer = approval_signer if same_key_ids else (runtime_key or _runtime_key())
    _, runtime_key_id = _pem_and_id(runtime_signer)
    synthetic = (not live) or provenance == "SYNTHETIC_FIXTURE"
    mode = "SYNTHETIC_FIXTURE" if synthetic else "PRODUCTION"
    target = infrastructure_target or (
        "synthetic-fixture:local" if synthetic else "hf-space:SZLHOLDINGS/a11oy"
    )
    qualified_stamp = qualified_at or issued
    request = {
        "schema": gp.REQUEST_SCHEMA,
        "candidate_sha": source_revision,
        "runtime_revision": TEST_RUNTIME_REVISION,
        "runtime_boot_id": boot_id,
        "tenant_id": tenant,
        "infrastructure_target": target,
        "run_nonce": nonce,
        "issued_at": issued,
        "expires_at": expires,
        "execution_mode": mode,
    }
    request["request_id"] = "gol-" + gp._sha(gp._canonical(request))[:32]
    qualification = None
    qualification_sha = None
    if not synthetic:
        qualification_payload = {
            "schema": gp.QUALIFICATION_SCHEMA,
            "infrastructure_target": target,
            "source_revision": source_revision,
            "runtime_revision": TEST_RUNTIME_REVISION,
            "qualified": True,
            "qualified_at": qualified_stamp,
            "approval_key_id": approval_key_id,
        }
        qualification = _dsse(qualification_payload, gp.QUALIFICATION_TYPE, approval_signer, approval_key_id)
        qualification_sha = gp._sha(gp._canonical(qualification))
    authorization = {
        "schema": gp.AUTHORIZATION_SCHEMA,
        "request_id": request["request_id"],
        "request_sha256": gp.request_digest(request),
        "candidate_sha": source_revision,
        "runtime_revision": TEST_RUNTIME_REVISION,
        "runtime_boot_id": boot_id,
        "tenant_id": tenant,
        "infrastructure_target": target,
        "run_nonce": nonce,
        "approval_key_id": approval_key_id,
        "issued_at": issued,
        "expires_at": expires,
        "decision": "AUTHORIZE",
        "max_requests": 5,
        "retries": 0,
        "execution_mode": mode,
    }
    contract = {
        "schema": gp.CONTRACT_SCHEMA,
        "run_nonce": nonce,
        "candidate_sha": source_revision,
        "runtime_revision": TEST_RUNTIME_REVISION,
        "runtime_boot_id": boot_id,
        "tenant_id": tenant,
        "infrastructure_target": target,
        "max_requests": 5,
        "retries": 0,
        "expires_at": expires,
        "execution_mode": mode,
        "infrastructure_qualified": not synthetic,
        "qualification_sha256": qualification_sha,
        "qualification": qualification,
        "dispatched_by_this_module": False,
    }
    authorization["execution_contract_binding_sha256"] = gp._sha(
        gp._canonical({name: contract[name] for name in gp.CONTRACT_BINDING_FIELDS.split()})
    )
    authorization["authorization_id"] = "goa-" + gp._sha(gp._canonical(authorization))[:32]
    contract["authorization_id"] = authorization["authorization_id"]
    envelope = _dsse(authorization, gp.AUTHORIZATION_TYPE, approval_signer, approval_key_id)
    binding = {
        "origin": acceptance.ORIGIN,
        "source_revision": source_revision,
        "runtime_revision": TEST_RUNTIME_REVISION,
        "runtime_boot_id": boot_id,
        "run_nonce": nonce,
    }
    limits = {"max_model_requests": 1, "max_output_tokens": 64, "max_elapsed_seconds": 30}
    bodies = {
        "policy-decide": {"action": "fixture"},
        "policy-compliance": {"policy": "fixture"},
        "operator-ask": {"question": "Synthetic test only"},
        "eval-run": {
            "model_id": "synthetic-model", "suite": "synthetic-suite",
            "execution_mode": "live", "execution_limits": limits,
        },
        "agentloop-run": {
            "model_id": "synthetic-model", "eval_suite": "synthetic-suite",
            "task": "Synthetic test only", "mode": "chat", "sandbox": False,
            "max_retries": 0, "consult_brain": False, "allocate_energy": False,
            "execution_limits": limits,
        },
    }
    cases = []
    observations = []
    for case_id, path in acceptance.CONTRACTS.items():
        case = {
            "id": case_id,
            "method": "POST",
            "path": path,
            "body": bodies[case_id],
            "expected_status": 200,
            "response_assertions": {"/ok": True},
            "readback_assertions": {"/saved": True},
        }
        cases.append(case)
    plan = {
        "schema": gp.PLAN_SCHEMA,
        **binding,
        "issued_at": issued,
        "expires_at": expires,
        "operator_reference": "p4-test-operator",
        "max_requests": 5,
        "retries": 0,
        "cases": cases,
    }
    plan_env = _dsse(plan, acceptance.PLAN_TYPE, approval_signer, approval_key_id)
    plan_hash = gp._sha(gp._canonical(plan))
    response = b'{"ok":true}'
    readback = b'{"saved":true}'
    for case in cases:
        receipt = {
            "schema": gp.RECEIPT_SCHEMA,
            **binding,
            "receipt_id": "p4-fixture:" + case["id"],
            "case_id": case["id"],
            "plan_sha256": plan_hash,
            "operator_reference": plan["operator_reference"],
            "request_sha256": gp._sha(gp._canonical({k: case[k] for k in ("method", "path", "body")})),
            "response_sha256": gp._sha(response),
            "readback_sha256": gp._sha(readback),
            "response_status": 200,
            "started_at": issued,
            "completed_at": completed,
        }
        observations.append(
            {
                "receipt": _dsse(receipt, acceptance.RECEIPT_TYPE, runtime_signer, runtime_key_id),
                "response_b64": __import__("base64").b64encode(response).decode(),
                "readback_b64": __import__("base64").b64encode(readback).decode(),
            }
        )
    native = {
        "schema": gp.NATIVE_EXPORT_SCHEMA,
        "bundle": {"schema": gp.BUNDLE_SCHEMA, "plan": plan_env, "observations": observations},
        "storage_acknowledgment": {"snapshot_confirmed": True},
        "archive_only": False,
        "publication_eligible": False,
        "execution_authorized": False,
        "passive_probe_modified": False,
    }
    bracket = {
        "source_revision": source_revision,
        "runtime_revision": TEST_RUNTIME_REVISION,
        "runtime_boot_id": boot_id,
        "storage_epoch": 1,
        "storage_sequence": 1,
        "store_snapshots": {},
        "series_store_id": "store_" + "1" * 32,
        "series_chain_head": "2" * 64,
        "series_receipt_count": 1,
        "series_last_sequence": 1,
    }
    export = {
        "schema": gp.EXPORT_SCHEMA,
        "request": request,
        "request_sha256": gp.request_digest(request),
        "authorization": envelope,
        "authorization_sha256": gp._sha(gp._canonical(envelope)),
        "execution_contract": contract,
        "execution_contract_sha256": gp._sha(gp._canonical(contract)),
        "native_export": native,
        "native_export_sha256": gp._sha(gp._canonical(native)),
        "storage_bracket": bracket,
        "storage_bracket_sha256": gp._sha(gp._canonical(bracket)),
        "completed_at": completed,
        "execution_mode": mode,
        "synthetic": synthetic,
        "production_execution": False,
        "publication_eligible": False,
        "execution_authorized": False,
    }
    if tamper:
        export.update(tamper)
    if not wrap:
        return export
    return wrap_runtime_export(export, runtime_signer=runtime_signer, runtime_key_id=runtime_key_id)


def wrap_runtime_export(payload, *, runtime_signer=None, runtime_key_id=None):
    from routers import p4_governed_proof as gp

    signer = runtime_signer or _runtime_key()
    key_id = runtime_key_id or runtime_key_material()[1]
    return _dsse(payload, gp.EXPORT_TYPE, signer, key_id)


def unwrap_governed_export(export):
    import base64
    import json

    if isinstance(export, dict) and set(export) == {"payloadType", "payload", "signatures"}:
        return json.loads(base64.b64decode(export["payload"]))
    return export


def rewrap_governed_export(payload):
    return wrap_runtime_export(payload)


def test_schema_verified_on_boot(client):
    r = client.get("/api/a11oy/v1/release-lifecycle/schema")
    assert r.status_code == 200
    body = r.json()
    assert body["ok"] is True
    assert body["state"] == "SCHEMA_CURRENT"
    assert body["applied_versions"] == [
        "0001_release_lifecycle",
        "0002_queued_run_state",
        "0003_outbox_dispatch_and_governed_proof",
        "0004_governed_run_nonce_ledger",
    ]


def test_happy_path_real_api_keeps_states_distinct(client):
    asset = "happy-" + uuid.uuid4().hex[:8]
    created = create(client, asset, rev=TEST_SOURCE_REVISION)
    assert created.status_code == 201, created.text
    s = states(created.json())
    assert list(s) == [
        "PUBLISHED",
        "RUNNING",
        "EVALUATED",
        "EXECUTION_AUTHORIZED",
        "VERIFIED",
    ]
    assert created.json()["asset"]["collapsed_badge"] is None
    assert created.json()["asset"]["scientific_status"] == "UNKNOWN"
    assert created.json()["asset"]["revenue_status"] == "UNKNOWN"
    money = created.json()["asset"]["money"]
    assert money == {
        "price_quote": "UNKNOWN",
        "payment_request": "UNKNOWN",
        "delivery_receipt": "UNKNOWN",
        "settlement_record": "UNKNOWN",
        "settled_amount": None,
    }

    pub = post(client, asset, "publish", {"source_revision": TEST_SOURCE_REVISION, "artifact_sha256": SHA_A})
    assert pub.status_code == 200, pub.text
    assert states(pub.json())["PUBLISHED"] == "PUBLISHED"
    assert states(pub.json())["VERIFIED"] == "NOT_VERIFIED"

    run = post(client, asset, "runs", {"source_revision": TEST_SOURCE_REVISION, "gpu_required": True, "gpu_units": 1})
    assert run.status_code == 202, run.text
    # A queued run is not a running runtime.
    assert run.json()["job_state"] == "QUEUED"
    assert states(run.json())["RUNNING"] == "QUEUED"
    assert states(run.json())["VERIFIED"] == "NOT_VERIFIED"
    early = post(client, asset, "verify", {"source_revision": TEST_SOURCE_REVISION, "artifact_sha256": SHA_A})
    assert early.status_code == 409
    assert "NOT_RUNNING" in early.json()["reasons"]
    done = finish_run(client, run)
    assert states(done.json())["RUNNING"] == "RUNNING"
    assert states(done.json())["VERIFIED"] == "NOT_VERIFIED"

    ev = post(
        client,
        asset,
        "evaluate",
        {
            "source_revision": TEST_SOURCE_REVISION,
            "artifact_sha256": SHA_A,
            "outcome": "EVALUATED",
            "evidence_class": "REAL_EVALUATION",
        },
    )
    assert ev.status_code == 200, ev.text
    assert states(ev.json())["EVALUATED"] == "EVALUATED"

    exp = (datetime.now(timezone.utc) + timedelta(hours=1)).isoformat()
    au = post(
        client,
        asset,
        "authorize-execution",
        {"source_revision": TEST_SOURCE_REVISION, "key_id": "key-1", "expires_at": exp},
    )
    assert au.status_code == 200, au.text
    assert states(au.json())["EXECUTION_AUTHORIZED"] == "AUTHORIZED"
    assert states(au.json())["VERIFIED"] == "NOT_VERIFIED"

    self_asserted = post(
        client,
        asset,
        "execution-proof",
        {
            "source_revision": TEST_SOURCE_REVISION,
            "artifact_sha256": SHA_A,
            "evidence_class": "REAL_EXECUTION",
            "proof_sha256": SHA_P,
        },
    )
    assert self_asserted.status_code == 409, self_asserted.text
    assert self_asserted.json()["error"] == "GOVERNED_EXECUTION_PROOF_REQUIRED"
    proof = post(
        client,
        asset,
        "execution-proof",
        {
            "source_revision": TEST_SOURCE_REVISION,
            "artifact_sha256": SHA_A,
            "evidence_class": "REAL_EXECUTION",
            "proof_sha256": SHA_P,
            "governed_export": signed_live_export(tenant="tenant-a"),
        },
    )
    assert proof.status_code == 200, proof.text

    ver = post(client, asset, "verify", {"source_revision": TEST_SOURCE_REVISION, "artifact_sha256": SHA_A})
    assert ver.status_code == 200, ver.text
    final = states(ver.json())
    assert final == {
        "PUBLISHED": "PUBLISHED",
        "RUNNING": "RUNNING",
        "EVALUATED": "EVALUATED",
        "EXECUTION_AUTHORIZED": "AUTHORIZED",
        "VERIFIED": "VERIFIED",
    }
    assert len(ver.json()["asset"]["states"]) == 5

    got = client.get(
        f"/api/a11oy/v1/release-lifecycle/assets/{asset}",
        headers=auth(),
    )
    assert got.status_code == 200
    assert states(got.json())["VERIFIED"] == "VERIFIED"


def test_wrong_tenant_rejected(client):
    asset = "tenant-" + uuid.uuid4().hex[:8]
    assert create(client, asset, token="token-a").status_code == 201
    denied = client.get(
        f"/api/a11oy/v1/release-lifecycle/assets/{asset}",
        headers=auth("token-b"),
    )
    assert denied.status_code == 403
    assert denied.json()["error"] == "WRONG_TENANT"
    listed = client.get("/api/a11oy/v1/release-lifecycle/assets", headers=auth("token-b"))
    assert listed.status_code == 200
    assert all(a["asset_id"] != asset for a in listed.json()["assets"])
    mut = post(
        client,
        asset,
        "publish",
        {"source_revision": "rev-1", "artifact_sha256": SHA_A},
        token="token-b",
    )
    assert mut.status_code == 403
    assert mut.json()["error"] == "WRONG_TENANT"
    missing = client.get(
        "/api/a11oy/v1/release-lifecycle/assets",
        headers={"Authorization": "Bearer nope"},
    )
    assert missing.status_code == 401


def test_stale_asset_detected_not_verified(client):
    asset = "stale-" + uuid.uuid4().hex[:8]
    assert create(client, asset, rev=TEST_SOURCE_REVISION).status_code == 201
    assert post(client, asset, "publish", {"source_revision": TEST_SOURCE_REVISION, "artifact_sha256": SHA_A}).status_code == 200
    finish_run(client, post(client, asset, "runs", {"source_revision": TEST_SOURCE_REVISION}))
    assert post(
        client,
        asset,
        "evaluate",
        {
            "source_revision": TEST_SOURCE_REVISION,
            "artifact_sha256": SHA_A,
            "outcome": "EVALUATED",
            "evidence_class": "REAL_EVALUATION",
        },
    ).status_code == 200
    exp = (datetime.now(timezone.utc) + timedelta(hours=1)).isoformat()
    assert post(
        client,
        asset,
        "authorize-execution",
        {"source_revision": TEST_SOURCE_REVISION, "key_id": "key-1", "expires_at": exp},
    ).status_code == 200
    assert post(
        client,
        asset,
        "execution-proof",
        {
            "source_revision": TEST_SOURCE_REVISION,
            "artifact_sha256": SHA_A,
            "evidence_class": "REAL_EXECUTION",
            "proof_sha256": SHA_P,
            "governed_export": signed_live_export(tenant="tenant-a"),
        },
    ).status_code == 200
    assert post(client, asset, "verify", {"source_revision": TEST_SOURCE_REVISION, "artifact_sha256": SHA_A}).status_code == 200

    moved = post(client, asset, "source", {"source_revision": "rev-2", "artifact_sha256": SHA_B})
    assert moved.status_code == 200, moved.text
    s = states(moved.json())
    assert moved.json()["asset"]["stale"] is True
    assert s["EVALUATED"] == "STALE"
    assert s["VERIFIED"] != "VERIFIED"
    assert s["VERIFIED"] in {"STALE", "NOT_VERIFIED"}
    assert s["PUBLISHED"] == "STALE"

    again = post(client, asset, "verify", {"source_revision": "rev-2", "artifact_sha256": SHA_B})
    assert again.status_code == 409
    assert again.json()["error"] == "NOT_VERIFIED"
    assert states(again.json())["VERIFIED"] != "VERIFIED"


def test_unavailable_gpu_no_fake_success(client, monkeypatch):
    monkeypatch.setenv("A11OY_P4_GPU_AVAILABLE", "0")
    asset = "gpu-" + uuid.uuid4().hex[:8]
    assert create(client, asset).status_code == 201
    run = post(client, asset, "runs", {"source_revision": "rev-1", "gpu_required": True, "gpu_units": 1})
    assert run.status_code == 503, run.text
    assert run.json()["ok"] is False
    assert run.json()["error"] == "GPU_UNAVAILABLE"
    s = states(run.json())
    assert s["RUNNING"] == "GPU_UNAVAILABLE"
    assert s["VERIFIED"] != "VERIFIED"
    got = client.get(f"/api/a11oy/v1/release-lifecycle/assets/{asset}", headers=auth())
    assert states(got.json())["RUNNING"] == "GPU_UNAVAILABLE"


def test_retry_is_idempotent(client):
    asset = "retry-" + uuid.uuid4().hex[:8]
    key = new_key()
    first = create(client, asset, key=key)
    second = create(client, asset, key=key)
    assert first.status_code == 201
    assert second.status_code == 201
    assert first.json() == second.json()

    pub_key = new_key()
    body = {"source_revision": "rev-1", "artifact_sha256": SHA_A}
    p1 = post(client, asset, "publish", body, key=pub_key)
    p2 = post(client, asset, "publish", body, key=pub_key)
    assert p1.status_code == 200
    assert p2.status_code == 200
    assert p1.json() == p2.json()

    conflict = post(
        client,
        asset,
        "publish",
        {"source_revision": "rev-1", "artifact_sha256": SHA_B},
        key=pub_key,
    )
    assert conflict.status_code == 409
    assert conflict.json()["error"] == "IDEMPOTENCY_CONFLICT"

    import psycopg

    with psycopg.connect(DSN) as conn:
        n = conn.execute(
            "SELECT count(*) FROM p4_release.assets WHERE asset_id = %s", (asset,)
        ).fetchone()[0]
        events = conn.execute(
            """SELECT count(*) FROM p4_release.outbox
               WHERE asset_id = %s AND event_type = 'ASSET_CREATED'""",
            (asset,),
        ).fetchone()[0]
    assert n == 1
    assert events == 1


def test_rollback_state_reflects_rollback(client):
    asset = "rb-" + uuid.uuid4().hex[:8]
    assert create(client, asset, rev="rev-2", sha=SHA_B).status_code == 201
    assert post(client, asset, "publish", {"source_revision": "rev-2", "artifact_sha256": SHA_B}).status_code == 200
    assert post(client, asset, "runs", {"source_revision": "rev-2"}).status_code == 202
    rb = post(client, asset, "rollback", {"rollback_to_revision": "rev-1"})
    assert rb.status_code == 200, rb.text
    asset_view = rb.json()["asset"]
    s = states(rb.json())
    assert asset_view["rolled_back"] is True
    assert asset_view["rollback_to_revision"] == "rev-1"
    assert asset_view["source_revision"] == "rev-1"
    assert s["RUNNING"] == "ROLLED_BACK"
    assert s["VERIFIED"] == "ROLLED_BACK"
    assert s["VERIFIED"] != "VERIFIED"


def test_synthetic_proof_cannot_verify(client):
    asset = "syn-" + uuid.uuid4().hex[:8]
    assert create(client, asset).status_code == 201
    assert post(client, asset, "publish", {"source_revision": "rev-1", "artifact_sha256": SHA_A}).status_code == 200
    assert post(client, asset, "runs", {"source_revision": "rev-1"}).status_code == 202
    assert post(
        client,
        asset,
        "evaluate",
        {
            "source_revision": "rev-1",
            "artifact_sha256": SHA_A,
            "outcome": "EVALUATED",
            "evidence_class": "SYNTHETIC_FIXTURE",
        },
    ).status_code == 200
    exp = (datetime.now(timezone.utc) + timedelta(hours=1)).isoformat()
    assert post(
        client,
        asset,
        "authorize-execution",
        {"source_revision": "rev-1", "key_id": "key-1", "expires_at": exp},
    ).status_code == 200
    assert post(
        client,
        asset,
        "execution-proof",
        {
            "source_revision": "rev-1",
            "artifact_sha256": SHA_A,
            "evidence_class": "SYNTHETIC_FIXTURE",
            "proof_sha256": SHA_P,
        },
    ).status_code == 200
    ver = post(client, asset, "verify", {"source_revision": "rev-1", "artifact_sha256": SHA_A})
    assert ver.status_code == 409
    assert "REAL_EXECUTION_PROOF_REQUIRED" in ver.json()["reasons"]
    assert states(ver.json())["VERIFIED"] != "VERIFIED"


def test_fenced_job_rejects_stale_fence(client):
    asset = "fence-" + uuid.uuid4().hex[:8]
    assert create(client, asset).status_code == 201
    run = post(client, asset, "runs", {"source_revision": "rev-1"})
    assert run.status_code == 202, run.text
    job = run.json()["job_id"]
    c1 = client.post(
        f"/api/a11oy/v1/release-lifecycle/jobs/{job}/claim",
        headers=auth(key=new_key()),
        json={"worker_id": "worker-1"},
    )
    assert c1.status_code == 200, c1.text
    fence1 = c1.json()["fence"]
    c2 = client.post(
        f"/api/a11oy/v1/release-lifecycle/jobs/{job}/claim",
        headers=auth(key=new_key()),
        json={"worker_id": "worker-2"},
    )
    assert c2.status_code == 200, c2.text
    fence2 = c2.json()["fence"]
    assert fence2 > fence1
    stale = client.post(
        f"/api/a11oy/v1/release-lifecycle/jobs/{job}/complete",
        headers=auth(key=new_key()),
        json={"worker_id": "worker-1", "fence": fence1, "outcome": "COMPLETED"},
    )
    assert stale.status_code == 409
    assert stale.json()["error"] == "FENCE_REJECTED"
    ok = client.post(
        f"/api/a11oy/v1/release-lifecycle/jobs/{job}/complete",
        headers=auth(key=new_key()),
        json={"worker_id": "worker-2", "fence": fence2, "outcome": "COMPLETED"},
    )
    assert ok.status_code == 200, ok.text


def test_quota_enforced(client, monkeypatch):
    monkeypatch.setenv("A11OY_P4_MAX_ASSETS", "1")
    import psycopg

    tenant = "tenant-quota-" + uuid.uuid4().hex[:6]
    token = "token-quota"
    monkeypatch.setenv(
        "A11OY_P4_TENANT_TOKENS",
        json.dumps({"token-a": "tenant-a", "token-b": "tenant-b", token: tenant}),
    )
    with psycopg.connect(DSN) as conn:
        conn.execute(
            """INSERT INTO p4_release.tenant_quota (tenant_id, max_assets, max_open_jobs, max_gpu_units)
               VALUES (%s, 1, 10, 4)""",
            (tenant,),
        )
        conn.commit()
    a1 = create(client, "q1", token=token)
    a2 = create(client, "q2", token=token)
    assert a1.status_code == 201, a1.text
    assert a2.status_code == 429
    assert a2.json()["error"] == "QUOTA_EXCEEDED"


def test_schema_checksum_drift_fails_closed(client):
    import psycopg

    with psycopg.connect(DSN) as conn:
        conn.execute(
            "UPDATE p4_release.schema_migrations SET checksum_sha256 = %s WHERE version = %s",
            ("0" * 64, "0001_release_lifecycle"),
        )
        conn.commit()
    r = client.get("/api/a11oy/v1/release-lifecycle/schema")
    assert r.status_code == 503
    assert r.json()["state"] == "SCHEMA_CHECKSUM_DRIFT"
    from routers.release_lifecycle import migration_files

    digest = migration_files()[0][2]
    with psycopg.connect(DSN) as conn:
        conn.execute(
            "UPDATE p4_release.schema_migrations SET checksum_sha256 = %s WHERE version = %s",
            (digest, "0001_release_lifecycle"),
        )
        conn.commit()
    ok = client.get("/api/a11oy/v1/release-lifecycle/schema")
    assert ok.status_code == 200


def test_ui_page_and_distinct_renderer(client):
    page = client.get("/release-lifecycle")
    assert page.status_code == 200
    assert "PUBLISHED" in page.text
    assert "EXECUTION_AUTHORIZED" in page.text
    assert "VERIFIED" in page.text
    script = client.get("/szl-release-lifecycle.js")
    assert script.status_code == 200
    assert "collapsed" not in script.text.lower() or "Never collapses" in script.text
    node = subprocess.run(
        ["node", str(ROOT / "tests" / "p4_release_lifecycle_ui.test.js")],
        cwd=ROOT,
        capture_output=True,
        text=True,
    )
    assert node.returncode == 0, node.stdout + node.stderr


def test_console_includes_lifecycle_script():
    import hashlib

    digest = hashlib.sha256((ROOT / "console/assets/szl-release-lifecycle.js").read_bytes()).hexdigest()
    for page in ("console.html", "release-lifecycle.html"):
        html = (ROOT / "pages" / page).read_text()
        assert f'src="/assets/szl-release-lifecycle.js?v={digest[:16]}"' in html


def test_strict_schema_rejects_extra_fields(client):
    r = client.post(
        "/api/a11oy/v1/release-lifecycle/assets",
        headers=auth(key=new_key()),
        json={
            "asset_id": "extra-1",
            "kind": "model",
            "source_revision": "rev-1",
            "artifact_sha256": SHA_A,
            "verified": True,
        },
    )
    assert r.status_code == 422
    assert r.json()["error"] == "SCHEMA_INVALID"


def test_anonymous_lifecycle_writes_are_refused(client):
    asset = "anon-" + uuid.uuid4().hex[:8]
    assert create(client, asset).status_code == 201
    exp = (datetime.now(timezone.utc) + timedelta(hours=1)).isoformat()
    for action, body in (
        ("authorize-execution", {"source_revision": "rev-1", "key_id": "key-1", "expires_at": exp}),
        (
            "execution-proof",
            {
                "source_revision": "rev-1",
                "artifact_sha256": SHA_A,
                "evidence_class": "REAL_EXECUTION",
                "proof_sha256": SHA_P,
            },
        ),
    ):
        anon = client.post(
            f"/api/a11oy/v1/release-lifecycle/assets/{asset}/{action}",
            headers={"Idempotency-Key": new_key()},
            json=body,
        )
        assert anon.status_code == 401, anon.text
        assert anon.json()["error"] == "TENANT_AUTH_REQUIRED"
        foreign = post(client, asset, action, body, token="token-b")
        assert foreign.status_code == 403, foreign.text
        assert foreign.json()["error"] == "WRONG_TENANT"
    got = client.get(f"/api/a11oy/v1/release-lifecycle/assets/{asset}", headers=auth())
    s = states(got.json())
    assert s["EXECUTION_AUTHORIZED"] == "NOT_AUTHORIZED"
    assert s["VERIFIED"] == "NOT_VERIFIED"


def test_failed_or_moved_run_does_not_report_running(client):
    asset = "failrun-" + uuid.uuid4().hex[:8]
    assert create(client, asset).status_code == 201
    run = post(client, asset, "runs", {"source_revision": "rev-1"})
    job = run.json()["job_id"]
    claimed = client.post(
        f"/api/a11oy/v1/release-lifecycle/jobs/{job}/claim",
        headers=auth(key=new_key()),
        json={"worker_id": "worker-f"},
    )
    failed = client.post(
        f"/api/a11oy/v1/release-lifecycle/jobs/{job}/complete",
        headers=auth(key=new_key()),
        json={"worker_id": "worker-f", "fence": claimed.json()["fence"], "outcome": "FAILED"},
    )
    assert failed.status_code == 200, failed.text
    assert states(failed.json())["RUNNING"] == "STOPPED"

    asset2 = "movedrun-" + uuid.uuid4().hex[:8]
    assert create(client, asset2).status_code == 201
    run2 = post(client, asset2, "runs", {"source_revision": "rev-1"})
    assert states(run2.json())["RUNNING"] == "QUEUED"
    moved = post(client, asset2, "source", {"source_revision": "rev-2", "artifact_sha256": SHA_B})
    assert states(moved.json())["RUNNING"] == "STALE"
    job2 = run2.json()["job_id"]
    claimed2 = client.post(
        f"/api/a11oy/v1/release-lifecycle/jobs/{job2}/claim",
        headers=auth(key=new_key()),
        json={"worker_id": "worker-m"},
    )
    done2 = client.post(
        f"/api/a11oy/v1/release-lifecycle/jobs/{job2}/complete",
        headers=auth(key=new_key()),
        json={"worker_id": "worker-m", "fence": claimed2.json()["fence"], "outcome": "COMPLETED"},
    )
    assert done2.status_code == 200, done2.text
    # The completed job was bound to rev-1; the source is now rev-2.
    assert states(done2.json())["RUNNING"] != "RUNNING"


def test_read_observation_is_finite_and_not_cacheable(client, monkeypatch):
    from routers import release_lifecycle as lifecycle
    asset = "observation-" + uuid.uuid4().hex[:8]
    assert create(client, asset).status_code == 201
    fixed = datetime(2026, 12, 29, 1, 0, tzinfo=timezone.utc)
    monkeypatch.setattr(lifecycle, "_now", lambda: fixed)
    for suffix in ("", "/" + asset):
        response = client.get("/api/a11oy/v1/release-lifecycle/assets" + suffix, headers=auth())
        assert response.status_code == 200
        assert response.headers["cache-control"] == "no-store, private"
        views = response.json().get("assets", [response.json().get("asset")])
        view = next(v for v in views if v["asset_id"] == asset)
        assert view["observation_valid_for_ms"] == 15000
        assert datetime.fromisoformat(view["observed_at"].replace("Z", "+00:00")) == fixed


@pytest.mark.parametrize("milliseconds,expected,state", [
    (750, 750, "AUTHORIZED"),
    (60000, 15000, "AUTHORIZED"),
    (-1, 15000, "EXPIRED"),
    (None, 15000, "NOT_AUTHORIZED"),
])
def test_observation_budget_tracks_authorization(client, db, monkeypatch, milliseconds, expected, state):
    import psycopg
    from routers import release_lifecycle as lifecycle
    asset = "expiry-" + uuid.uuid4().hex[:8]
    assert create(client, asset).status_code == 201
    fixed = datetime(2026, 12, 29, 1, 0, tzinfo=timezone.utc)
    expires = fixed + timedelta(milliseconds=milliseconds) if milliseconds is not None else None
    # Deliberately malformed/edge-boundary rows are disposable projection fixtures.
    # They are not signed execution evidence and cannot establish verification.
    with psycopg.connect(db) as conn:
        conn.execute(
            "UPDATE p4_release.assets SET execution_authorized=true, "
            "authorization_revision=source_revision, authorization_expires_at=%s "
            "WHERE tenant_id=%s AND asset_id=%s", (expires, "tenant-a", asset)
        )
    calls = []
    def now():
        calls.append(True)
        return fixed
    monkeypatch.setattr(lifecycle, "_now", now)
    response = client.get("/api/a11oy/v1/release-lifecycle/assets/" + asset, headers=auth())
    assert response.status_code == 200
    view = response.json()["asset"]
    assert view["observation_valid_for_ms"] == expected
    assert states(response.json())["EXECUTION_AUTHORIZED"] == state
    assert states(response.json())["VERIFIED"] != "VERIFIED"
    assert len(calls) == 1
