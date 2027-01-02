# SPDX-License-Identifier: Apache-2.0
# (c) 2026 Lutar, Stephen P. - SZL Holdings - ORCID 0009-0001-0110-4173
"""Release Admission & Evidence Factory vNext: P0-P5 engine scenarios.

Covers the five required release scenarios (two concurrent candidate
revisions, cancelled publishers, stale authorization, rolled-back runtime,
overlapping deploys), P0 operator lifecycle and the backend status contract.
No network, no GitHub writes. Uses explicit checks, not bare asserts in the
controller, so the suite means the same under python -O.
"""
from __future__ import annotations

import base64
import hashlib
import json
import os
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import a11oy_release_admission as ra  # noqa: E402
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey  # noqa: E402
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat  # noqa: E402

FIXTURE = ROOT / "tests" / "fixtures" / "release_admission" / "status.json"
T0 = datetime(2026, 12, 26, 17, 0, 0, tzinfo=timezone.utc)
CHECKS = ["Release admission engine (normal and -O)", "Workflow merge_group and queue contract",
          "Merge group on real target base"]


def sha(tag: str) -> str:
    return hashlib.sha1(tag.encode()).hexdigest()


def key(seed: int) -> tuple[Ed25519PrivateKey, str]:
    priv = Ed25519PrivateKey.from_private_bytes(bytes([seed]) * 32)
    pub = priv.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw)
    return priv, base64.b64encode(pub).decode()


def sign(priv: Ed25519PrivateKey, action: dict) -> str:
    return base64.b64encode(priv.sign(ra.canonical(action))).decode()


def registry(now: datetime = T0) -> tuple[ra.OperatorRegistry, Ed25519PrivateKey]:
    priv, pub = key(1)
    reg = ra.OperatorRegistry()
    reg.register("op-stephen", "k1", pub, expires_at=ra.iso(now + timedelta(days=30)),
                 not_before=ra.iso(now - timedelta(days=1)))
    return reg, priv


def op_for(priv, cid: str, key_id: str = "k1", operator_id: str = "op-stephen") -> dict:
    return {"operator_id": operator_id, "key_id": key_id,
            "signature_b64": sign(priv, {"action": "promote", "candidate_id": cid})}


def auth_for(c: dict, *, base: str | None = None, expires: datetime | None = None) -> dict:
    return {"target_base_sha": base or c["target_base_sha"], "candidate_head_sha": c["candidate_head_sha"],
            "authorization_expires_at": ra.iso(expires or (T0 + timedelta(hours=2)))}


def record(ledger: ra.ReleaseLedger, tag: str, base: str, prs=(1,), now=T0) -> dict:
    return ledger.record_candidate(repo="szl-holdings/a11oy", target_base_sha=base, candidate_head_sha=sha("head-" + tag),
                                   merge_group_sha=sha("mg-" + tag), batched_prs=list(prs),
                                   artifact_digests={"image": "sha256:" + hashlib.sha256(tag.encode()).hexdigest()},
                                   now=now)


def ready(ledger, tag, base, prs=(1,), now=T0):
    c = record(ledger, tag, base, prs, now)
    ledger.mark_tested(c["candidate_id"], passed=True, now=now)
    ledger.record_publisher(c["candidate_id"], conclusion="success", artifact_digests=c["artifact_digests"], run_id=tag, now=now)
    return c


def promote(ledger, c, reg, priv, *, served, now=T0, base=None):
    return ledger.begin_promotion(c["candidate_id"], operator=op_for(priv, c["candidate_id"]), registry=reg,
                                  authorization=auth_for(c, base=base), current_target_sha=base or c["target_base_sha"],
                                  served_runtime_sha=served, now=now)


def verify(ledger, c, now=T0):
    mg = c["merge_group_sha"]
    rcpt = ra.make_execution_receipt(candidate_sha=mg, runtime_sha=mg, observed_at=ra.iso(now))
    return ledger.verify_barrier(c["candidate_id"], source_head_sha=mg, served_runtime_sha=mg,
                                 execution_receipt=rcpt, now=now)


