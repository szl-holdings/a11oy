"""P4 follow-up: outbox dispatcher, governed execution proof, forever-home GPU probe."""

from __future__ import annotations

import json
import socket
import sys
import threading
import uuid
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from test_p4_release_lifecycle import (  # noqa: E402
    DSN,
    SHA_A,
    SHA_P,
    auth,
    client,  # noqa: F401  (fixture)
    create,
    db,  # noqa: F401  (fixture)
    finish_run,
    new_key,
    post,
    signed_live_export,
    states,
    test_key_material,
)


def _pg():
    import psycopg

    return psycopg.connect(DSN, autocommit=True)


def _outbox_rows(asset):
    with _pg() as conn:
        return conn.execute(
            "SELECT event_id, status, attempts, fence FROM p4_release.outbox WHERE asset_id = %s ORDER BY created_at",
            (asset,),
        ).fetchall()


def _reset_outbox():
    with _pg() as conn:
        conn.execute("UPDATE p4_release.outbox SET status = 'DISPATCHED' WHERE status IN ('PENDING','LEASED')")


# ---------------------------------------------------------------- outbox


def test_outbox_dispatch_marks_dispatched_with_idempotency_key(client):
    from routers.p4_outbox_dispatcher import dispatch_once

    _reset_outbox()
    asset = "obx-" + uuid.uuid4().hex[:8]
    assert create(client, asset).status_code == 201
    seen = []

    def sink(event):
        seen.append(event.delivery_key)
        return "receipt-1"

    counts = dispatch_once(DSN, "worker-a", sink)
    assert counts["claimed"] >= 1 and counts["dispatched"] == counts["claimed"], counts
    assert all(k.startswith("p4:tenant-a:") for k in seen)
    rows = _outbox_rows(asset)
    assert rows and all(r[1] == "DISPATCHED" for r in rows)
    again = dispatch_once(DSN, "worker-a", sink)
    assert again["claimed"] == 0


def test_outbox_unconfigured_sink_never_marks_dispatched(client, monkeypatch):
    from routers.p4_outbox_dispatcher import dispatch_once, http_sink_from_env

    _reset_outbox()
    monkeypatch.delenv("A11OY_P4_OUTBOX_SINK_URL", raising=False)
    asset = "obx-" + uuid.uuid4().hex[:8]
    assert create(client, asset).status_code == 201
    counts = dispatch_once(DSN, "worker-a", http_sink_from_env(), backoff_seconds=0)
    assert counts["dispatched"] == 0 and counts["retried"] >= 1
    assert all(r[1] == "PENDING" for r in _outbox_rows(asset))


def test_outbox_retry_then_dead_letter(client):
    from routers.p4_outbox_dispatcher import DispatchError, dispatch_once

    _reset_outbox()
    asset = "obx-" + uuid.uuid4().hex[:8]
    assert create(client, asset).status_code == 201

    def failing(event):
        raise DispatchError("sink down")

    first = dispatch_once(DSN, "worker-a", failing, max_attempts=2, backoff_seconds=0)
    assert first["retried"] >= 1 and first["dead_lettered"] == 0
    second = dispatch_once(DSN, "worker-b", failing, max_attempts=2, backoff_seconds=0)
    assert second["dead_lettered"] >= 1
    rows = _outbox_rows(asset)
    assert all(r[1] == "DEAD_LETTER" and r[2] == 2 for r in rows)
    assert dispatch_once(DSN, "worker-c", lambda e: None)["claimed"] == 0


def test_outbox_permanent_failure_dead_letters_immediately(client):
    from routers.p4_outbox_dispatcher import PermanentDispatchError, dispatch_once

    _reset_outbox()
    asset = "obx-" + uuid.uuid4().hex[:8]
    assert create(client, asset).status_code == 201

    def rejected(event):
        raise PermanentDispatchError("SINK_HTTP_422")

    counts = dispatch_once(DSN, "worker-a", rejected)
    assert counts["dead_lettered"] >= 1 and counts["retried"] == 0
    assert all(r[1] == "DEAD_LETTER" for r in _outbox_rows(asset))


