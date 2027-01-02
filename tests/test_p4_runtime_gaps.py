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
    TEST_SOURCE_REVISION,
    auth,
    client,  # noqa: F401  (fixture)
    create,
    db,  # noqa: F401  (fixture)
    finish_run,
    new_key,
    post,
    rewrap_governed_export,
    runtime_key_material,
    signed_live_export,
    states,
    test_key_material,
    unwrap_governed_export,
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


def _ready_for_proof(client, asset, *, gpu_required=True):
    assert create(client, asset, rev=TEST_SOURCE_REVISION).status_code == 201
    assert post(client, asset, "publish", {"source_revision": TEST_SOURCE_REVISION, "artifact_sha256": SHA_A}).status_code == 200
    finish_run(client, post(client, asset, "runs", {"source_revision": TEST_SOURCE_REVISION, "gpu_required": gpu_required}))
    assert post(
        client,
        asset,
        "evaluate",
        {"source_revision": TEST_SOURCE_REVISION, "artifact_sha256": SHA_A, "outcome": "EVALUATED", "evidence_class": "REAL_EVALUATION"},
    ).status_code == 200
    exp = (datetime.now(timezone.utc) + timedelta(hours=1)).isoformat()
    assert post(
        client, asset, "authorize-execution", {"source_revision": TEST_SOURCE_REVISION, "key_id": "key-1", "expires_at": exp}
    ).status_code == 200