def refused(reason: str, fn, *a, **kw) -> ra.Refused:
    with pytest.raises(ra.Refused) as ei:
        fn(*a, **kw)
    if ei.value.reason != reason:
        raise AssertionError(f"expected {reason}, got {ei.value.reason} ({ei.value.detail})")
    return ei.value


# ---------------------------------------------------------------- P1 batching
def _pr(n, *, author="dev-a", reviewer="reviewer-b", approved_on=None, checks_on=None, conclusion="success", drop=None):
    head = sha(f"pr{n}")
    checks = {c: {"conclusion": conclusion, "head_sha": checks_on or head} for c in CHECKS if c != drop}
    return {"number": n, "head_sha": head, "author": author,
            "approvals": [{"reviewer": reviewer, "state": "APPROVED", "commit_id": approved_on or head}],
            "checks": checks}


def test_batch_admits_only_independently_approved_exact_head_green_prs():
    prs = [
        _pr(1),
        _pr(2, reviewer="dev-a", author="dev-a"),                 # self approval
        _pr(3, approved_on=sha("old-head")),                     # approval on stale head
        _pr(4, checks_on=sha("other")),                          # checks on another head
        _pr(5, conclusion="failure"),                            # red check
        _pr(6, drop=CHECKS[1]),                                  # missing per-workflow check
        _pr(7),
    ]
    plan = ra.plan_batch(prs, CHECKS, max_batch=5)
    assert [b["number"] for b in plan["batched"]] == [1, 7]
    reasons = {r["number"]: r["reasons"] for r in plan["rejected"]}
    assert reasons[2] == ["APPROVAL_NOT_INDEPENDENT"]
    assert reasons[3] == ["APPROVAL_NOT_ON_EXACT_HEAD"]
    assert reasons[4] == ["REQUIRED_CHECK_NOT_ON_EXACT_HEAD"]
    assert reasons[5] == ["REQUIRED_CHECK_NOT_GREEN"]
    assert reasons[6] == ["REQUIRED_CHECK_MISSING"]
    # per-workflow checks are retained individually, never folded into one verdict
    assert set(plan["batched"][0]["checks"]) == set(CHECKS)
    rej6 = next(r for r in plan["rejected"] if r["number"] == 6)
    assert rej6["checks"][CHECKS[1]]["state"] == "MISSING" and rej6["checks"][CHECKS[0]]["state"] == "SUCCESS"


def test_batch_respects_max_batch_and_defers_rest():
    plan = ra.plan_batch([_pr(n) for n in range(1, 8)], CHECKS, max_batch=3)
    assert [b["number"] for b in plan["batched"]] == [1, 2, 3]
    assert [b["number"] for b in plan["deferred"]] == [4, 5, 6, 7]


def test_merge_group_must_be_built_on_live_target_base_with_per_check_results():
    base, head = sha("main-1"), sha("mg-1")
    green = {c: {"conclusion": "success", "head_sha": head} for c in CHECKS}
    ok = ra.evaluate_merge_group({"base_sha": base, "head_sha": head, "checks": green},
                                 current_target_sha=base, required_checks=CHECKS)
    assert ok["checks"] == {c: "SUCCESS" for c in CHECKS}
    refused("MERGE_GROUP_BASE_STALE", ra.evaluate_merge_group, {"base_sha": sha("main-0"), "head_sha": head, "checks": green},
            current_target_sha=base, required_checks=CHECKS)
    mixed = dict(green)
    mixed[CHECKS[2]] = {"conclusion": "failure", "head_sha": head}
    err = refused("MERGE_GROUP_CHECKS_NOT_GREEN", ra.evaluate_merge_group, {"base_sha": base, "head_sha": head, "checks": mixed},
                  current_target_sha=base, required_checks=CHECKS)
    assert err.checks == {CHECKS[0]: "SUCCESS", CHECKS[1]: "SUCCESS", CHECKS[2]: "FAILURE"}