def test_outbox_crashed_worker_lease_expires_and_stale_worker_cannot_dispatch(client):
    from routers.p4_outbox_dispatcher import claim_batch, dispatch_once, mark_dispatched

    _reset_outbox()
    asset = "obx-" + uuid.uuid4().hex[:8]
    assert create(client, asset).status_code == 201
    import psycopg

    # Worker A claims, delivers, then crashes before recording DISPATCHED.
    with psycopg.connect(DSN) as conn:
        claimed = claim_batch(conn, "worker-a", 10, 30)
        conn.commit()
    assert claimed
    delivered = []
    # Lease still held: nobody else can claim.
    assert dispatch_once(DSN, "worker-b", lambda e: delivered.append(e.delivery_key))["claimed"] == 0
    with _pg() as conn:
        conn.execute(
            "UPDATE p4_release.outbox SET lease_expires_at = now() - interval '1 second' WHERE status = 'LEASED'"
        )
    # Worker B reclaims the expired lease with a higher fence and dispatches.
    counts = dispatch_once(DSN, "worker-b", lambda e: delivered.append(e.delivery_key) or "r")
    assert counts["dispatched"] == len(claimed)
    # Redelivery used the same idempotency key, so a consumer can dedupe.
    assert len(set(delivered)) == len(delivered)
    # Stale worker A wakes up and tries to record its own outcome: refused.
    with psycopg.connect(DSN) as conn:
        for event in claimed:
            assert mark_dispatched(conn, event, "worker-a", "stale") is False
        conn.commit()
    rows = _outbox_rows(asset)
    assert all(r[1] == "DISPATCHED" and r[3] == 2 for r in rows)


def test_outbox_concurrent_workers_do_not_double_claim(client):
    from routers.p4_outbox_dispatcher import claim_batch
    import psycopg

    _reset_outbox()
    for _ in range(4):
        assert create(client, "obx-" + uuid.uuid4().hex[:8]).status_code == 201
    c1 = psycopg.connect(DSN)
    c2 = psycopg.connect(DSN)
    try:
        a = claim_batch(c1, "worker-1", 100, 30)
        b = claim_batch(c2, "worker-2", 100, 30)
        c1.commit()
        c2.commit()
    finally:
        c1.close()
        c2.close()
    ids_a = {e.event_id for e in a}
    ids_b = {e.event_id for e in b}
    assert ids_a and not (ids_a & ids_b)
    _reset_outbox()


def test_outbox_http_sink_sends_idempotency_key(client):
    from routers.p4_outbox_dispatcher import dispatch_once, http_sink_from_env

    received = []

    class H(BaseHTTPRequestHandler):
        def do_POST(self):
            n = int(self.headers.get("Content-Length", "0"))
            received.append((self.headers.get("Idempotency-Key"), json.loads(self.rfile.read(n))))
            self.send_response(202)
            self.send_header("X-Dispatch-Receipt", "ack")
            self.end_headers()

        def log_message(self, *a):
            pass

    srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    try:
        _reset_outbox()
        asset = "obx-" + uuid.uuid4().hex[:8]
        assert create(client, asset).status_code == 201
        import os

        os.environ["A11OY_P4_OUTBOX_SINK_URL"] = f"http://127.0.0.1:{srv.server_address[1]}/events"
        try:
            counts = dispatch_once(DSN, "worker-http", http_sink_from_env())
        finally:
            os.environ.pop("A11OY_P4_OUTBOX_SINK_URL", None)
    finally:
        srv.shutdown()
    assert counts["dispatched"] >= 1 and counts["dispatched"] == counts["claimed"]
    assert received and all(k and k.startswith("p4:tenant-a:") for k, _ in received)
    assert all(r[1] == "DISPATCHED" for r in _outbox_rows(asset))


# ---------------------------------------------------------------- governed proof


def _ready_for_proof(client, asset):
    assert create(client, asset).status_code == 201
    assert post(client, asset, "publish", {"source_revision": "rev-1", "artifact_sha256": SHA_A}).status_code == 200
    finish_run(client, post(client, asset, "runs", {"source_revision": "rev-1"}))
    assert post(
        client,
        asset,
        "evaluate",
        {"source_revision": "rev-1", "artifact_sha256": SHA_A, "outcome": "EVALUATED", "evidence_class": "REAL_EVALUATION"},
    ).status_code == 200
    exp = (datetime.now(timezone.utc) + timedelta(hours=1)).isoformat()
    assert post(
        client, asset, "authorize-execution", {"source_revision": "rev-1", "key_id": "key-1", "expires_at": exp}
    ).status_code == 200


