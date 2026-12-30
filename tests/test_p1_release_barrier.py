# SPDX-License-Identifier: Apache-2.0
"""P1 release barrier and release train tests.

Covers the five required failure/concurrency scenarios:
  1. two concurrent candidate revisions (superseded vs failed separation)
  2. cancelled publishers
  3. stale authorization (expiry / revalidation)
  4. rolled-back runtime (source + runtime parity break)
  5. overlapping deploys
plus immutability, ledger integrity, merge-group admission and the
concurrency (queue: max) audit. All execution proofs here are test fixtures;
none is production evidence.
"""
from __future__ import annotations

import datetime as dt
import json
import multiprocessing as mp
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from release_barrier import ReleaseBarrier, BarrierError  # noqa: E402
from release_barrier import github_hook  # noqa: E402
from release_barrier.concurrency_audit import audit_workflows  # noqa: E402
from release_barrier.train import REQUIRED_CHECKS, evaluate_merge_group, evaluate_pr  # noqa: E402

T0 = dt.datetime(2026, 12, 26, 17, 0, tzinfo=dt.timezone.utc)
BASE = "b" * 40
SHA_A = "a" * 40
SHA_B = "c" * 40
SHA_C = "d" * 40
OLD = "e" * 40


def dg(ch: str) -> str:
    return "sha256:" + ch * 64


class Clock:
    def __init__(self) -> None:
        self.now = T0

    def __call__(self) -> dt.datetime:
        return self.now

    def advance(self, **kw) -> None:
        self.now += dt.timedelta(**kw)


def auth(cid: str, sha: str, bundle: str, clock: Clock, *, minutes: int = 30, nonce: str | None = None, **extra):
    a = {
        "authorization_id": f"auth-{cid}-{nonce or 'n1'}",
        "candidate_id": cid,
        "commit_sha": sha,
        "bundle_digest": bundle,
        "expires_at": (clock.now + dt.timedelta(minutes=minutes)).isoformat(),
        "nonce": nonce or f"nonce-{cid}",
        "tenant": "szl",
    }
    a.update(extra)
    return a


def proof(sha: str, bundle: str, **extra):
    p = {"verified": True, "commit_sha": sha, "bundle_digest": bundle, "tenant": "szl",
         "proof_digest": dg("f")}
    p.update(extra)
    return p