# ------------------------------------------- 1. two concurrent candidate revisions
def test_two_concurrent_candidates_newer_supersedes_older_not_failed():
    reg, priv = registry()
    led = ra.ReleaseLedger()
    base = sha("main-1")
    a = record(led, "A", base, prs=(1,))
    b = record(led, "B", base, prs=(1, 2), now=T0 + timedelta(minutes=1))
    assert a["state"] == ra.SUPERSEDED and a["superseded_by"] == b["candidate_id"]
    assert a["state"] != ra.FAILED
    assert [e["event"] for e in led.events if e["candidate_id"] == a["candidate_id"]] == ["RECORDED", "SUPERSEDED"]
    refused("CANDIDATE_SUPERSEDED", led.mark_tested, a["candidate_id"], passed=True)
    refused("CANDIDATE_SUPERSEDED", promote, led, a, reg, priv, served=None)
    led.mark_tested(b["candidate_id"], passed=True)
    led.record_publisher(b["candidate_id"], conclusion="success", artifact_digests=b["artifact_digests"])
    promote(led, b, reg, priv, served=None)
    # a third revision arrives while B is deploying: it cannot double-promote
    c = ready(led, "C", base, prs=(3,), now=T0 + timedelta(minutes=2))
    refused("OVERLAPPING_DEPLOY_BLOCKED", promote, led, c, reg, priv, served=None)
    assert b["state"] == ra.PROMOTING  # promoting candidates are never superseded
    verify(led, b)
    assert b["state"] == ra.VERIFIED and led.active_promotion is None


def test_candidate_record_is_immutable_and_idempotent():
    led = ra.ReleaseLedger()
    a = record(led, "A", sha("main-1"))
    again = record(led, "A", sha("main-1"))
    assert again is a and len(led.candidates) == 1
    a["candidate_head_sha"] = sha("tampered")
    refused("CANDIDATE_IMMUTABLE", led.mark_tested, a["candidate_id"], passed=True)


def test_ledger_round_trips_through_json():
    reg, priv = registry()
    led = ra.ReleaseLedger()
    c = ready(led, "A", sha("main-1"))
    promote(led, c, reg, priv, served=None)
    led2 = ra.ReleaseLedger(json.loads(json.dumps(led.to_doc())))
    assert led2.active_promotion == c["candidate_id"]
    verify(led2, led2.candidates[c["candidate_id"]])
    assert led2.last_verified == c["candidate_id"]


# --------------------------------------------------------- 2. cancelled publishers
def test_cancelled_publisher_is_cancelled_not_failed_and_holds_barrier():
    reg, priv = registry()
    led = ra.ReleaseLedger()
    c = record(led, "A", sha("main-1"))
    led.mark_tested(c["candidate_id"], passed=True)
    refused("PUBLISHER_PROOF_MISSING", promote, led, c, reg, priv, served=None)
    led.record_publisher(c["candidate_id"], conclusion="cancelled", artifact_digests={}, run_id=42)
    refused("PUBLISHER_CANCELLED", promote, led, c, reg, priv, served=None)
    assert c["state"] == ra.PASSED and led.active_promotion is None
    assert any(e["event"] == "PUBLISHER_CANCELLED" for e in led.events)
    assert not any(e["event"] in ("FAILED", "PUBLISHER_FAILURE") for e in led.events)
    led.record_publisher(c["candidate_id"], conclusion="failure", artifact_digests={}, run_id=43)
    refused("PUBLISHER_FAILED", promote, led, c, reg, priv, served=None)
    led.record_publisher(c["candidate_id"], conclusion="success", artifact_digests={"image": "sha256:wrong"}, run_id=44)
    refused("ARTIFACT_DIGEST_MISMATCH", promote, led, c, reg, priv, served=None)
    led.record_publisher(c["candidate_id"], conclusion="success", artifact_digests=c["artifact_digests"], run_id=45)
    promote(led, c, reg, priv, served=None)
    assert c["state"] == ra.PROMOTING