def _proof(client, asset, export, token="token-a"):
    body = {
        "source_revision": "rev-1",
        "artifact_sha256": SHA_A,
        "evidence_class": "REAL_EXECUTION",
        "proof_sha256": SHA_P,
    }
    if export is not None:
        body["governed_export"] = export
    return post(client, asset, "execution-proof", body, token=token)


def _assert_rejected(resp, reason):
    assert resp.status_code == 409, resp.text
    assert resp.json()["error"] == "GOVERNED_EXECUTION_PROOF_REQUIRED"
    assert resp.json()["reason"] == reason


def test_self_asserted_real_execution_is_refused(client):
    asset = "gp-" + uuid.uuid4().hex[:8]
    _ready_for_proof(client, asset)
    _assert_rejected(_proof(client, asset, None), "GOVERNED_EXPORT_REQUIRED")
    got = client.get(f"/api/a11oy/v1/release-lifecycle/assets/{asset}", headers=auth())
    assert states(got.json())["VERIFIED"] != "VERIFIED"


def test_synthetic_governed_export_cannot_be_real_execution(client):
    asset = "gp-" + uuid.uuid4().hex[:8]
    _ready_for_proof(client, asset)
    export = signed_live_export(tenant="tenant-a", source_revision="rev-1", provenance="SYNTHETIC_FIXTURE", live=False)
    _assert_rejected(_proof(client, asset, export), "SYNTHETIC_EXPORT_NOT_LIVE")


def test_export_signed_by_unknown_key_is_refused(client):
    from cryptography.hazmat.primitives.asymmetric import ec

    asset = "gp-" + uuid.uuid4().hex[:8]
    _ready_for_proof(client, asset)
    other = ec.generate_private_key(ec.SECP256R1())
    _assert_rejected(_proof(client, asset, signed_live_export(tenant="tenant-a", source_revision="rev-1", key=other)), "KEY_ID_MISMATCH")


def test_tampered_export_is_refused(client):
    asset = "gp-" + uuid.uuid4().hex[:8]
    _ready_for_proof(client, asset)
    export = signed_live_export(tenant="tenant-a", source_revision="rev-1")
    export["approval_id"] = "approval-forged"
    _assert_rejected(_proof(client, asset, export), "EXPORT_SIGNATURE_MISMATCH")
    export2 = signed_live_export(tenant="tenant-a", source_revision="rev-1")
    export2["export_sha256"] = "0" * 64
    _assert_rejected(_proof(client, asset, export2), "EXPORT_DIGEST_MISMATCH")


def test_export_bound_to_other_tenant_or_revision_is_refused(client):
    asset = "gp-" + uuid.uuid4().hex[:8]
    _ready_for_proof(client, asset)
    _assert_rejected(
        _proof(client, asset, signed_live_export(tenant="tenant-b", source_revision="rev-1")), "TENANT_MISMATCH"
    )
    _assert_rejected(
        _proof(client, asset, signed_live_export(tenant="tenant-a", source_revision="rev-9")),
        "SOURCE_REVISION_MISMATCH",
    )


def test_unconfigured_or_revoked_trust_anchor_fails_closed(client, monkeypatch):
    asset = "gp-" + uuid.uuid4().hex[:8]
    _ready_for_proof(client, asset)
    export = signed_live_export(tenant="tenant-a", source_revision="rev-1")
    _, key_id = test_key_material()
    monkeypatch.setenv("A11OY_P4_GOVERNED_REVOKED_KEY_IDS", key_id)
    _assert_rejected(_proof(client, asset, export), "GOVERNED_EXPORT_KEY_REVOKED")
    monkeypatch.delenv("A11OY_P4_GOVERNED_REVOKED_KEY_IDS")
    monkeypatch.delenv("A11OY_P4_GOVERNED_EXPORT_PUBKEY_PEM")
    _assert_rejected(_proof(client, asset, export), "GOVERNED_EXPORT_TRUST_UNCONFIGURED")