class BarrierCase(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.clock = Clock()
        self.bar = ReleaseBarrier(self.tmp.name, expected_tenant="szl", clock=self.clock)

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def record(self, cid, sha, ch):
        return self.bar.record_candidate(cid, sha, {"bundle": dg(ch)}, target_base_sha=BASE)

    def promote(self, cid, sha, ch, run="run-1", **kw):
        started = self.bar.begin_promotion(cid, publisher_run_id=run, authorization=auth(cid, sha, dg(ch), self.clock, **kw))
        return self.bar.finish_promotion(cid, fence_token=started["fence_token"], deployed_commit_sha=sha,
                                         deployed_bundle_digest=dg(ch))

    def verify(self, cid, sha, ch):
        self.bar.observe_runtime(cid, runtime_commit_sha=sha, runtime_bundle_digest=dg(ch), source_commit_sha=sha)
        return self.bar.attach_execution_proof(cid, proof(sha, dg(ch)))

    def states(self):
        return {k: v["state"] for k, v in self.bar.status()["candidates"].items()}

    def assertCode(self, code, fn, *a, **kw):
        with self.assertRaises(BarrierError) as cm:
            fn(*a, **kw)
        self.assertEqual(cm.exception.code, code)
        return cm.exception


class ImmutableRecordTests(BarrierCase):
    def test_record_binds_exact_sha_digests_and_timestamp(self):
        rec = self.record("A", SHA_A, "1")
        self.assertEqual(rec["commit_sha"], SHA_A)
        self.assertEqual(rec["digests"], {"bundle": dg("1")})
        self.assertEqual(rec["recorded_at"], "2026-12-26T17:00:00Z")
        self.assertEqual(rec["target_base_sha"], BASE)
        self.assertEqual(self.bar.verify_record("A")["record_digest"], rec["record_digest"])

    def test_record_cannot_be_rewritten(self):
        self.record("A", SHA_A, "1")
        self.assertCode("DUPLICATE_CANDIDATE", self.record, "A", SHA_A, "1")
        self.assertCode("IMMUTABLE_CANDIDATE_CONFLICT", self.record, "A", SHA_B, "1")
        self.assertCode("DIGEST_DRIFT_FOR_COMMIT", self.record, "A2", SHA_A, "2")
        self.assertEqual(self.bar.verify_record("A")["commit_sha"], SHA_A)

    def test_short_sha_and_missing_bundle_rejected(self):
        self.assertCode("BAD_COMMIT_SHA", self.bar.record_candidate, "A", "abc", {"bundle": dg("1")}, target_base_sha=BASE)
        self.assertCode("BAD_DIGESTS", self.bar.record_candidate, "A", SHA_A, {"wheel": dg("1")}, target_base_sha=BASE)

    def test_ledger_tamper_detected(self):
        self.record("A", SHA_A, "1")
        p = Path(self.tmp.name) / "ledger.jsonl"
        lines = p.read_text().splitlines()
        ev = json.loads(lines[0])
        ev["data"]["record"]["commit_sha"] = SHA_B
        p.write_text(json.dumps(ev) + "\n")
        self.assertCode("LEDGER_TAMPERED", self.bar.status)


class HappyPathTests(BarrierCase):
    def test_barrier_opens_only_after_parity_and_execution_proof(self):
        self.record("A", SHA_A, "1")
        self.promote("A", SHA_A, "1")
        self.assertEqual(self.states()["A"], "PROMOTED")
        self.record("B", SHA_B, "2")
        self.assertFalse(self.bar.promotion_decision("B")["permitted"])
        self.assertEqual(self.bar.promotion_decision("B")["reason"], "RELEASE_BARRIER_CLOSED")
        # Parity alone is not enough.
        self.bar.observe_runtime("A", runtime_commit_sha=SHA_A, runtime_bundle_digest=dg("1"), source_commit_sha=SHA_A)
        self.assertEqual(self.states()["A"], "PROMOTED")
        self.assertCode("RELEASE_BARRIER_CLOSED", self.bar.begin_promotion, "B", publisher_run_id="r2",
                        authorization=auth("B", SHA_B, dg("2"), self.clock))
        self.bar.attach_execution_proof("A", proof(SHA_A, dg("1")))
        self.assertEqual(self.states()["A"], "VERIFIED")
        self.assertTrue(self.bar.promotion_decision("B")["permitted"])
        self.promote("B", SHA_B, "2", run="r2")
        st = self.states()
        self.assertEqual(st["B"], "PROMOTED")
        self.assertEqual(st["A"], "SUPERSEDED")  # displaced by a newer verified promotion, not failed

    def test_proof_before_parity_also_verifies(self):
        self.record("A", SHA_A, "1")
        self.promote("A", SHA_A, "1")
        self.bar.attach_execution_proof("A", proof(SHA_A, dg("1")))
        self.assertEqual(self.states()["A"], "PROMOTED")
        self.bar.observe_runtime("A", runtime_commit_sha=SHA_A, runtime_bundle_digest=dg("1"), source_commit_sha=SHA_A)
        self.assertEqual(self.states()["A"], "VERIFIED")

    def test_unknown_runtime_is_unknown_not_match(self):
        self.record("A", SHA_A, "1")
        self.promote("A", SHA_A, "1")
        r = self.bar.observe_runtime("A", runtime_commit_sha=None, runtime_bundle_digest=None, source_commit_sha=SHA_A)
        self.assertEqual(r["parity"], "UNKNOWN")
        self.bar.attach_execution_proof("A", proof(SHA_A, dg("1")))
        self.assertEqual(self.states()["A"], "PROMOTED")
        self.assertEqual(self.bar.status()["release_barrier"], "CLOSED")

    def assert_next_blocked(self):
        self.assertEqual(self.bar.status()["release_barrier"], "CLOSED")
        self.assertFalse(self.bar.promotion_decision("B")["permitted"])
        self.assertCode("RELEASE_BARRIER_CLOSED", self.bar.begin_promotion, "B", publisher_run_id="r2",
                        authorization=auth("B", SHA_B, dg("2"), self.clock))
        self.assertIsNone(self.bar.status()["deploy_fence"])

    def test_unknown_after_verification_closes_until_match(self):
        self.record("A", SHA_A, "1")
        self.promote("A", SHA_A, "1")
        self.verify("A", SHA_A, "1")
        self.record("B", SHA_B, "2")
        self.bar.observe_runtime("A", runtime_commit_sha=None, runtime_bundle_digest=None, source_commit_sha=SHA_A)
        self.assert_next_blocked()
        self.bar.observe_runtime("A", runtime_commit_sha=SHA_A, runtime_bundle_digest=dg("1"), source_commit_sha=SHA_A)
        self.assertTrue(self.bar.promotion_decision("B")["permitted"])

    def test_proof_expiry_closes_at_boundary_after_replay(self):
        self.record("A", SHA_A, "1")
        self.promote("A", SHA_A, "1")
        self.bar.observe_runtime("A", runtime_commit_sha=SHA_A, runtime_bundle_digest=dg("1"), source_commit_sha=SHA_A)
        expires = (self.clock.now + dt.timedelta(minutes=1)).isoformat()
        self.bar.attach_execution_proof("A", proof(SHA_A, dg("1"), expires_at=expires))
        self.record("B", SHA_B, "2")
        self.assertTrue(self.bar.promotion_decision("B")["permitted"])
        self.clock.advance(minutes=1)
        self.bar = ReleaseBarrier(self.tmp.name, expected_tenant="szl", clock=self.clock)
        self.assertEqual(self.bar.status()["candidates"]["A"]["execution_proof"], "EXPIRED")
        self.assert_next_blocked()
        self.bar.attach_execution_proof("A", proof(SHA_A, dg("1"), proof_digest=dg("e")))
        self.promote("B", SHA_B, "2", run="r2")

    def test_expired_proof_cannot_verify_on_late_parity(self):
        self.record("A", SHA_A, "1")
        self.promote("A", SHA_A, "1")
        expires = (self.clock.now + dt.timedelta(minutes=1)).isoformat()
        self.bar.attach_execution_proof("A", proof(SHA_A, dg("1"), expires_at=expires))
        self.clock.advance(minutes=2)
        self.bar.observe_runtime("A", runtime_commit_sha=SHA_A, runtime_bundle_digest=dg("1"), source_commit_sha=SHA_A)
        self.assertEqual(self.states()["A"], "PROMOTED")

    def test_legacy_proof_without_expiry_metadata_needs_refresh(self):
        self.assertEqual(ReleaseBarrier._proof_status({"accepted": True}, self.clock.now), "UNKNOWN")

    def test_synthetic_proof_is_not_execution_evidence(self):
        self.record("A", SHA_A, "1")
        self.promote("A", SHA_A, "1")
        self.assertCode("EXECUTION_PROOF_REJECTED", self.bar.attach_execution_proof, "A",
                        proof(SHA_A, dg("1"), synthetic=True))
        self.assertEqual(self.states()["A"], "FAILED")


class ConcurrentCandidateRevisionsTests(BarrierCase):
    """Scenario 1: two concurrent candidate revisions."""

    def test_newer_revision_supersedes_older_unpromoted_revision(self):
        self.record("rev-1", SHA_A, "1")
        self.record("rev-2", SHA_B, "2")
        st = self.states()
        self.assertEqual(st["rev-1"], "SUPERSEDED")
        self.assertEqual(st["rev-2"], "RECORDED")
        self.assertNotEqual(st["rev-1"], "FAILED")
        reason = self.bar.status()["candidates"]["rev-1"]["reason"]
        self.assertEqual(reason, "superseded_by:rev-2")
        self.assertCode("CANDIDATE_NOT_PROMOTABLE", self.bar.begin_promotion, "rev-1", publisher_run_id="r",
                        authorization=auth("rev-1", SHA_A, dg("1"), self.clock))
        self.assertEqual(self.bar.promotion_decision("rev-1")["reason"], "CANDIDATE_SUPERSEDED")
        self.assertTrue(self.bar.promotion_decision("rev-2")["permitted"])

    def test_failed_revision_stays_failed_when_newer_revision_arrives(self):
        self.record("rev-1", SHA_A, "1")
        started = self.bar.begin_promotion("rev-1", publisher_run_id="r1",
                                           authorization=auth("rev-1", SHA_A, dg("1"), self.clock))
        self.bar.fail_promotion("rev-1", fence_token=started["fence_token"], reason="deploy_failed")
        self.record("rev-2", SHA_B, "2")
        st = self.states()
        self.assertEqual(st["rev-1"], "FAILED")
        self.assertEqual(st["rev-2"], "RECORDED")

    def test_three_revisions_separate_superseded_and_failed(self):
        self.record("rev-1", SHA_A, "1")
        self.record("rev-2", SHA_B, "2")
        started = self.bar.begin_promotion("rev-2", publisher_run_id="r2",
                                           authorization=auth("rev-2", SHA_B, dg("2"), self.clock))
        self.bar.fail_promotion("rev-2", fence_token=started["fence_token"])
        self.record("rev-3", SHA_C, "3")
        st = self.states()
        self.assertEqual(st, {"rev-1": "SUPERSEDED", "rev-2": "FAILED", "rev-3": "RECORDED"})

    def test_concurrent_processes_recording_revisions_serialize(self):
        ctx = mp.get_context("fork")
        procs = [ctx.Process(target=_record_worker, args=(self.tmp.name, f"p-{i}", sha, ch))
                 for i, (sha, ch) in enumerate([(SHA_A, "1"), (SHA_B, "2"), (SHA_C, "3")])]
        for p in procs:
            p.start()
        for p in procs:
            p.join(30)
            self.assertEqual(p.exitcode, 0)
        cands = self.bar.status()["candidates"]
        seqs = sorted(c["sequence"] for c in cands.values())
        self.assertEqual(seqs, [1, 2, 3])
        recorded = [k for k, c in cands.items() if c["state"] == "RECORDED"]
        superseded = [k for k, c in cands.items() if c["state"] == "SUPERSEDED"]
        self.assertEqual(len(recorded), 1)
        self.assertEqual(len(superseded), 2)
        self.assertEqual(cands[recorded[0]]["sequence"], 3)
        self.assertFalse(any(c["state"] == "FAILED" for c in cands.values()))


def _record_worker(root, cid, sha, ch):
    ReleaseBarrier(root, expected_tenant="szl").record_candidate(cid, sha, {"bundle": dg(ch)}, target_base_sha=BASE)


class CancelledPublisherTests(BarrierCase):
    """Scenario 2: cancelled publishers."""

    def test_cancelled_publisher_mid_deploy_is_cancelled_not_failed(self):
        self.record("A", SHA_A, "1")
        started = self.bar.begin_promotion("A", publisher_run_id="pub-7",
                                           authorization=auth("A", SHA_A, dg("1"), self.clock))
        res = self.bar.cancel_publisher("A", publisher_run_id="pub-7")
        self.assertEqual(res["state"], "CANCELLED")
        s = self.bar.status()
        self.assertEqual(s["candidates"]["A"]["state"], "CANCELLED")
        self.assertIsNone(s["deploy_fence"])
        self.assertIsNone(s["production_candidate"])
        # A late finish from the cancelled publisher is refused.
        self.assertCode("FENCE_NOT_HELD", self.bar.finish_promotion, "A", fence_token=started["fence_token"],
                        deployed_commit_sha=SHA_A, deployed_bundle_digest=dg("1"))

    def test_cancel_from_other_run_cannot_release_fence(self):
        self.record("A", SHA_A, "1")
        self.bar.begin_promotion("A", publisher_run_id="pub-7", authorization=auth("A", SHA_A, dg("1"), self.clock))
        self.assertCode("FENCE_PUBLISHER_MISMATCH", self.bar.cancel_publisher, "A", publisher_run_id="pub-8")
        self.assertEqual(self.states()["A"], "PROMOTING")

    def test_cancelled_before_deploy_then_new_revision(self):
        self.record("A", SHA_A, "1")
        self.bar.cancel_publisher("A", publisher_run_id="pub-1")
        self.record("B", SHA_B, "2")
        self.assertEqual(self.states(), {"A": "CANCELLED", "B": "RECORDED"})
        self.promote("B", SHA_B, "2")
        self.assertEqual(self.states()["B"], "PROMOTED")

    def test_cancelled_production_publisher_does_not_open_barrier_for_partial_state(self):
        self.record("A", SHA_A, "1")
        self.promote("A", SHA_A, "1")
        self.verify("A", SHA_A, "1")
        self.record("B", SHA_B, "2")
        self.bar.begin_promotion("B", publisher_run_id="pub-2", authorization=auth("B", SHA_B, dg("2"), self.clock))
        self.bar.cancel_publisher("B", publisher_run_id="pub-2")
        s = self.bar.status()
        self.assertEqual(s["candidates"]["B"]["state"], "CANCELLED")
        self.assertEqual(s["production_candidate"], "A")
        self.assertEqual(s["production_state"], "VERIFIED")


class StaleAuthorizationTests(BarrierCase):
    """Scenario 3: stale authorization (expiry / revalidation)."""

    def test_expired_authorization_refused_at_execution_time(self):
        self.record("A", SHA_A, "1")
        a = auth("A", SHA_A, dg("1"), self.clock, minutes=10)
        self.clock.advance(minutes=11)  # delayed job starts after expiry
        self.assertCode("STALE_AUTHORIZATION", self.bar.begin_promotion, "A", publisher_run_id="r", authorization=a)
        self.assertEqual(self.states()["A"], "RECORDED")
        self.assertIsNone(self.bar.status()["deploy_fence"])

    def test_revalidation_with_fresh_authorization_permits_promotion(self):
        self.record("A", SHA_A, "1")
        stale = auth("A", SHA_A, dg("1"), self.clock, minutes=5)
        self.clock.advance(minutes=6)
        self.assertCode("STALE_AUTHORIZATION", self.bar.begin_promotion, "A", publisher_run_id="r", authorization=stale)
        fresh = auth("A", SHA_A, dg("1"), self.clock, minutes=15, nonce="nonce-fresh")
        started = self.bar.begin_promotion("A", publisher_run_id="r", authorization=fresh)
        self.assertEqual(started["state"], "PROMOTING")

    def test_revalidation_cannot_reuse_authorization_for_other_revision(self):
        self.record("A", SHA_A, "1")
        other = auth("A", SHA_B, dg("1"), self.clock)
        self.assertCode("AUTHORIZATION_REVISION_MISMATCH", self.bar.begin_promotion, "A", publisher_run_id="r",
                        authorization=other)

    def test_missing_revoked_wrong_tenant_and_replayed_nonce(self):
        self.record("A", SHA_A, "1")
        self.assertCode("AUTHORIZATION_REQUIRED", self.bar.begin_promotion, "A", publisher_run_id="r", authorization=None)
        self.assertCode("AUTHORIZATION_REVOKED", self.bar.begin_promotion, "A", publisher_run_id="r",
                        authorization=auth("A", SHA_A, dg("1"), self.clock, revoked=True))
        self.assertCode("AUTHORIZATION_WRONG_TENANT", self.bar.begin_promotion, "A", publisher_run_id="r",
                        authorization=auth("A", SHA_A, dg("1"), self.clock, tenant="other"))
        self.assertCode("AUTHORIZATION_DIGEST_MISMATCH", self.bar.begin_promotion, "A", publisher_run_id="r",
                        authorization=auth("A", SHA_A, dg("9"), self.clock))
        started = self.bar.begin_promotion("A", publisher_run_id="r", authorization=auth("A", SHA_A, dg("1"), self.clock))
        self.bar.fail_promotion("A", fence_token=started["fence_token"])
        self.record("B", SHA_B, "2")
        self.assertCode("AUTHORIZATION_NONCE_REPLAYED", self.bar.begin_promotion, "B", publisher_run_id="r2",
                        authorization=auth("B", SHA_B, dg("2"), self.clock, nonce="nonce-A"))

    def test_expiry_boundary_is_inclusive(self):
        self.record("A", SHA_A, "1")
        a = auth("A", SHA_A, dg("1"), self.clock, minutes=10)
        self.clock.advance(minutes=10)
        self.assertCode("STALE_AUTHORIZATION", self.bar.begin_promotion, "A", publisher_run_id="r", authorization=a)


class RolledBackRuntimeTests(BarrierCase):
    """Scenario 4: rolled-back runtime (source + runtime parity break)."""

    def test_runtime_rollback_after_parity_marks_rolled_back_and_closes_barrier(self):
        self.record("A", SHA_A, "1")
        self.promote("A", SHA_A, "1")
        self.verify("A", SHA_A, "1")
        self.assertEqual(self.states()["A"], "VERIFIED")
        self.record("B", SHA_B, "2")
        self.assertTrue(self.bar.promotion_decision("B")["permitted"])
        r = self.bar.observe_runtime("A", runtime_commit_sha=OLD, runtime_bundle_digest=dg("0"), source_commit_sha=SHA_A)
        self.assertEqual(r["parity"], "BROKEN")
        self.assertEqual(r["state"], "ROLLED_BACK")
        self.assertEqual(r["reason"], "runtime_rolled_back")
        d = self.bar.promotion_decision("B")
        self.assertFalse(d["permitted"])
        self.assertEqual(d["reason"], "RELEASE_BARRIER_CLOSED")
        self.assertCode("RELEASE_BARRIER_CLOSED", self.bar.begin_promotion, "B", publisher_run_id="r2",
                        authorization=auth("B", SHA_B, dg("2"), self.clock))

    def test_runtime_never_reached_candidate_then_reports_old_revision(self):
        self.record("A", SHA_A, "1")
        self.promote("A", SHA_A, "1")
        r = self.bar.observe_runtime("A", runtime_commit_sha=SHA_A, runtime_bundle_digest=dg("1"), source_commit_sha=SHA_A)
        self.assertEqual(r["parity"], "MATCH")
        r = self.bar.observe_runtime("A", runtime_commit_sha=OLD, runtime_bundle_digest=dg("0"), source_commit_sha=SHA_A)
        self.assertEqual(r["state"], "ROLLED_BACK")

    def test_runtime_bundle_drift_fails_candidate(self):
        self.record("A", SHA_A, "1")
        self.promote("A", SHA_A, "1")
        r = self.bar.observe_runtime("A", runtime_commit_sha=SHA_A, runtime_bundle_digest=dg("9"), source_commit_sha=SHA_A)
        self.assertEqual(r["state"], "FAILED")
        self.assertEqual(r["reason"], "runtime_bundle_drift")

    def test_source_moved_fails_and_keeps_barrier_closed(self):
        self.record("A", SHA_A, "1")
        self.promote("A", SHA_A, "1")
        r = self.bar.observe_runtime("A", runtime_commit_sha=SHA_A, runtime_bundle_digest=dg("1"), source_commit_sha=SHA_C)
        self.assertEqual(r["state"], "FAILED")
        self.assertEqual(r["reason"], "source_moved")
        self.assertEqual(self.bar.status()["release_barrier"], "CLOSED")

    def test_runtime_not_yet_converged_waits_without_failing(self):
        self.record("A", SHA_A, "1")
        self.promote("A", SHA_A, "1")
        r = self.bar.observe_runtime("A", runtime_commit_sha=OLD, runtime_bundle_digest=dg("0"), source_commit_sha=SHA_A)
        self.assertEqual(r["state"], "PROMOTED")
        self.assertEqual(self.bar.status()["release_barrier"], "CLOSED")
        self.verify("A", SHA_A, "1")
        self.assertEqual(self.states()["A"], "VERIFIED")


def _deploy_worker(root, cid, sha, ch, run, expires, out):
    bar = ReleaseBarrier(root, expected_tenant="szl")
    a = {"authorization_id": f"auth-{cid}", "candidate_id": cid, "commit_sha": sha, "bundle_digest": dg(ch),
         "expires_at": expires, "nonce": f"nonce-{cid}", "tenant": "szl"}
    try:
        res = bar.begin_promotion(cid, publisher_run_id=run, authorization=a)
        out.put((cid, "STARTED", res["fence_token"]))
    except BarrierError as exc:
        out.put((cid, exc.code, None))


class OverlappingDeployTests(BarrierCase):
    """Scenario 5: overlapping deploys."""

    def test_second_deploy_while_fence_held_is_refused(self):
        self.record("A", SHA_A, "1")
        self.bar.begin_promotion("A", publisher_run_id="pub-1", authorization=auth("A", SHA_A, dg("1"), self.clock))
        self.assertCode("OVERLAPPING_DEPLOY", self.bar.begin_promotion, "A", publisher_run_id="pub-2",
                        authorization=auth("A", SHA_A, dg("1"), self.clock, nonce="n2"))
        self.assertEqual(self.bar.promotion_decision("A")["reason"], "CANDIDATE_PROMOTING")

    def test_newer_revision_during_deploy_does_not_supersede_in_flight_deploy(self):
        self.record("A", SHA_A, "1")
        started = self.bar.begin_promotion("A", publisher_run_id="pub-1",
                                           authorization=auth("A", SHA_A, dg("1"), self.clock))
        self.record("B", SHA_B, "2")
        self.assertEqual(self.states()["A"], "PROMOTING")
        self.assertCode("OVERLAPPING_DEPLOY", self.bar.begin_promotion, "B", publisher_run_id="pub-2",
                        authorization=auth("B", SHA_B, dg("2"), self.clock))
        self.bar.finish_promotion("A", fence_token=started["fence_token"], deployed_commit_sha=SHA_A,
                                  deployed_bundle_digest=dg("1"))
        self.assertEqual(self.states(), {"A": "PROMOTED", "B": "RECORDED"})
        # B still waits for A's parity and execution proof.
        self.assertEqual(self.bar.promotion_decision("B")["reason"], "RELEASE_BARRIER_CLOSED")

    def test_parallel_processes_only_one_acquires_fence(self):
        self.record("A", SHA_A, "1")
        ctx = mp.get_context("fork")
        out = ctx.Queue()
        expires = (dt.datetime.now(dt.timezone.utc) + dt.timedelta(hours=1)).isoformat()
        procs = [ctx.Process(target=_deploy_worker, args=(self.tmp.name, "A", SHA_A, "1", f"pub-{i}", expires, out))
                 for i in range(4)]
        for p in procs:
            p.start()
        for p in procs:
            p.join(30)
        results = [out.get(timeout=5) for _ in procs]
        started = [r for r in results if r[1] == "STARTED"]
        refused = [r for r in results if r[1] == "OVERLAPPING_DEPLOY"]
        self.assertEqual(len(started), 1, results)
        self.assertEqual(len(refused), 3, results)

    def test_deployed_artifact_mismatch_fails(self):
        self.record("A", SHA_A, "1")
        started = self.bar.begin_promotion("A", publisher_run_id="pub-1",
                                           authorization=auth("A", SHA_A, dg("1"), self.clock))
        self.assertCode("DEPLOYED_ARTIFACT_MISMATCH", self.bar.finish_promotion, "A", fence_token=started["fence_token"],
                        deployed_commit_sha=SHA_A, deployed_bundle_digest=dg("7"))
        self.assertEqual(self.states()["A"], "FAILED")
        self.assertIsNone(self.bar.status()["deploy_fence"])


# ------------------------------------------------------------ release train
MG_HEAD = "1" * 40
TIP = "2" * 40


def green_checks(sha):
    return [{"name": n, "head_sha": sha, "status": "completed", "conclusion": "success"} for n in REQUIRED_CHECKS]


def pr(number, head, *, approved=True, commit=None, checks=None, base="main"):
    return {
        "number": number, "state": "open", "draft": False, "author": "builder", "head_sha": head, "base_ref": base,
        "reviews": [{"user": "reviewer", "state": "APPROVED", "commit_id": commit or head}] if approved else [],
        "checks": green_checks(head) if checks is None else checks,
    }


def snapshot(**over):
    s = {
        "target_branch": "main",
        "snapshot_confirmed": True,
        "target_base_sha": TIP,
        "checked_out_sha": MG_HEAD,
        "head_descends_from_base": True,
        "merge_group": {"base_ref": "refs/heads/main", "base_sha": TIP, "head_sha": MG_HEAD,
                        "head_ref": "refs/heads/gh-readonly-queue/main/pr-12-" + TIP},
        "batch": [pr(11, "3" * 40), pr(12, "4" * 40)],
        "merge_group_checks": green_checks(MG_HEAD),
    }
    s.update(over)
    return s


class ReleaseTrainTests(unittest.TestCase):
    def test_batch_of_independently_approved_exact_head_green_prs_admitted(self):
        r = evaluate_merge_group(snapshot())
        self.assertTrue(r["admitted"], r["reasons"])
        self.assertEqual(len(r["batch"]), 2)
        self.assertEqual(len(r["merge_group_checks"]), len(REQUIRED_CHECKS))

    def test_merge_group_on_stale_base_rejected(self):
        s = snapshot()
        s["merge_group"]["base_sha"] = "9" * 40
        r = evaluate_merge_group(s)
        self.assertFalse(r["admitted"])
        self.assertIn("MERGE_GROUP_BASE_IS_NOT_REAL_TARGET_BASE", r["reasons"])

    def test_stacked_queue_base_descending_from_tip_allowed(self):
        s = snapshot(base_is_queue_commit=True, base_descends_from_target_tip=True)
        s["merge_group"]["base_sha"] = "9" * 40
        self.assertTrue(evaluate_merge_group(s)["admitted"])

    def test_wrong_target_branch_and_checkout_mismatch(self):
        s = snapshot(checked_out_sha="3" * 40)
        s["merge_group"]["base_ref"] = "refs/heads/release"
        r = evaluate_merge_group(s)
        self.assertIn("MERGE_GROUP_WRONG_TARGET_BRANCH", r["reasons"])
        self.assertIn("CHECKED_OUT_SHA_IS_NOT_MERGE_GROUP_HEAD", r["reasons"])

    def test_unapproved_and_stale_approval_rejected(self):
        r = evaluate_merge_group(snapshot(batch=[pr(11, "3" * 40, approved=False)]))
        self.assertIn("NOT_INDEPENDENTLY_APPROVED", r["batch"][0]["reasons"])
        r = evaluate_merge_group(snapshot(batch=[pr(11, "3" * 40, commit="5" * 40)]))
        self.assertIn("APPROVAL_NOT_ON_EXACT_HEAD", r["batch"][0]["reasons"])
        self.assertFalse(r["admitted"])

    def test_self_approval_does_not_count_as_independent(self):
        p = pr(11, "3" * 40)
        p["reviews"][0]["user"] = "builder"
        self.assertIn("NOT_INDEPENDENTLY_APPROVED", evaluate_pr(p)["reasons"])

    def test_later_review_page_can_block_approval(self):
        head = "3" * 40
        first = [{"user": {"login": "reviewer"}, "state": "APPROVED", "commit_id": head}]
        first += [{"user": {"login": "reader"}, "state": "COMMENTED", "commit_id": head}] * 99
        last = [{"user": {"login": "reviewer"}, "state": "CHANGES_REQUESTED", "commit_id": head}]
        request = pr(11, head)
        with patch.object(github_hook, "_get", side_effect=[first, last]) as get:
            reviews = github_hook._reviews("api", "org/repo", 11, "unused")
        self.assertEqual([call.args[0] for call in get.call_args_list],
                         [f"api/repos/org/repo/pulls/11/reviews?per_page=100&page={p}" for p in (1, 2)])
        request["reviews"] = [dict(r, user=r["user"]["login"]) for r in reviews]
        self.assertIn("CHANGES_REQUESTED", evaluate_pr(request)["reasons"])

    def test_unavailable_or_malformed_review_page_discards_partial_history(self):
        for page, error in [(OSError(), OSError), ({"error": "unavailable"}, ValueError)]:
            with patch.object(github_hook, "_get", side_effect=[[{}] * 100, page]):
                with self.assertRaises(error):
                    github_hook._reviews("api", "org/repo", 11, "unused")

    def test_queued_check_without_timestamps_blocks_previous_success(self):
        checks = green_checks(SHA_A)
        checks[0]["completed_at"] = "2026-12-26T17:00:00Z"
        checks.append(dict(checks[0], status="queued", conclusion=None, completed_at=None))
        result = evaluate_pr(pr(11, SHA_A, checks=checks))
        self.assertFalse(result["admitted"])
        self.assertEqual(result["checks"][0]["result"], "PENDING")

    def test_merge_group_success_cannot_mask_another_suite_failure(self):
        checks = green_checks(MG_HEAD)
        checks[0].update(suite_id=1, completed_at="2026-12-26T17:01:00Z")
        checks.append(dict(checks[0], suite_id=2, conclusion="failure", completed_at="2026-12-26T17:00:00Z"))
        group = snapshot(merge_group_checks=checks)
        self.assertFalse(evaluate_merge_group(group)["admitted"])
        checks.append(dict(checks[0], suite_id=2, completed_at="2026-12-26T17:02:00Z"))
        self.assertTrue(evaluate_merge_group(group)["admitted"])

    def test_per_workflow_checks_retained_individually(self):
        checks = green_checks("3" * 40)
        checks = [c for c in checks if c["name"] != "trusted-contract"]
        checks.append({"name": "Banned-token scan (Doctrine v7 \u00a71)", "head_sha": "3" * 40,
                       "status": "completed", "conclusion": "cancelled"})
        r = evaluate_merge_group(snapshot(batch=[pr(11, "3" * 40, checks=checks), pr(12, "4" * 40)]))
        rows = {row["check"]: row for row in r["batch"][0]["checks"]}
        self.assertEqual(rows["trusted-contract"]["result"], "MISSING")
        self.assertEqual(rows["Banned-token scan (Doctrine v7 \u00a71)"]["result"], "CANCELLED")
        self.assertEqual(rows["Proof-to-Discovery engine (pytest, offline)"]["result"], "GREEN")
        self.assertEqual(rows["trusted-contract"]["workflow"], ".github/workflows/wave4-trusted-contract-pr-v1.yml")
        self.assertFalse(r["admitted"])
        self.assertTrue(r["batch"][1]["admitted"])

    def test_check_from_other_head_is_not_exact_head(self):
        checks = green_checks("6" * 40)
        r = evaluate_pr(pr(11, "3" * 40, checks=checks))
        self.assertTrue(all(row["result"] == "NOT_EXACT_HEAD" for row in r["checks"]))

    def test_merge_group_missing_required_check_rejected(self):
        mg = green_checks(MG_HEAD)[1:]
        r = evaluate_merge_group(snapshot(merge_group_checks=mg))
        self.assertIn("MERGE_GROUP_REQUIRED_CHECKS_NOT_GREEN", r["reasons"])

    def test_unknown_batch_fails_closed(self):
        r = evaluate_merge_group(snapshot(batch=None))
        self.assertIn("BATCH_MEMBERSHIP_UNKNOWN", r["reasons"])


class ConcurrencyAuditTests(unittest.TestCase):
    def test_repository_has_no_queue_max_on_delayed_authorization_jobs(self):
        r = audit_workflows(ROOT / ".github" / "workflows")
        self.assertTrue(r["ok"], r["violations"])
        self.assertGreater(r["workflows_scanned"], 200)

    def test_queue_max_on_environment_job_is_violation(self):
        with tempfile.TemporaryDirectory() as d:
            Path(d, "deploy.yml").write_text(
                "name: deploy\non: workflow_dispatch\nconcurrency:\n  group: deploy\n  queue: max\n"
                "jobs:\n  promote:\n    environment: production\n    runs-on: ubuntu-latest\n    steps:\n      - run: 'true'\n"
            )
            Path(d, "lint.yml").write_text(
                "name: lint\non: push\njobs:\n  lint:\n    concurrency:\n      group: lint\n      queue: max\n"
                "    runs-on: ubuntu-latest\n    steps:\n      - run: 'true'\n"
            )
            r = audit_workflows(d)
            self.assertFalse(r["ok"])
            self.assertEqual(r["violations"][0]["workflow"], "deploy.yml")
            self.assertEqual([w["workflow"] for w in r["warnings"]], ["lint.yml"])

    def test_p1_workflows_do_not_cancel_merge_group_checks(self):
        import yaml
        for name in ("p1-release-train.yml", "p1-merge-group-required-checks.yml"):
            doc = yaml.safe_load((ROOT / ".github" / "workflows" / name).read_text())
            on = doc.get("on", doc.get(True))
            self.assertIn("merge_group", on, name)
            conc = doc.get("concurrency") or {}
            self.assertNotEqual(str(conc.get("queue", "")).lower(), "max", name)
            cip = str(conc.get("cancel-in-progress"))
            self.assertNotEqual(cip, "True", name)
            if cip != "False":
                self.assertTrue("merge_group" in cip or "pull_request" in cip, name)


# -------------------------------------------------- provider snapshot boundaries
class SnapshotBoundaryTests(unittest.TestCase):
    def setUp(self):
        self.group = {"merge_group": snapshot()["merge_group"]}
        self.membership = {"queue_id": "Q", "target_base_sha": TIP, "base_is_queue_commit": False,
            "members": [
                {"entry_id": "E11", "number": 11, "head_sha": "3" * 40, "queue_head_sha": "8" * 40},
                {"entry_id": "E12", "number": 12, "head_sha": "4" * 40, "queue_head_sha": MG_HEAD}]}
        self.requests = {}
        for n, head in ((11, "3" * 40), (12, "4" * 40)):
            self.requests[n] = {"number": n, "state": "open", "draft": False, "updated_at": "T0",
                                "head": {"sha": head}, "base": {"ref": "main"}, "user": {"login": "builder"}}

    def get(self, url, token):
        # Old implementation's target-tip lookup is retained in the parent negative control.
        if "/git/ref/heads/" in url:
            return {"object": {"sha": TIP}}
        n = int(url.rsplit("/", 1)[-1])
        return dict(self.requests[n])

    def review(self, api, repo, n, token):
        return [{"user": {"login": "reviewer"}, "state": "APPROVED",
                 "commit_id": self.requests[n]["head"]["sha"]}]

    def git(self, *args):
        if args[0] == "rev-parse":
            return MG_HEAD
        if args[0] == "log":
            return "legitimate subject (#11)"  # deliberately incomplete; never authority
        return ""

    def build(self, membership=None, get=None, reviews=None, checks=None, ancestor=None):
        with patch.object(github_hook, "read_membership", create=True,
                          side_effect=membership or [self.membership, self.membership]), \
             patch.object(github_hook, "_get", side_effect=get or self.get), \
             patch.object(github_hook, "_reviews", side_effect=reviews or self.review), \
             patch.object(github_hook, "_checks", side_effect=checks or (lambda api, repo, sha, token: green_checks(sha))), \
             patch.object(github_hook, "_git", side_effect=self.git), \
             patch.object(github_hook, "_is_ancestor", side_effect=ancestor or (lambda *args: True)):
            return github_hook.build_merge_group_snapshot(self.group, repo="org/repo", token="unused")

    def test_stable_authoritative_membership_admits_every_member(self):
        result = self.build()
        self.assertIs(result.get("snapshot_confirmed"), True)
        self.assertEqual([p["number"] for p in result["batch"]], [11, 12])
        self.assertTrue(evaluate_merge_group(result)["admitted"])

    def test_missing_queue_cannot_be_replaced_by_commit_subject_guess(self):
        result = self.build(membership=[ValueError("queue unavailable")])
        self.assertFalse(evaluate_merge_group(result)["admitted"])
        self.assertIsNone(result["batch"])

    def test_target_tip_changed_during_snapshot_is_rejected(self):
        moved = dict(self.membership, target_base_sha="9" * 40)
        result = self.build(membership=[self.membership, moved])
        self.assertIs(result["snapshot_confirmed"], False)
        self.assertFalse(evaluate_merge_group(result)["admitted"])

    def test_changed_pr_head_is_rejected(self):
        calls = {}
        def get(url, token):
            n = int(url.rsplit("/", 1)[-1])
            calls[n] = calls.get(n, 0) + 1
            row = self.get(url, token)
            if n == 11 and calls[n] == 2:
                row["head"] = {"sha": "9" * 40}
            return row
        result = self.build(get=get)
        self.assertFalse(evaluate_merge_group(result)["admitted"])

    def test_later_review_revocation_is_rejected(self):
        calls = {}
        def reviews(api, repo, n, token):
            calls[n] = calls.get(n, 0) + 1
            rows = self.review(api, repo, n, token)
            if n == 11 and calls[n] > 1:
                rows.append({"user": {"login": "reviewer"}, "state": "CHANGES_REQUESTED",
                             "commit_id": "3" * 40})
            return rows
        self.assertFalse(evaluate_merge_group(self.build(reviews=reviews))["admitted"])

    def test_new_pending_pr_check_is_rejected(self):
        calls = {}
        def checks(api, repo, sha, token):
            calls[sha] = calls.get(sha, 0) + 1
            rows = green_checks(sha)
            if sha == "3" * 40 and calls[sha] > 1:
                rows[0].update(status="queued", conclusion=None)
            return rows
        self.assertFalse(evaluate_merge_group(self.build(checks=checks))["admitted"])

    def test_new_pending_group_check_is_rejected(self):
        calls = {}
        def checks(api, repo, sha, token):
            calls[sha] = calls.get(sha, 0) + 1
            rows = green_checks(sha)
            if sha == MG_HEAD and calls[sha] > 1:
                rows[0].update(status="queued", conclusion=None)
            return rows
        self.assertFalse(evaluate_merge_group(self.build(checks=checks))["admitted"])

    def test_pr_head_absent_from_queue_ancestry_is_rejected(self):
        result = self.build(ancestor=lambda a, b: a != "3" * 40)
        self.assertFalse(evaluate_merge_group(result)["admitted"])

    def test_checkout_mismatch_is_never_admitted(self):
        self.git = lambda *args: "9" * 40 if args[0] == "rev-parse" else ""
        result = self.build()
        self.assertFalse(evaluate_merge_group(result)["admitted"])
        self.assertIn("CHECKED_OUT_SHA_IS_NOT_MERGE_GROUP_HEAD", evaluate_merge_group(result)["reasons"])

    def test_transport_failure_returns_structured_unknown(self):
        for failure in (TimeoutError("read timeout"), OSError("network unavailable")):
            with self.subTest(failure=type(failure).__name__):
                result = self.build(membership=[failure])
                self.assertIs(result["snapshot_confirmed"], False)
                self.assertTrue(result["errors"])
                self.assertIsNone(result["batch"])
                self.assertFalse(evaluate_merge_group(result)["admitted"])

    def test_ancestry_provider_error_is_not_evidence(self):
        def ancestor(*args):
            raise OSError("git object unavailable")
        result = self.build(ancestor=ancestor)
        self.assertIs(result["snapshot_confirmed"], False)
        self.assertFalse(evaluate_merge_group(result)["admitted"])

    def test_snapshot_confirmation_must_be_literal_true(self):
        for confirmed in (None, False, 1, "true"):
            with self.subTest(confirmed=confirmed):
                self.assertIn("SNAPSHOT_NOT_CONFIRMED",
                              evaluate_merge_group(snapshot(snapshot_confirmed=confirmed))["reasons"])

    def test_snapshot_errors_cannot_be_hidden_by_green_rows(self):
        result = evaluate_merge_group(snapshot(errors=["provider_unavailable"]))
        self.assertFalse(result["admitted"])
        self.assertIn("SNAPSHOT_ERRORS", result["reasons"])


class QueueMembershipTests(unittest.TestCase):
    def row(self, n, before, after, position):
        return {"id": "E" + str(n), "position": position, "baseCommit": {"oid": before},
                "headCommit": {"oid": after},
                "pullRequest": {"number": n, "headRefOid": str(position + 2) * 40, "updatedAt": "T0"}}

    def page(self, nodes, total=None, more=False, cursor=None, tip=TIP):
        return {"repository": {"ref": {"target": {"oid": tip}},
            "mergeQueue": {"id": "Q", "entries": {"totalCount": len(nodes) if total is None else total,
                "nodes": nodes, "pageInfo": {"hasNextPage": more, "endCursor": cursor}}}}}

    def read(self, pages):
        from release_barrier import queue_membership
        with patch.object(queue_membership, "_query", side_effect=pages):
            return queue_membership.read_membership("api", "org/repo", "main", TIP, MG_HEAD, "unused")

    def test_two_page_queue_chain_is_complete_without_subjects(self):
        a = self.row(11, TIP, "8" * 40, 1)
        b = self.row(12, "8" * 40, MG_HEAD, 2)
        result = self.read([self.page([a], 2, True, "next"), self.page([b], 2)])
        self.assertEqual([p["number"] for p in result["members"]], [11, 12])

    def test_partial_queue_page_is_unknown(self):
        with self.assertRaises(ValueError):
            self.read([self.page([self.row(12, TIP, MG_HEAD, 1)], 2)])

    def test_ambiguous_queue_head_is_unknown(self):
        with self.assertRaises(ValueError):
            self.read([self.page([self.row(11, TIP, MG_HEAD, 1), self.row(12, TIP, MG_HEAD, 2)])])

    def test_duplicate_entry_across_pages_is_unknown(self):
        row = self.row(12, TIP, MG_HEAD, 1)
        with self.assertRaises(ValueError):
            self.read([self.page([row], 2, True, "next"), self.page([row], 2)])

    def test_queue_move_between_pages_is_unknown(self):
        a, b = self.row(11, TIP, "8" * 40, 1), self.row(12, "8" * 40, MG_HEAD, 2)
        with self.assertRaises(ValueError):
            self.read([self.page([a], 2, True, "next"), self.page([b], 2, tip="9" * 40)])

    def test_absent_queue_is_unknown(self):
        with self.assertRaises(ValueError):
            self.read([{"repository": {"ref": {"target": {"oid": TIP}}, "mergeQueue": None}}])

    def test_unbuilt_or_unprovable_interval_is_unknown(self):
        row = self.row(12, TIP, "8" * 40, 1)
        with self.assertRaises(ValueError):
            self.read([self.page([row])])

    def test_bad_pr_head_and_reversed_positions_are_unknown(self):
        row = self.row(12, TIP, MG_HEAD, 1)
        row["pullRequest"]["headRefOid"] = None
        with self.assertRaises(ValueError):
            self.read([self.page([row])])
        a, b = self.row(11, TIP, "8" * 40, 2), self.row(12, "8" * 40, MG_HEAD, 1)
        with self.assertRaises(ValueError):
            self.read([self.page([a, b])])


if __name__ == "__main__":
    unittest.main(verbosity=2)