def test_cancelled_test_run_and_cancelled_deploy_are_distinct_from_failed():
    reg, priv = registry()
    led = ra.ReleaseLedger()
    a = record(led, "A", sha("main-1"))
    led.mark_tested(a["candidate_id"], passed=False, cancelled=True)
    assert a["state"] == ra.CANCELLED
    b = ready(led, "B", sha("main-1"), prs=(2,))
    promote(led, b, reg, priv, served=None)
    led.abort_promotion(b["candidate_id"], cancelled=True)
    assert b["state"] == ra.CANCELLED and led.active_promotion is None
    c = ready(led, "C", sha("main-1"), prs=(3,))
    promote(led, c, reg, priv, served=None)
    led.abort_promotion(c["candidate_id"], cancelled=False)
    assert c["state"] == ra.FAILED
    refused("CANDIDATE_IMMUTABLE", led.abort_promotion, c["candidate_id"], cancelled=True)


# ----------------------------------------------------------- 3. stale authorization
def test_stale_authorization_expired_or_drifted_fails_closed():
    base, head = sha("main-1"), sha("head-A")
    fresh = {"target_base_sha": base, "candidate_head_sha": head,
             "authorization_expires_at": ra.iso(T0 + timedelta(minutes=10))}
    assert ra.revalidate_authorization(fresh, current_target_sha=base, candidate_head_sha=head, now=T0)["state"] == "FRESH"
    e = refused("STALE_AUTHORIZATION", ra.revalidate_authorization, fresh, current_target_sha=base,
                candidate_head_sha=head, now=T0 + timedelta(minutes=10))
    assert e.detail.startswith("EXPIRED")
    assert refused("STALE_AUTHORIZATION", ra.revalidate_authorization, fresh, current_target_sha=sha("main-2"),
                   candidate_head_sha=head, now=T0).detail == "BASE_DRIFT"
    assert refused("STALE_AUTHORIZATION", ra.revalidate_authorization, fresh, current_target_sha=base,
                   candidate_head_sha=sha("head-B"), now=T0).detail == "HEAD_DRIFT"
    no_ttl = {k: v for k, v in fresh.items() if k != "authorization_expires_at"}
    assert refused("STALE_AUTHORIZATION", ra.revalidate_authorization, no_ttl, current_target_sha=base,
                   candidate_head_sha=head, now=T0).detail == "NO_EXPIRY"


def test_promotion_with_stale_authorization_is_refused():
    reg, priv = registry()
    led = ra.ReleaseLedger()
    c = ready(led, "A", sha("main-1"))
    late = T0 + timedelta(hours=3)
    refused("STALE_AUTHORIZATION", led.begin_promotion, c["candidate_id"], operator=op_for(priv, c["candidate_id"]),
            registry=reg, authorization=auth_for(c), current_target_sha=c["target_base_sha"], served_runtime_sha=None, now=late)
    refused("STALE_AUTHORIZATION", led.begin_promotion, c["candidate_id"], operator=op_for(priv, c["candidate_id"]),
            registry=reg, authorization=auth_for(c), current_target_sha=sha("main-moved"), served_runtime_sha=None, now=T0)
    assert c["state"] == ra.PASSED and led.active_promotion is None


def test_revalidate_cli_exit_codes(tmp_path, capsys):
    base, head = sha("main-1"), sha("head-A")
    p = tmp_path / "auth.json"
    p.write_text(json.dumps({"target_base_sha": base, "candidate_head_sha": head,
                             "authorization_expires_at": "2000-01-01T00:00:00Z"}))
    rc = ra.main(["revalidate", "--authorization", str(p), "--target-base-sha", base, "--candidate-head-sha", head])
    out = json.loads(capsys.readouterr().out)
    assert rc == 3 and out["reason"] == "STALE_AUTHORIZATION"


# --------------------------------------------------------- 4. rolled-back runtime
def test_rolled_back_runtime_blocks_next_promotion():
    reg, priv = registry()
    led = ra.ReleaseLedger()
    base = sha("main-1")
    a = ready(led, "A", base)
    promote(led, a, reg, priv, served=None)
    verify(led, a)
    b = ready(led, "B", a["merge_group_sha"], prs=(2,))
    promote(led, b, reg, priv, served=a["merge_group_sha"], base=a["merge_group_sha"])
    verify(led, b)
    c = ready(led, "C", b["merge_group_sha"], prs=(3,))
    # runtime silently rolled back to A
    refused("RUNTIME_ROLLBACK_DETECTED", promote, led, c, reg, priv, served=a["merge_group_sha"], base=b["merge_group_sha"])
    # runtime serving something unknown is a parity mismatch, also refused
    refused("RUNTIME_PARITY_MISMATCH", promote, led, c, reg, priv, served=sha("unknown"), base=b["merge_group_sha"])
    assert c["state"] == ra.PASSED and led.active_promotion is None
    promote(led, c, reg, priv, served=b["merge_group_sha"], base=b["merge_group_sha"])