def test_valid_live_export_records_digest_and_revocation_blocks_verify(client, monkeypatch):
    asset = "gp-" + uuid.uuid4().hex[:8]
    _ready_for_proof(client, asset)
    export = signed_live_export(tenant="tenant-a", source_revision="rev-1")
    ok = _proof(client, asset, export)
    assert ok.status_code == 200, ok.text
    with _pg() as conn:
        row = conn.execute(
            "SELECT governed_export_sha256, governed_export_key_id FROM p4_release.assets WHERE asset_id = %s",
            (asset,),
        ).fetchone()
    assert row[0] == export["export_sha256"] and row[1] == test_key_material()[1]
    # Revoke the custodian key after the proof was recorded: verify fails closed.
    monkeypatch.setenv("A11OY_P4_GOVERNED_REVOKED_KEY_IDS", row[1])
    ver = post(client, asset, "verify", {"source_revision": "rev-1", "artifact_sha256": SHA_A})
    assert ver.status_code == 409
    assert "GOVERNED_EXECUTION_PROOF_REQUIRED" in ver.json()["reasons"]
    monkeypatch.delenv("A11OY_P4_GOVERNED_REVOKED_KEY_IDS")
    ver = post(client, asset, "verify", {"source_revision": "rev-1", "artifact_sha256": SHA_A})
    assert ver.status_code == 200, ver.text
    assert states(ver.json())["VERIFIED"] == "VERIFIED"


# ---------------------------------------------------------------- GPU probe


class _Probe(BaseHTTPRequestHandler):
    body = b'{"gpu_available": true}'
    status = 200
    delay = 0.0

    def do_GET(self):
        import time

        if self.delay:
            time.sleep(self.delay)
        self.send_response(self.status)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(self.body)

    def log_message(self, *a):
        pass


def _serve_probe():
    srv = ThreadingHTTPServer(("127.0.0.1", 0), _Probe)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv


def _run_gpu(client):
    asset = "gpu-" + uuid.uuid4().hex[:8]
    assert create(client, asset).status_code == 201
    return post(client, asset, "runs", {"source_revision": "rev-1", "gpu_required": True, "gpu_units": 1})


def test_gpu_probe_unconfigured_fails_closed(client, monkeypatch):
    monkeypatch.delenv("A11OY_P4_GPU_AVAILABLE", raising=False)
    monkeypatch.delenv("A11OY_P4_GPU_PROBE_URL", raising=False)
    r = _run_gpu(client)
    assert r.status_code == 503 and r.json()["error"] == "GPU_UNAVAILABLE"
    ready = client.get("/api/a11oy/v1/release-lifecycle/ready")
    assert ready.json()["gpu_available"] is False


def test_gpu_probe_live_available_and_unavailable(client, monkeypatch):
    monkeypatch.delenv("A11OY_P4_GPU_AVAILABLE", raising=False)
    srv = _serve_probe()
    try:
        monkeypatch.setenv("A11OY_P4_GPU_PROBE_URL", f"http://127.0.0.1:{srv.server_address[1]}/gpu")
        _Probe.body, _Probe.status, _Probe.delay = b'{"gpu_available": true}', 200, 0
        assert _run_gpu(client).status_code == 202
        _Probe.body = b'{"gpu_available": false}'
        assert _run_gpu(client).status_code == 503
        _Probe.body, _Probe.status = b'{"gpu_available": true}', 503
        assert _run_gpu(client).status_code == 503
        _Probe.body, _Probe.status = b"not json", 200
        assert _run_gpu(client).status_code == 503
        _Probe.body = b'{"gpu_available": "true"}'
        assert _run_gpu(client).status_code == 503
    finally:
        srv.shutdown()


def test_gpu_probe_unreachable_or_timeout_fails_closed(client, monkeypatch):
    monkeypatch.delenv("A11OY_P4_GPU_AVAILABLE", raising=False)
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    monkeypatch.setenv("A11OY_P4_GPU_PROBE_URL", f"http://127.0.0.1:{port}/gpu")
    assert _run_gpu(client).status_code == 503
    srv = _serve_probe()
    try:
        _Probe.body, _Probe.status, _Probe.delay = b'{"gpu_available": true}', 200, 1.5
        monkeypatch.setenv("A11OY_P4_GPU_PROBE_URL", f"http://127.0.0.1:{srv.server_address[1]}/gpu")
        monkeypatch.setenv("A11OY_P4_GPU_PROBE_TIMEOUT", "0.3")
        assert _run_gpu(client).status_code == 503
    finally:
        _Probe.delay = 0
        srv.shutdown()


def test_gpu_explicit_override_still_supported(client, monkeypatch):
    monkeypatch.setenv("A11OY_P4_GPU_PROBE_URL", "http://127.0.0.1:9/gpu")
    monkeypatch.setenv("A11OY_P4_GPU_AVAILABLE", "1")
    assert _run_gpu(client).status_code == 202
    monkeypatch.setenv("A11OY_P4_GPU_AVAILABLE", "0")
    assert _run_gpu(client).status_code == 503