def _proof(client, asset, export, token="token-a"):
    body = {
        "source_revision": TEST_SOURCE_REVISION,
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
    export = signed_live_export(tenant="tenant-a", provenance="SYNTHETIC_FIXTURE", live=False)
    _assert_rejected(_proof(client, asset, export), "SYNTHETIC_EXPORT_NOT_LIVE")


def test_export_signed_by_unknown_key_is_refused(client):
    from cryptography.hazmat.primitives.asymmetric import ec

    asset = "gp-" + uuid.uuid4().hex[:8]
    _ready_for_proof(client, asset)
    other = ec.generate_private_key(ec.SECP256R1())
    _assert_rejected(_proof(client, asset, signed_live_export(tenant="tenant-a", key=other)), "KEY_ID_MISMATCH")


def test_tampered_export_is_refused(client):
    asset = "gp-" + uuid.uuid4().hex[:8]
    _ready_for_proof(client, asset)
    export = unwrap_governed_export(signed_live_export(tenant="tenant-a"))
    export["request"] = dict(export["request"], tenant_id="tenant-forged")
    _assert_rejected(_proof(client, asset, rewrap_governed_export(export)), "REQUEST_DIGEST_MISMATCH")
    export2 = unwrap_governed_export(signed_live_export(tenant="tenant-a"))
    export2["native_export_sha256"] = "0" * 64
    _assert_rejected(_proof(client, asset, rewrap_governed_export(export2)), "EXPORT_DIGEST_MISMATCH")


def test_export_bound_to_other_tenant_or_revision_is_refused(client):
    asset = "gp-" + uuid.uuid4().hex[:8]
    _ready_for_proof(client, asset)
    _assert_rejected(
        _proof(client, asset, signed_live_export(tenant="tenant-b")), "TENANT_MISMATCH"
    )
    _assert_rejected(
        _proof(client, asset, signed_live_export(tenant="tenant-a", source_revision="9" * 40)),
        "SOURCE_REVISION_MISMATCH",
    )


def test_unconfigured_or_revoked_trust_anchor_fails_closed(client, monkeypatch):
    asset = "gp-" + uuid.uuid4().hex[:8]
    _ready_for_proof(client, asset)
    export = signed_live_export(tenant="tenant-a")
    _, key_id = test_key_material()
    monkeypatch.setenv("A11OY_P4_GOVERNED_REVOKED_KEY_IDS", key_id)
    _assert_rejected(_proof(client, asset, export), "GOVERNED_EXPORT_KEY_REVOKED")
    monkeypatch.delenv("A11OY_P4_GOVERNED_REVOKED_KEY_IDS")
    monkeypatch.delenv("A11OY_P4_GOVERNED_EXPORT_PUBKEY_PEM")
    _assert_rejected(_proof(client, asset, export), "GOVERNED_EXPORT_TRUST_UNCONFIGURED")


def test_valid_live_export_records_digest_and_revocation_blocks_verify(client, monkeypatch):
    asset = "gp-" + uuid.uuid4().hex[:8]
    _ready_for_proof(client, asset)
    export = signed_live_export(tenant="tenant-a")
    ok = _proof(client, asset, export)
    assert ok.status_code == 200, ok.text
    from routers.p4_governed_proof import export_digest

    with _pg() as conn:
        row = conn.execute(
            "SELECT governed_export_sha256, governed_export_key_id FROM p4_release.assets WHERE asset_id = %s",
            (asset,),
        ).fetchone()
    assert row[0] == export_digest(export) and row[1] == test_key_material()[1]
    # Revoke the custodian key after the proof was recorded: verify fails closed.
    monkeypatch.setenv("A11OY_P4_GOVERNED_REVOKED_KEY_IDS", row[1])
    ver = post(client, asset, "verify", {"source_revision": TEST_SOURCE_REVISION, "artifact_sha256": SHA_A})
    assert ver.status_code == 409
    assert "GOVERNED_EXECUTION_PROOF_REQUIRED" in ver.json()["reasons"]
    monkeypatch.delenv("A11OY_P4_GOVERNED_REVOKED_KEY_IDS")
    ver = post(client, asset, "verify", {"source_revision": TEST_SOURCE_REVISION, "artifact_sha256": SHA_A})
    assert ver.status_code == 200, ver.text
    assert states(ver.json())["VERIFIED"] == "VERIFIED"


def test_operator_export_v1_with_separate_keys_passes(client):
    asset = "gp-" + uuid.uuid4().hex[:8]
    _ready_for_proof(client, asset)
    export = signed_live_export(tenant="tenant-a")
    assert unwrap_governed_export(export)["schema"] == "szl.governed-operator-export/v1"
    _, approval_key_id = test_key_material()
    _, runtime_key_id = runtime_key_material()
    assert approval_key_id != runtime_key_id
    ok = _proof(client, asset, export)
    assert ok.status_code == 200, ok.text
    ver = post(client, asset, "verify", {"source_revision": TEST_SOURCE_REVISION, "artifact_sha256": SHA_A})
    assert ver.status_code == 200, ver.text
    assert states(ver.json())["VERIFIED"] == "VERIFIED"


def test_equal_custodian_and_runtime_key_ids_fail_closed(client, monkeypatch):
    asset = "gp-" + uuid.uuid4().hex[:8]
    _ready_for_proof(client, asset)
    pem, key_id = test_key_material()
    monkeypatch.setenv("A11OY_P4_RUNTIME_PUBKEY_PEM", pem)
    monkeypatch.setenv("A11OY_P4_RUNTIME_KEY_ID", key_id)
    export = signed_live_export(tenant="tenant-a", same_key_ids=True)
    _assert_rejected(_proof(client, asset, export), "SEPARATE_APPROVAL_AUTHORITY_REQUIRED")
    got = client.get(f"/api/a11oy/v1/release-lifecycle/assets/{asset}", headers=auth())
    assert states(got.json())["VERIFIED"] != "VERIFIED"


def test_boot_id_and_nonce_bindings_are_required(client):
    asset = "gp-" + uuid.uuid4().hex[:8]
    _ready_for_proof(client, asset)
    _assert_rejected(
        _proof(client, asset, signed_live_export(tenant="tenant-a", boot_id="other-boot")),
        "BOOT_ID_MISMATCH",
    )
    export = unwrap_governed_export(signed_live_export(tenant="tenant-a"))
    export["request"] = dict(export["request"], run_nonce="22" * 32)
    export["request_sha256"] = __import__("routers.p4_governed_proof", fromlist=["request_digest"]).request_digest(
        export["request"]
    )
    _assert_rejected(_proof(client, asset, rewrap_governed_export(export)), "AUTHORIZATION_REQUEST_MISMATCH")


def _rebind_native(export):
    from routers import p4_governed_proof as gp

    inner = unwrap_governed_export(export)
    inner["native_export_sha256"] = gp._sha(gp._canonical(inner["native_export"]))
    return rewrap_governed_export(inner)


@pytest.mark.parametrize(
    ("change", "reason"),
    [
        ("case_id", "CASE_SET_MISMATCH"),
        ("response_status", "RESPONSE_STATUS_MISMATCH"),
        ("request_sha256", "REQUEST_HASH_MISMATCH"),
        ("started_at", "OBSERVATION_TIME_INVALID"),
        ("response", "ASSERTION_MISMATCH"),
        ("readback", "ASSERTION_MISMATCH"),
    ],
)
def test_signed_native_observation_must_match_plan(client, change, reason):
    import base64
    from routers import p4_governed_proof as gp
    from tools import execution_acceptance as acceptance
    from test_p4_release_lifecycle import _dsse, _runtime_key

    asset = "gp-" + uuid.uuid4().hex[:8]
    _ready_for_proof(client, asset, gpu_required=False)
    inner = signed_live_export(tenant="tenant-a", wrap=False)
    row = inner["native_export"]["bundle"]["observations"][0]
    receipt = unwrap_governed_export(row["receipt"])
    if change in {"response", "readback"}:
        raw = b'{"ok":false}' if change == "response" else b'{"saved":false}'
        row[change + "_b64"] = base64.b64encode(raw).decode()
        receipt[change + "_sha256"] = gp._sha(raw)
    else:
        receipt[change] = {
            "case_id": "unplanned-case",
            "response_status": 503,
            "request_sha256": "0" * 64,
            "started_at": "2000-01-01T00:00:00Z",
        }[change]
    # Keep both signatures and all enclosing digests valid for the changed row.
    row["receipt"] = _dsse(receipt, acceptance.RECEIPT_TYPE, _runtime_key(), runtime_key_material()[1])
    _assert_rejected(_proof(client, asset, _rebind_native(inner)), reason)
    verify = post(client, asset, "verify", {"source_revision": TEST_SOURCE_REVISION, "artifact_sha256": SHA_A})
    assert verify.status_code == 409, verify.text
    assert "REAL_EXECUTION_PROOF_REQUIRED" in verify.json()["reasons"]
    assert states(verify.json())["VERIFIED"] != "VERIFIED"


def test_signed_native_plan_must_be_current(client):
    from routers import p4_governed_proof as gp
    from tools import execution_acceptance as acceptance
    from test_p4_release_lifecycle import _dsse, _runtime_key, _test_key

    asset = "gp-" + uuid.uuid4().hex[:8]
    _ready_for_proof(client, asset, gpu_required=False)
    inner = signed_live_export(tenant="tenant-a", wrap=False)
    bundle = inner["native_export"]["bundle"]
    plan = unwrap_governed_export(bundle["plan"])
    plan["expires_at"] = inner["completed_at"]
    bundle["plan"] = _dsse(plan, acceptance.PLAN_TYPE, _test_key(), test_key_material()[1])
    plan_hash = gp._sha(gp._canonical(plan))
    for row in bundle["observations"]:
        receipt = unwrap_governed_export(row["receipt"])
        receipt["plan_sha256"] = plan_hash
        row["receipt"] = _dsse(receipt, acceptance.RECEIPT_TYPE, _runtime_key(), runtime_key_material()[1])
    _assert_rejected(_proof(client, asset, _rebind_native(inner)), "PLAN_EXPIRED_OR_INVALID")


def test_native_proof_requires_exact_asset_revision(client):
    from routers import p4_governed_proof as gp

    export = signed_live_export(tenant="tenant-a", source_revision="rev-1")
    with pytest.raises(gp.ProofRejected, match="^EXACT_REVISIONS_REQUIRED$"):
        gp.verify_governed_export(export, tenant_id="tenant-a", source_revision="rev-1")


def test_unsigned_authorization_and_observation_bundles_fail_closed(client):
    """Adversarial: unsigned nested authorization or fabricated bundles never verify."""
    import base64
    import json
    from cryptography.hazmat.primitives.asymmetric import ec
    from routers import p4_governed_proof as gp
    from tools import execution_acceptance as acceptance
    from test_p4_release_lifecycle import _dsse, _runtime_key, runtime_key_material

    asset = "gp-" + uuid.uuid4().hex[:8]
    _ready_for_proof(client, asset)

    unsigned_dict = unwrap_governed_export(signed_live_export(tenant="tenant-a"))
    payload = json.loads(base64.b64decode(unsigned_dict["authorization"]["payload"]))
    unsigned_dict["authorization"] = payload
    unsigned_dict["authorization_sha256"] = gp._sha(gp._canonical(payload))
    _assert_rejected(_proof(client, asset, rewrap_governed_export(unsigned_dict)), "SIGNED_AUTHORIZATION_ENVELOPE_REQUIRED")

    unsigned_str = unwrap_governed_export(signed_live_export(tenant="tenant-a"))
    unsigned_str["authorization"] = unsigned_str["authorization"]["payload"]
    unsigned_str["authorization_sha256"] = gp._sha(gp._canonical(unsigned_str["authorization"]))
    _assert_rejected(_proof(client, asset, rewrap_governed_export(unsigned_str)), "SIGNED_AUTHORIZATION_ENVELOPE_REQUIRED")

    unsigned_bundle = unwrap_governed_export(signed_live_export(tenant="tenant-a"))
    fabricated = []
    for row in unsigned_bundle["native_export"]["bundle"]["observations"]:
        receipt = json.loads(base64.b64decode(row["receipt"]["payload"]))
        fabricated.append({**row, "receipt": receipt})
    unsigned_bundle["native_export"]["bundle"]["observations"] = fabricated
    _assert_rejected(_proof(client, asset, _rebind_native(unsigned_bundle)), "SIGNED_RUNTIME_RECEIPT_REQUIRED")

    unmatched = unwrap_governed_export(signed_live_export(tenant="tenant-a"))
    _, runtime_key_id = runtime_key_material()
    forged_rows = []
    for row in unmatched["native_export"]["bundle"]["observations"]:
        receipt = json.loads(base64.b64decode(row["receipt"]["payload"]))
        receipt["run_nonce"] = "33" * 32
        receipt["runtime_boot_id"] = "forged-boot"
        forged_rows.append(
            {**row, "receipt": _dsse(receipt, acceptance.RECEIPT_TYPE, _runtime_key(), runtime_key_id)}
        )
    unmatched["native_export"]["bundle"]["observations"] = forged_rows
    rejected = _proof(client, asset, _rebind_native(unmatched))
    assert rejected.status_code == 409, rejected.text
    assert rejected.json()["error"] == "GOVERNED_EXECUTION_PROOF_REQUIRED"
    assert rejected.json()["reason"] in {"NONCE_MISMATCH", "BOOT_ID_MISMATCH"}

    foreign = unwrap_governed_export(signed_live_export(tenant="tenant-a"))
    other = ec.generate_private_key(ec.SECP256R1())
    from test_p4_release_lifecycle import _pem_and_id

    _, other_id = _pem_and_id(other)
    foreign_rows = []
    for row in foreign["native_export"]["bundle"]["observations"]:
        receipt = json.loads(base64.b64decode(row["receipt"]["payload"]))
        foreign_rows.append({**row, "receipt": _dsse(receipt, acceptance.RECEIPT_TYPE, other, other_id)})
    foreign["native_export"]["bundle"]["observations"] = foreign_rows
    _assert_rejected(_proof(client, asset, _rebind_native(foreign)), "RUNTIME_KEY_ID_MISMATCH")

    got = client.get(f"/api/a11oy/v1/release-lifecycle/assets/{asset}", headers=auth())
    assert states(got.json())["VERIFIED"] != "VERIFIED"


def test_runtime_signed_outer_envelope_required_in_production(client, monkeypatch):
    asset = "gp-" + uuid.uuid4().hex[:8]
    _ready_for_proof(client, asset)
    monkeypatch.setenv("A11OY_P4_PRODUCTION", "1")
    monkeypatch.setenv("A11OY_P4_GOVERNED_REVOCATIONS", "[]")
    inner = signed_live_export(tenant="tenant-a", wrap=False)
    _assert_rejected(_proof(client, asset, inner), "SIGNED_EXPORT_ENVELOPE_REQUIRED")
    wrapped = signed_live_export(tenant="tenant-a")
    tampered = dict(wrapped)
    tampered["signatures"] = [{"keyid": wrapped["signatures"][0]["keyid"], "sig": "AA=="}]
    rejected = _proof(client, asset, tampered)
    assert rejected.status_code == 409, rejected.text
    assert rejected.json()["reason"] in {"EXPORT_SIGNATURE_INVALID", "MALFORMED_EXPORT_SIGNATURE"}
    ok = _proof(client, asset, wrapped)
    assert ok.status_code == 200, ok.text


def test_tampered_response_or_readback_bytes_fail_closed(client):
    import base64

    asset = "gp-" + uuid.uuid4().hex[:8]
    _ready_for_proof(client, asset)
    response_tamper = unwrap_governed_export(signed_live_export(tenant="tenant-a"))
    row = dict(response_tamper["native_export"]["bundle"]["observations"][0])
    row["response_b64"] = base64.b64encode(b'{"ok":false}').decode()
    response_tamper["native_export"]["bundle"]["observations"][0] = row
    _assert_rejected(_proof(client, asset, _rebind_native(response_tamper)), "RESPONSE_HASH_MISMATCH")
    readback_tamper = unwrap_governed_export(signed_live_export(tenant="tenant-a"))
    row = dict(readback_tamper["native_export"]["bundle"]["observations"][0])
    row["readback_b64"] = base64.b64encode(b'{"ok":false}').decode()
    readback_tamper["native_export"]["bundle"]["observations"][0] = row
    _assert_rejected(_proof(client, asset, _rebind_native(readback_tamper)), "READBACK_HASH_MISMATCH")


def test_native_bundle_authority_flags_fail_closed(client):
    asset = "gp-" + uuid.uuid4().hex[:8]
    _ready_for_proof(client, asset)
    for field, value in (
        ("execution_authorized", True),
        ("publication_eligible", True),
        ("passive_probe_modified", True),
        ("storage_acknowledgment", False),
    ):
        inner = unwrap_governed_export(signed_live_export(tenant="tenant-a"))
        inner["native_export"] = dict(inner["native_export"], **{field: value})
        _assert_rejected(_proof(client, asset, _rebind_native(inner)), "NATIVE_EXPORT_CLAIMS_INVALID")


def test_production_boot_pin_revocation_freshness_and_infra_allowlist(client, monkeypatch):
    from datetime import datetime, timedelta, timezone
    from routers import p4_governed_proof as gp
    from test_p4_release_lifecycle import _dsse, _test_key, test_key_material

    asset = "gp-" + uuid.uuid4().hex[:8]
    _ready_for_proof(client, asset)
    export = signed_live_export(tenant="tenant-a")

    monkeypatch.setenv("A11OY_P4_PRODUCTION", "1")
    monkeypatch.setenv("A11OY_P4_GOVERNED_REVOCATIONS", "[]")
    monkeypatch.delenv("A11OY_P4_RUNTIME_BOOT_ID", raising=False)
    _assert_rejected(_proof(client, asset, export), "RUNTIME_BOOT_PIN_REQUIRED")
    monkeypatch.setenv("A11OY_P4_RUNTIME_BOOT_ID", "p4-test-boot")

    stale = (datetime.now(timezone.utc) - timedelta(hours=25)).isoformat().replace("+00:00", "Z")
    future = (datetime.now(timezone.utc) + timedelta(minutes=6)).isoformat().replace("+00:00", "Z")
    _assert_rejected(
        _proof(client, asset, signed_live_export(tenant="tenant-a", qualified_at=stale)),
        "QUALIFICATION_STALE",
    )
    _assert_rejected(
        _proof(client, asset, signed_live_export(tenant="tenant-a", qualified_at=future)),
        "QUALIFICATION_FROM_FUTURE",
    )
    _assert_rejected(
        _proof(
            client,
            asset,
            signed_live_export(
                tenant="tenant-a",
                infrastructure_target="salad:unapproved",
            ),
        ),
        "INFRASTRUCTURE_NOT_APPROVED",
    )

    inner = unwrap_governed_export(export)
    authorization = json.loads(__import__("base64").b64decode(inner["authorization"]["payload"]))
    _, approval_key_id = test_key_material()
    revocation = _dsse(
        {
            "schema": gp.REVOCATION_SCHEMA,
            "authorization_id": authorization["authorization_id"],
            "approval_key_id": approval_key_id,
            "revoked_at": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
            "reason_code": "OPERATOR_WITHDREW",
        },
        gp.REVOCATION_TYPE,
        _test_key(),
        approval_key_id,
    )
    monkeypatch.setenv("A11OY_P4_GOVERNED_REVOCATIONS", json.dumps([revocation]))
    _assert_rejected(_proof(client, asset, export), "AUTHORIZATION_REVOKED")
    monkeypatch.setenv("A11OY_P4_GOVERNED_REVOCATIONS", "[]")
    ok = _proof(
        client,
        asset,
        signed_live_export(
            tenant="tenant-a",
            infrastructure_target="tailscale:forever-home/100.113.110.60",
        ),
    )
    assert ok.status_code == 200, ok.text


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
    monkeypatch.setenv("A11OY_P4_TEST_MODE", "1")
    monkeypatch.delenv("A11OY_P4_PRODUCTION", raising=False)
    monkeypatch.setenv("A11OY_P4_GPU_PROBE_URL", "http://127.0.0.1:9/gpu")
    monkeypatch.setenv("A11OY_P4_GPU_AVAILABLE", "1")
    assert _run_gpu(client).status_code == 202
    monkeypatch.setenv("A11OY_P4_GPU_AVAILABLE", "0")
    assert _run_gpu(client).status_code == 503


def test_gpu_available_override_cannot_bypass_production_probe(client, monkeypatch):
    monkeypatch.setenv("A11OY_P4_PRODUCTION", "1")
    monkeypatch.setenv("A11OY_P4_GPU_AVAILABLE", "1")
    monkeypatch.delenv("A11OY_P4_GPU_PROBE_URL", raising=False)
    r = _run_gpu(client)
    assert r.status_code == 503 and r.json()["error"] == "GPU_UNAVAILABLE"
    srv = _serve_probe()
    try:
        _Probe.body, _Probe.status, _Probe.delay = b'{"gpu_available": true}', 200, 0
        monkeypatch.setenv("A11OY_P4_GPU_PROBE_URL", f"http://127.0.0.1:{srv.server_address[1]}/gpu")
        monkeypatch.setenv("A11OY_P4_GPU_AVAILABLE", "0")
        # Production drops loopback, so a local unsigned probe stays unavailable.
        assert _run_gpu(client).status_code == 503
    finally:
        srv.shutdown()


def test_gpu_probe_redirects_and_foreign_origins_fail_closed(client, monkeypatch):
    monkeypatch.delenv("A11OY_P4_GPU_AVAILABLE", raising=False)
    monkeypatch.setenv("A11OY_P4_PRODUCTION", "1")

    class Redirect(_Probe):
        def do_GET(self):
            self.send_response(302)
            self.send_header("Location", f"http://127.0.0.1:{target_port}/gpu")
            self.end_headers()

    target = _serve_probe()
    target_port = target.server_address[1]
    redirector = ThreadingHTTPServer(("127.0.0.1", 0), Redirect)
    threading.Thread(target=redirector.serve_forever, daemon=True).start()
    try:
        _Probe.body, _Probe.status, _Probe.delay = b'{"gpu_available": true}', 200, 0
        monkeypatch.setenv(
            "A11OY_P4_GPU_PROBE_URL", f"http://127.0.0.1:{redirector.server_address[1]}/gpu"
        )
        assert _run_gpu(client).status_code == 503
    finally:
        redirector.shutdown()
        target.shutdown()

    for url in (
        "http://example.com/gpu",
        "https://8.8.8.8/gpu",
        "http://192.168.1.10/gpu",
        "http://forever-home.evil.example/gpu",
        "http://other-node.tail0b9937.ts.net/gpu",
        "http://100.64.0.1/gpu",
    ):
        monkeypatch.setenv("A11OY_P4_GPU_PROBE_URL", url)
        assert _run_gpu(client).status_code == 503


def test_gpu_probe_origin_pin_and_runtime_override_fail_closed(client, monkeypatch):
    from routers.release_lifecycle import _probe_origin_allowed

    for url in (
        "http://127.0.0.1:9/gpu",
        "http://localhost:9/gpu",
        "http://forever-home/gpu",
        "http://forever-home.tail0b9937.ts.net/gpu",
        "http://100.113.110.60/gpu",
    ):
        assert _probe_origin_allowed(url) is True
    for url in (
        "http://other-node.tail0b9937.ts.net/gpu",
        "http://100.64.0.1/gpu",
        "http://100.113.110.61/gpu",
    ):
        assert _probe_origin_allowed(url) is False

    monkeypatch.delenv("A11OY_P4_GPU_PROBE_URL", raising=False)
    monkeypatch.setenv("A11OY_P4_GPU_AVAILABLE", "1")
    monkeypatch.delenv("A11OY_P4_PRODUCTION", raising=False)
    monkeypatch.delenv("PYTEST_CURRENT_TEST", raising=False)
    r = _run_gpu(client)
    assert r.status_code == 503 and r.json()["error"] == "GPU_UNAVAILABLE"
    monkeypatch.setenv("A11OY_P4_PRODUCTION", "0")
    r = _run_gpu(client)
    assert r.status_code == 503 and r.json()["error"] == "GPU_UNAVAILABLE"


def test_outbox_stale_batch_cannot_send_after_another_worker_reclaims(client):
    from routers.p4_outbox_dispatcher import dispatch_once

    _reset_outbox()
    for _ in range(2):
        assert create(client, "obx-" + uuid.uuid4().hex[:8], token="token-b").status_code == 201
    sent_a, sent_b = [], []

    def deliver_a(event):
        sent_a.append(event.event_id)
        if len(sent_a) == 1:
            with _pg() as conn:
                conn.execute(
                    "UPDATE p4_release.outbox SET lease_expires_at = clock_timestamp() - interval '1 second' "
                    "WHERE status = 'LEASED' AND lease_owner = 'worker-a' AND event_id <> %s",
                    (event.event_id,),
                )
            result = dispatch_once(DSN, "worker-b", lambda e: sent_b.append(e.event_id) or "b")
            assert result["dispatched"] == 1
        return "a"

    counts = dispatch_once(DSN, "worker-a", deliver_a)
    assert counts["dispatched"] == counts["lease_lost"] == 1
    assert len(sent_a) == len(sent_b) == 1
    assert set(sent_a).isdisjoint(sent_b)


def test_outbox_ambiguous_send_reuses_delivery_key(client):
    from routers.p4_outbox_dispatcher import dispatch_once

    _reset_outbox()
    asset = "obx-" + uuid.uuid4().hex[:8]
    assert create(client, asset, token="token-b").status_code == 201
    deliveries, applied = [], set()

    def sink(event):
        deliveries.append(event.delivery_key)
        applied.add(event.delivery_key)
        if len(deliveries) == 1:
            raise TimeoutError("fixture acknowledgement lost")
        return "ack"

    assert dispatch_once(DSN, "first", sink, backoff_seconds=0)["retried"] == 1
    assert dispatch_once(DSN, "second", sink)["dispatched"] == 1
    assert len(deliveries) == 2 and len(applied) == 1
    assert _outbox_rows(asset)[0][1:] == ("DISPATCHED", 2, 2)


def test_outbox_no_redirect_or_unacknowledged_accepted_success(client, monkeypatch):
    from routers.p4_outbox_dispatcher import dispatch_once, http_sink_from_env

    received = []

    class H(BaseHTTPRequestHandler):
        def do_POST(self):
            self.rfile.read(int(self.headers["Content-Length"]))
            received.append(self.path)
            if self.path == "/redirect":
                self.send_response(303)
                self.send_header("Location", "/landing")
            else:
                self.send_response(202)
            self.end_headers()

        def do_GET(self):
            received.append(self.path)
            self.send_response(200)
            self.end_headers()

        def log_message(self, *args):
            pass

    with ThreadingHTTPServer(("127.0.0.1", 0), H) as server:
        threading.Thread(target=server.serve_forever, daemon=True).start()
        try:
            for path in ("/redirect", "/unacknowledged"):
                _reset_outbox()
                asset = "obx-" + uuid.uuid4().hex[:8]
                assert create(client, asset, token="token-b").status_code == 201
                monkeypatch.setenv("A11OY_P4_OUTBOX_SINK_URL", f"http://127.0.0.1:{server.server_port}{path}")
                counts = dispatch_once(DSN, "worker-http", http_sink_from_env())
                assert counts["dispatched"] == 0 and counts["retried"] == 1
                assert _outbox_rows(asset)[0][1] == "PENDING"
        finally:
            server.shutdown()
    assert received == ["/redirect", "/unacknowledged"]


def test_outbox_cli_refuses_to_consume_retry_budget_without_sink(client, monkeypatch, capsys):
    from routers import p4_outbox_dispatcher as dispatcher

    _reset_outbox()
    asset = "obx-" + uuid.uuid4().hex[:8]
    assert create(client, asset, token="token-b").status_code == 201
    monkeypatch.delenv("A11OY_P4_OUTBOX_SINK_URL", raising=False)
    monkeypatch.setattr(sys, "argv", ["dispatcher", "--once"])
    assert dispatcher.main() == 2
    assert "OUTBOX_SINK_UNCONFIGURED" in capsys.readouterr().out
    assert _outbox_rows(asset)[0][1:] == ("PENDING", 0, 0)


def test_probe_rejects_truncated_prefix_and_ambiguous_json(monkeypatch):
    from routers.release_lifecycle import _probe_forever_home_gpu

    with _serve_probe() as srv:
        monkeypatch.setenv("A11OY_P4_GPU_PROBE_URL", f"http://127.0.0.1:{srv.server_port}/gpu")
        try:
            for body in (
                b'{"gpu_available":true}'.ljust(65536) + b'{"gpu_available":false}',
                b'{"gpu_available":false,"gpu_available":true}',
                b'{"gpu_available":true,"age":NaN}',
            ):
                _Probe.body = body
                assert not _probe_forever_home_gpu()
        finally:
            _Probe.body = b'{"gpu_available": true}'
            srv.shutdown()


@pytest.mark.parametrize("url", ["http://[", "http://localhost:invalid/gpu", "http://localhost:99999"])
def test_malformed_probe_url_stays_unavailable(monkeypatch, url):
    from routers.release_lifecycle import _probe_forever_home_gpu

    monkeypatch.setenv("A11OY_P4_GPU_PROBE_URL", url)
    assert not _probe_forever_home_gpu()


def test_outbox_crash_loop_stops_before_over_budget_delivery(client):
    from routers.p4_outbox_dispatcher import claim_batch, dispatch_once

    _reset_outbox()
    asset = "obx-" + uuid.uuid4().hex[:8]
    assert create(client, asset, token="token-b").status_code == 201
    with _pg() as conn:
        event, = claim_batch(conn, "crashed", 1, 5)
        conn.execute(
            "UPDATE p4_release.outbox SET lease_expires_at = clock_timestamp() - interval '1 second' "
            "WHERE event_id = %s", (event.event_id,)
        )
    sent = []
    counts = dispatch_once(DSN, "recovery", sent.append, max_attempts=1)
    assert not sent
    assert counts["dead_lettered"] == 1
    assert _outbox_rows(asset)[0][1] == "DEAD_LETTER"


@pytest.mark.parametrize(
    "ack",
    [
        {},
        {"unrelated": True},
        {"snapshot_confirmed": None},
        {"snapshot_confirmed": False},
        {"snapshot_confirmed": 0},
        {"snapshot_confirmed": 1},
        {"snapshot_confirmed": ""},
        {"snapshot_confirmed": "true"},
        [],
        None,
        True,
    ],
)
def test_native_bundle_requires_positive_storage_confirmation(client, ack):
    """A correctly signed export cannot substitute missing/truthy storage evidence."""
    asset = "gp-" + uuid.uuid4().hex[:8]
    _ready_for_proof(client, asset, gpu_required=False)
    inner = unwrap_governed_export(signed_live_export(tenant="tenant-a"))
    inner["native_export"]["storage_acknowledgment"] = ack
    _assert_rejected(_proof(client, asset, _rebind_native(inner)), "NATIVE_EXPORT_CLAIMS_INVALID")


def test_production_revocation_list_required_when_unset_or_unparseable(client, monkeypatch):
    asset = "gp-" + uuid.uuid4().hex[:8]
    _ready_for_proof(client, asset, gpu_required=False)
    export = signed_live_export(tenant="tenant-a")
    monkeypatch.setenv("A11OY_P4_PRODUCTION", "1")
    monkeypatch.delenv("A11OY_P4_GOVERNED_REVOCATIONS", raising=False)
    _assert_rejected(_proof(client, asset, export), "REVOCATION_LIST_REQUIRED")
    monkeypatch.setenv("A11OY_P4_GOVERNED_REVOCATIONS", "{not-json")
    _assert_rejected(_proof(client, asset, export), "REVOCATION_LIST_REQUIRED")
    monkeypatch.setenv("A11OY_P4_GOVERNED_REVOCATIONS", "[]")
    ok = _proof(client, asset, signed_live_export(tenant="tenant-a"))
    assert ok.status_code == 200, ok.text


def test_run_nonce_replay_across_assets_same_tenant_is_refused(client):
    nonce = "ab" * 32
    first = "gp-" + uuid.uuid4().hex[:8]
    second = "gp-" + uuid.uuid4().hex[:8]
    _ready_for_proof(client, first, gpu_required=False)
    _ready_for_proof(client, second, gpu_required=False)
    export = signed_live_export(tenant="tenant-a", nonce=nonce)
    ok = _proof(client, first, export)
    assert ok.status_code == 200, ok.text
    replay = signed_live_export(tenant="tenant-a", nonce=nonce)
    _assert_rejected(_proof(client, second, replay), "RUN_NONCE_REPLAY")
    same_asset = _proof(client, first, signed_live_export(tenant="tenant-a", nonce=nonce))
    _assert_rejected(same_asset, "RUN_NONCE_REPLAY")
    with _pg() as conn:
        rows = conn.execute(
            "SELECT asset_id FROM p4_release.governed_run_nonces WHERE tenant_id = %s AND run_nonce = %s",
            ("tenant-a", nonce),
        ).fetchall()
    assert rows == [(first,)]


def test_runtime_restated_completed_at_must_cover_receipts(client):
    from datetime import datetime, timedelta, timezone

    asset = "gp-" + uuid.uuid4().hex[:8]
    _ready_for_proof(client, asset, gpu_required=False)
    inner = unwrap_governed_export(signed_live_export(tenant="tenant-a"))
    receipt_done = inner["native_export"]["bundle"]["observations"][0]["receipt"]
    receipt_payload = unwrap_governed_export(receipt_done)
    earlier = (
        datetime.fromisoformat(receipt_payload["completed_at"][:-1] + "+00:00") - timedelta(seconds=30)
    ).isoformat().replace("+00:00", "Z")
    inner["completed_at"] = earlier
    _assert_rejected(_proof(client, asset, rewrap_governed_export(inner)), "COMPLETED_AT_MISMATCH")
    later = unwrap_governed_export(signed_live_export(tenant="tenant-a"))
    later["completed_at"] = (datetime.now(timezone.utc) + timedelta(minutes=2)).isoformat().replace("+00:00", "Z")
    _assert_rejected(_proof(client, asset, rewrap_governed_export(later)), "COMPLETED_AT_MISMATCH")


def test_gpu_production_drops_loopback_and_unsigned_body(client, monkeypatch):
    from routers.release_lifecycle import _probe_forever_home_gpu, _probe_origin_allowed

    monkeypatch.delenv("A11OY_P4_GPU_AVAILABLE", raising=False)
    monkeypatch.setenv("A11OY_P4_PRODUCTION", "1")
    assert _probe_origin_allowed("http://127.0.0.1:9/gpu") is False
    assert _probe_origin_allowed("http://localhost:9/gpu") is False
    assert _probe_origin_allowed("http://forever-home/gpu") is True
    srv = _serve_probe()
    try:
        _Probe.body, _Probe.status, _Probe.delay = b'{"gpu_available": true}', 200, 0
        monkeypatch.setenv("A11OY_P4_GPU_PROBE_URL", f"http://127.0.0.1:{srv.server_address[1]}/gpu")
        assert _probe_forever_home_gpu() is False
        assert _run_gpu(client).status_code == 503
        monkeypatch.setattr(
            "routers.release_lifecycle._probe_origin_allowed",
            lambda url: True,
        )
        assert _probe_forever_home_gpu() is False
    finally:
        srv.shutdown()
    monkeypatch.delenv("A11OY_P4_PRODUCTION", raising=False)
    assert _probe_origin_allowed("http://127.0.0.1:9/gpu") is True