def test_barrier_needs_source_runtime_parity_and_fresh_bound_execution_proof():
    reg, priv = registry()
    led = ra.ReleaseLedger()
    base = sha("main-1")
    c = ready(led, "A", base)
    promote(led, c, reg, priv, served=None)
    mg = c["merge_group_sha"]
    good = ra.make_execution_receipt(candidate_sha=mg, runtime_sha=mg, observed_at=ra.iso(T0))
    cid = c["candidate_id"]
    refused("SOURCE_PARITY_MISMATCH", led.verify_barrier, cid, source_head_sha=base, served_runtime_sha=mg, execution_receipt=good, now=T0)
    refused("RUNTIME_ROLLBACK_DETECTED", led.verify_barrier, cid, source_head_sha=mg, served_runtime_sha=base, execution_receipt=good, now=T0)
    refused("RUNTIME_PARITY_MISMATCH", led.verify_barrier, cid, source_head_sha=mg, served_runtime_sha=sha("x"), execution_receipt=good, now=T0)
    refused("EXECUTION_PROOF_MISSING", led.verify_barrier, cid, source_head_sha=mg, served_runtime_sha=mg, execution_receipt=None, now=T0)
    refused("EXECUTION_PROOF_STALE", led.verify_barrier, cid, source_head_sha=mg, served_runtime_sha=mg, execution_receipt=good,
            now=T0 + timedelta(hours=2))
    other = ra.make_execution_receipt(candidate_sha=sha("other"), runtime_sha=mg, observed_at=ra.iso(T0))
    refused("EXECUTION_PROOF_MISMATCH", led.verify_barrier, cid, source_head_sha=mg, served_runtime_sha=mg, execution_receipt=other, now=T0)
    forged = dict(good, observed_at=ra.iso(T0 + timedelta(seconds=1)))
    refused("EXECUTION_PROOF_MISMATCH", led.verify_barrier, cid, source_head_sha=mg, served_runtime_sha=mg, execution_receipt=forged, now=T0)
    assert c["state"] == ra.PROMOTING and led.active_promotion == cid
    led.verify_barrier(cid, source_head_sha=mg, served_runtime_sha=mg, execution_receipt=good, now=T0)
    assert c["state"] == ra.VERIFIED and c["execution_proof"]["digest"] == good["digest"]


# ------------------------------------------------------------ 5. overlapping deploys
def test_overlapping_deploy_is_blocked_until_parity_and_proof():
    reg, priv = registry()
    led = ra.ReleaseLedger()
    base = sha("main-1")
    a = ready(led, "A", base, prs=(1,))
    promote(led, a, reg, priv, served=None)
    b = ready(led, "B", base, prs=(2,))
    refused("OVERLAPPING_DEPLOY_BLOCKED", promote, led, b, reg, priv, served=None)
    # re-entering the same promotion is also not a second deploy
    assert led.active_promotion == a["candidate_id"]
    verify(led, a)
    promote(led, b, reg, priv, served=a["merge_group_sha"])
    assert b["state"] == ra.PROMOTING


