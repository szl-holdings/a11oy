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
    "A11OY_P4_DATABASE_URL",
    "postgresql://p4@/postgres?host=/tmp/p4-pg&port=55471",
)

SHA_A = "a" * 64
SHA_B = "b" * 64
SHA_P = "c" * 64


@pytest.fixture(scope="session")
def db():
    os.environ["A11OY_P4_DATABASE_URL"] = DSN
    import psycopg

    with psycopg.connect(DSN, autocommit=True) as conn:
        conn.execute("DROP SCHEMA IF EXISTS p4_release CASCADE")
    yield DSN


@pytest.fixture()
def client(db, monkeypatch):
    monkeypatch.setenv("A11OY_P4_DATABASE_URL", db)
    monkeypatch.setenv(
        "A11OY_P4_TENANT_TOKENS",
        json.dumps({"token-a": "tenant-a", "token-b": "tenant-b"}),
    )
    monkeypatch.setenv("A11OY_P4_GPU_AVAILABLE", "1")
    pem, key_id = test_key_material()
    monkeypatch.setenv("A11OY_P4_GOVERNED_EXPORT_PUBKEY_PEM", pem)
    monkeypatch.setenv("A11OY_P4_GOVERNED_EXPORT_KEY_ID", key_id)
    monkeypatch.delenv("A11OY_P4_GOVERNED_REVOKED_KEY_IDS", raising=False)
    monkeypatch.delenv("A11OY_P4_GPU_PROBE_URL", raising=False)
    monkeypatch.setenv("A11OY_P4_MAX_ASSETS", "50")
    monkeypatch.setenv("A11OY_P4_MAX_OPEN_JOBS", "10")
    monkeypatch.setenv("A11OY_P4_MAX_GPU_UNITS", "4")
    from fastapi.testclient import TestClient
    from routers.release_lifecycle import create_app

    with TestClient(create_app()) as c:
        yield c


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

# --- governed export fixture (TEST ONLY; signed by an ephemeral test key) ---
_TEST_KEY = None


def _test_key():
    global _TEST_KEY
    if _TEST_KEY is None:
        from cryptography.hazmat.primitives.asymmetric import ec

        _TEST_KEY = ec.generate_private_key(ec.SECP256R1())
    return _TEST_KEY


def test_key_material():
    from cryptography.hazmat.primitives import serialization

    pem = _test_key().public_key().public_bytes(
        serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo
    )
    import hashlib

    return pem.decode(), hashlib.sha256(pem.strip()).hexdigest()


def signed_live_export(*, tenant, source_revision, provenance="LIVE", live=True, key=None, tamper=None):
    """Build a governed-export shaped document. LIVE here is a signed TEST fixture,
    not evidence of real execution."""
    from cryptography.hazmat.primitives import hashes
    from cryptography.hazmat.primitives.asymmetric import ec
    import base64
    from routers import p4_governed_proof as gp

    signer = key or _test_key()
    _, key_id = test_key_material()
    if key is not None:
        from cryptography.hazmat.primitives import serialization
        import hashlib

        pem = key.public_key().public_bytes(serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo)
        key_id = hashlib.sha256(pem.strip()).hexdigest()
    request = {"schema": "szl.governed-execution-request/v1", "tenant_id": tenant, "source_revision": source_revision}
    observation = {"schema": "szl.execution-observation-export/v1", "bundle": {"label": provenance}}
    export = {
        "schema": gp.EXPORT_SCHEMA,
        "request": request,
        "request_sha256": gp.request_digest(request),
        "authorization": {"fixture": True},
        "authorization_key_id": key_id,
        "approval_id": "approval-test",
        "execution": {"status": "COMPLETED", "provenance": provenance, "live_execution": live},
        "observation_export": observation,
        "storage_sha256": gp._sha(gp._canonical(observation)),
        "tenant_id": tenant,
        "provenance": provenance,
        "live_execution": live,
        "publication_eligible": False,
        "execution_authorized": False,
        "protected_main_readmitted": False,
    }
    signed = {name: export[name] for name in gp.EXPORT_SIGNED_FIELDS}
    raw = gp._canonical(signed)
    kind = gp.EXPORT_TYPE.encode()
    pae = b"DSSEv1 " + str(len(kind)).encode() + b" " + kind + b" " + str(len(raw)).encode() + b" " + raw
    sig = signer.sign(pae, ec.ECDSA(hashes.SHA256()))
    export["export_signature"] = {
        "payloadType": gp.EXPORT_TYPE,
        "payload": base64.b64encode(raw).decode(),
        "signatures": [{"keyid": key_id, "sig": base64.b64encode(sig).decode()}],
    }
    export["export_sha256"] = gp.export_digest(export)
    if tamper:
        export.update(tamper)
    return export