# ------------------------------------------------------------- 6. P0 operator lifecycle
def test_operator_unknown_revoked_expired_refused_and_rotation_works():
    reg, priv = registry()
    led = ra.ReleaseLedger()
    c = ready(led, "A", sha("main-1"))
    cid = c["candidate_id"]
    action = {"action": "promote", "candidate_id": cid}
    refused("OPERATOR_UNVERIFIED", reg.verify_action, "op-ghost", "k1", action, sign(priv, action), now=T0)
    refused("OPERATOR_UNVERIFIED", reg.verify_action, "op-stephen", "k9", action, sign(priv, action), now=T0)
    wrong, _ = key(9)
    refused("OPERATOR_UNVERIFIED", reg.verify_action, "op-stephen", "k1", action, sign(wrong, action), now=T0)
    refused("OPERATOR_UNVERIFIED", reg.verify_action, "op-stephen", "k1", {"action": "promote", "candidate_id": "x"},
            sign(priv, action), now=T0)
    refused("OPERATOR_EXPIRED", reg.verify_action, "op-stephen", "k1", action, sign(priv, action), now=T0 + timedelta(days=31))
    # rotation with grace: old key valid until grace, new key valid from cutover
    new_priv, new_pub = key(2)
    reg.rotate("op-stephen", "k2", new_pub, cutover_at=ra.iso(T0), grace_until=ra.iso(T0 + timedelta(hours=1)), now=T0)
    assert reg.verify_action("op-stephen", "k1", action, sign(priv, action), now=T0 + timedelta(minutes=30))["key_id"] == "k1"
    assert reg.verify_action("op-stephen", "k2", action, sign(new_priv, action), now=T0 + timedelta(minutes=30))["key_id"] == "k2"
    refused("OPERATOR_EXPIRED", reg.verify_action, "op-stephen", "k1", action, sign(priv, action), now=T0 + timedelta(hours=2))
    refused("OPERATOR_UNVERIFIED", reg.verify_action, "op-stephen", "k2", action, sign(priv, action), now=T0)
    # admission uses the same lifecycle
    led.begin_promotion(cid, operator={"operator_id": "op-stephen", "key_id": "k2", "signature_b64": sign(new_priv, action)},
                        registry=reg, authorization=auth_for(c), current_target_sha=c["target_base_sha"],
                        served_runtime_sha=None, now=T0 + timedelta(minutes=5))
    reg.revoke("op-stephen", key_id="k2")
    refused("OPERATOR_REVOKED", reg.verify_action, "op-stephen", "k2", action, sign(new_priv, action), now=T0)
    reg.revoke("op-stephen", reason="test")
    refused("OPERATOR_REVOKED", reg.verify_action, "op-stephen", "k1", action, sign(priv, action), now=T0)


def test_empty_registry_refuses_every_promotion():
    led = ra.ReleaseLedger()
    c = ready(led, "A", sha("main-1"))
    priv, _ = key(1)
    refused("OPERATOR_UNVERIFIED", led.begin_promotion, c["candidate_id"], operator=op_for(priv, c["candidate_id"]),
            registry=ra.OperatorRegistry(), authorization=auth_for(c), current_target_sha=c["target_base_sha"],
            served_runtime_sha=None, now=T0)


def test_refusal_reasons_are_a_closed_set():
    with pytest.raises(ValueError):
        ra.Refused("SOMETHING_NEW")


# ------------------------------------------------------- status contract (front/back)
def demo_status() -> dict:
    reg, priv = registry()
    led = ra.ReleaseLedger()
    base = sha("main-1")
    a = record(led, "A", base, prs=(1,))
    b = ready(led, "B", base, prs=(1, 2))
    promote(led, b, reg, priv, served=None)
    verify(led, b)
    c = record(led, "C", b["merge_group_sha"], prs=(3,))
    led.mark_tested(c["candidate_id"], passed=True, now=T0)
    led.record_publisher(c["candidate_id"], conclusion="cancelled", artifact_digests={}, run_id=7, now=T0)
    _ = a
    cfg = ra.load_config(ROOT)
    return ra.build_status(config=cfg, ledger_doc=led.to_doc(), registry_doc=reg.to_doc(), lint_problems=[], now=T0)


def test_status_contract_matches_frontend_fixture():
    body = json.loads(json.dumps(demo_status()))  # wire form, as the console receives it
    if os.environ.get("RA_WRITE_FIXTURE") == "1":
        FIXTURE.parent.mkdir(parents=True, exist_ok=True)
        FIXTURE.write_text(json.dumps(body, indent=2, sort_keys=True) + "\n")
    fixture = json.loads(FIXTURE.read_text())
    assert body == fixture, "backend status drifted from the console fixture; regenerate with RA_WRITE_FIXTURE=1 and review"
    assert [g["id"] for g in body["gates"]] == ["P0", "P1", "P2", "P3", "P4", "P5", "P6"]
    assert {g["label"] for g in body["gates"]} <= set(ra.GATE_LABELS)
    states = {c["candidate_id"]: c["state"] for c in body["barrier"]["candidates"]}
    assert sorted(states.values()) == sorted([ra.SUPERSEDED, ra.VERIFIED, ra.PASSED])
    gates = {g["id"]: g["label"] for g in body["gates"]}
    assert gates["P4"] == "HOLD" and gates["P6"] == "HOLD" and gates["P0"] == "READY"


def test_status_without_evidence_is_not_run_never_live():
    body = ra.build_status(config={}, ledger_doc=None, registry_doc=None, lint_problems=None, now=T0)
    labels = {g["id"]: g["label"] for g in body["gates"]}
    assert labels == {"P0": "NOT_RUN", "P1": "NOT_RUN", "P2": "NOT_RUN", "P3": "NOT_RUN", "P4": "NOT_RUN",
                      "P5": "NOT_RUN", "P6": "HOLD"}
    text = json.dumps(body)
    assert "LIVE" not in text.replace("OBSERVED_LEDGER", "") and "MEASURED" not in text
    assert body["evidence_label"] == "NOT_RUN"


def test_http_route_and_page_are_read_only(tmp_path):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    ledger = tmp_path / "ledger.json"
    app = FastAPI()
    info = ra.register(app, root=ROOT, ledger_path_fn=lambda: str(ledger), registry_path_fn=lambda: None)
    client = TestClient(app)
    r = client.get(info["route"])
    assert r.status_code == 200 and r.headers["cache-control"] == "no-store"
    assert r.json()["evidence_label"] == "NOT_RUN"
    ledger.write_text(json.dumps(ra.ReleaseLedger().to_doc()))
    assert client.get(info["route"]).json()["schema"] == ra.SCHEMA
    assert client.post(info["route"]).status_code == 405
    p = client.get(info["page"])
    assert p.status_code == 200 and "SZLReleaseAdmission" in p.text and ra.ROUTE in p.text


def _p1_reader(root):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    app = FastAPI()
    info = ra.register(app, root=root, ledger_path_fn=lambda: None, registry_path_fn=lambda: None)
    client = TestClient(app)

    def read():
        r = client.get(info["route"])
        assert r.status_code == 200 and r.headers["cache-control"] == "no-store"
        data = r.json()
        labels = {g["id"]: g["label"] for g in data["gates"]}
        assert labels.pop("P6") == "HOLD"
        p1 = labels.pop("P1")
        assert set(labels.values()) == {"NOT_RUN"} and data["evidence_label"] == "NOT_RUN"
        return p1, data["workflow_lint"]

    return read


def _p1_fixture(root, *, broken=False, extra=False):
    # Only local Git objects. Use the actual CI files, with one deliberate
    # contract violation when exercising BLOCKED.
    import subprocess

    cfg = ra.load_config(ROOT)
    (root / "config").mkdir()
    (root / "config/release-admission.v1.json").write_text(json.dumps(cfg))
    wf = root / ".github/workflows"
    wf.mkdir(parents=True)
    for name in cfg["required_workflows"]:
        data = (ROOT / ".github/workflows" / name).read_bytes()
        if broken and name == "ci.yml":
            data = data.replace(b"types: [checks_requested]", b"types: [other]")
        (wf / name).write_bytes(data)
    if extra:
        (wf / "also.yml").write_text("on: workflow_dispatch\njobs: {run: {environment: production, "
                                     "concurrency: {group: test, queue: max}, steps: [{run: true}]}}\n")
    for args in (["init", "-q"], ["add", "--", "config", ".github"],
                 ["-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid",
                  "commit", "-qm", "Local test evidence"]):
        subprocess.run(["git", *args], cwd=root, check=True)
    return wf