def test_schema_verified_on_boot(client):
    r = client.get("/api/a11oy/v1/release-lifecycle/schema")
    assert r.status_code == 200
    body = r.json()
    assert body["ok"] is True
    assert body["state"] == "SCHEMA_CURRENT"
    assert body["applied_versions"] == ["0001_release_lifecycle", "0002_queued_run_state", "0003_outbox_dispatch_and_governed_proof"]


def test_happy_path_real_api_keeps_states_distinct(client):
    asset = "happy-" + uuid.uuid4().hex[:8]
    created = create(client, asset)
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

    pub = post(client, asset, "publish", {"source_revision": "rev-1", "artifact_sha256": SHA_A})
    assert pub.status_code == 200, pub.text
    assert states(pub.json())["PUBLISHED"] == "PUBLISHED"
    assert states(pub.json())["VERIFIED"] == "NOT_VERIFIED"

    run = post(client, asset, "runs", {"source_revision": "rev-1", "gpu_required": True, "gpu_units": 1})
    assert run.status_code == 202, run.text
    # A queued run is not a running runtime.
    assert run.json()["job_state"] == "QUEUED"
    assert states(run.json())["RUNNING"] == "QUEUED"
    assert states(run.json())["VERIFIED"] == "NOT_VERIFIED"
    early = post(client, asset, "verify", {"source_revision": "rev-1", "artifact_sha256": SHA_A})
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
            "source_revision": "rev-1",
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
        {"source_revision": "rev-1", "key_id": "key-1", "expires_at": exp},
    )
    assert au.status_code == 200, au.text
    assert states(au.json())["EXECUTION_AUTHORIZED"] == "AUTHORIZED"
    assert states(au.json())["VERIFIED"] == "NOT_VERIFIED"

    self_asserted = post(
        client,
        asset,
        "execution-proof",
        {
            "source_revision": "rev-1",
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
            "source_revision": "rev-1",
            "artifact_sha256": SHA_A,
            "evidence_class": "REAL_EXECUTION",
            "proof_sha256": SHA_P,
            "governed_export": signed_live_export(tenant="tenant-a", source_revision="rev-1"),
        },
    )
    assert proof.status_code == 200, proof.text

    ver = post(client, asset, "verify", {"source_revision": "rev-1", "artifact_sha256": SHA_A})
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
    assert create(client, asset).status_code == 201
    assert post(client, asset, "publish", {"source_revision": "rev-1", "artifact_sha256": SHA_A}).status_code == 200
    finish_run(client, post(client, asset, "runs", {"source_revision": "rev-1"}))
    assert post(
        client,
        asset,
        "evaluate",
        {
            "source_revision": "rev-1",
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
        {"source_revision": "rev-1", "key_id": "key-1", "expires_at": exp},
    ).status_code == 200
    assert post(
        client,
        asset,
        "execution-proof",
        {
            "source_revision": "rev-1",
            "artifact_sha256": SHA_A,
            "evidence_class": "REAL_EXECUTION",
            "proof_sha256": SHA_P,
            "governed_export": signed_live_export(tenant="tenant-a", source_revision="rev-1"),
        },
    ).status_code == 200
    assert post(client, asset, "verify", {"source_revision": "rev-1", "artifact_sha256": SHA_A}).status_code == 200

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
    html = (ROOT / "pages" / "console.html").read_text(errors="replace")
    assert "/assets/szl-release-lifecycle.js" in html
    assert (ROOT / "console" / "assets" / "szl-release-lifecycle.js").is_file()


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