def test_p1_only_for_exact_workflow_inputs(tmp_path, monkeypatch):
    monkeypatch.delenv("SZL_GIT_SHA", raising=False)
    monkeypatch.delenv("A11OY_GIT_SHA", raising=False)
    wf = _p1_fixture(tmp_path)
    read = _p1_reader(tmp_path)
    assert read() == ("READY", [])
    assert read() == ("READY", [])
    original = (wf / "ci.yml").read_bytes()
    (wf / "ci.yml").write_bytes(original + b"# changed after initial status\n")
    assert read() == ("NOT_RUN", None)
    (wf / "ci.yml").write_bytes(original)
    (wf / "extra.yml").write_bytes(original)
    assert read() == ("NOT_RUN", None)


@pytest.mark.parametrize("broken,extra", [(True, False), (False, True)])
def test_p1_rejects_real_contract_faults(tmp_path, monkeypatch, broken, extra):
    monkeypatch.delenv("SZL_GIT_SHA", raising=False)
    monkeypatch.delenv("A11OY_GIT_SHA", raising=False)
    _p1_fixture(tmp_path, broken=broken, extra=extra)
    label, problems = _p1_reader(tmp_path)()
    assert label == "BLOCKED" and problems


def test_p1_missing_workflow_sources_or_wrong_revision(tmp_path, monkeypatch):
    assert _p1_reader(tmp_path)() == ("NOT_RUN", None)
    wf = _p1_fixture(tmp_path)
    monkeypatch.setenv("SZL_GIT_SHA", "0" * 40)
    assert _p1_reader(tmp_path)() == ("NOT_RUN", None)
    monkeypatch.delenv("SZL_GIT_SHA")
    (wf / "ci.yml").rename(tmp_path / "ci.yml")
    assert _p1_reader(tmp_path)() == ("NOT_RUN", None)
    (wf / "ci.yml").symlink_to(tmp_path / "ci.yml")
    assert _p1_reader(tmp_path)() == ("NOT_RUN", None)


@pytest.mark.parametrize("bad", [
    "", "{}", "[]", "{", '{"schema":"invalid","schema":"szl.release-admission.config.v1"}',
    {"required_workflows": []}, {"required_checks": []}, {"required_checks": ["a", "a"]},
    {"required_workflows": ["../ci.yml"]}, {"delayed_authorization_workflows": "ci.yml"},
    {"required_checks": [" "]}, {"required_checks": [False]}, {"max_batch": False},
    {"native_merge_queue": {}}, {"schema": "unsupported"},
])
def test_p1_invalid_config_is_never_success_or_a_server_error(tmp_path, bad):
    (tmp_path / "config").mkdir()
    raw = bad if isinstance(bad, str) else json.dumps({**ra.load_config(ROOT), **bad})
    (tmp_path / "config/release-admission.v1.json").write_text(raw)
    label, problems = _p1_reader(tmp_path)()
    assert label == "BLOCKED" and problems == ["INVALID_WORKFLOW_CONFIGURATION"]


def test_p1_requires_the_declared_check_names(tmp_path, monkeypatch):
    monkeypatch.delenv("SZL_GIT_SHA", raising=False)
    monkeypatch.delenv("A11OY_GIT_SHA", raising=False)
    _p1_fixture(tmp_path)
    cfg = ra.load_config(tmp_path)
    cfg["required_checks"][0] = "Wrong job name"
    inputs = [(ra._P1_CONFIG, json.dumps(cfg).encode())]
    inputs.extend((p.relative_to(tmp_path).as_posix(), p.read_bytes())
                  for p in (tmp_path / ".github/workflows").glob("*.yml"))
    assert ra._p1_lint(tuple(inputs)) == ["WORKFLOW_CHECKS_MISMATCH"]


def test_p1_incomplete_checkout_cannot_hide_delayed_authorization(tmp_path, monkeypatch):
    monkeypatch.delenv("SZL_GIT_SHA", raising=False)
    monkeypatch.delenv("A11OY_GIT_SHA", raising=False)
    wf = _p1_fixture(tmp_path, extra=True)
    (wf / "also.yml").rename(tmp_path / "omitted.yml")
    assert _p1_reader(tmp_path)() == ("NOT_RUN", None)
