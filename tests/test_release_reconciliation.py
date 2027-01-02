"""Source-only qualification matrix for release reconciliation.

All records in this file are synthetic test fixtures, not production evidence.
The tests use an independent canonical JSON digest implementation and never
contact a registry, Hugging Face, GitHub, or a deployment target.
"""

from __future__ import annotations

import base64
import copy
import hashlib
import json
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

import szl_release_reconciliation as srr


NOW = datetime(2026, 12, 25, 12, 0, tzinfo=timezone.utc)
REV_A = "a" * 40
REV_B = "b" * 40
HASH_A = "c" * 64
HASH_B = "d" * 64
PUBLISHER = "szl-holdings/a11oy-release"


def _digest(value):
    raw = json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


def _record_body(record):
    body = copy.deepcopy(record)
    verification = body.get("registry_verification", {})
    verification.pop("record_sha256", None)
    body["registry_verification"] = verification
    return body


def _seal(record):
    record["registry_verification"]["record_sha256"] = _digest(_record_body(record))
    return record


def make_record(service="a11oy", **overrides):
    record = {
        "registry_record_id": "registry:" + service,
        "service": service,
        "expected_revision": REV_A,
        "observed_revision": REV_A,
        "revision_relation": "same",
        "expected_artifact_sha256": HASH_A,
        "observed_artifact_sha256": HASH_A,
        "expected_publisher": PUBLISHER,
        "observed_publisher": PUBLISHER,
        "upstream_available": True,
        "build_green": True,
        "stages": {
            stage: {
                "state": "PASS",
                "revision": REV_A,
                "evidence_link": "https://github.com/szl-holdings/a11oy/blob/" + REV_A + "/evidence/" + stage + ".json",
            }
            for stage in srr.STAGES
        },
        "last_successful_verification_at": "2026-12-25T11:55:00Z",
        "observed_at": "2026-12-25T11:50:00Z",
        "expires_at": "2026-12-26T11:50:00Z",
        "evidence_link": "https://github.com/szl-holdings/a11oy/blob/main/evidence/release.json",
        "dependencies": [],
        "publication_receipts": [{
            "release_id": "release-1",
            "artifact_sha256": HASH_A,
            "publisher": PUBLISHER,
            "published_at": "2026-12-25T11:52:00Z",
        }],
        "rollback_migration_compatible": True,
        "proofs_verified": True,
        "accessibility": {
            "wcag_version": "2.2",
            "criteria": ["1.1.1", "1.4.3"],
            "automated_result": "PASS",
            "automated_evidence_link": "https://github.com/szl-holdings/a11oy/blob/" + REV_A + "/evidence/accessibility-automated.json",
            "manual_audit_link": "https://github.com/szl-holdings/a11oy/blob/" + REV_A + "/evidence/accessibility-manual.json",
            "monitoring_link": "https://github.com/szl-holdings/a11oy/blob/" + REV_A + "/evidence/accessibility-monitoring.json",
            "owner": "a11y-team",
            "approved_by": "accessibility-owner",
            "approved_at": "2026-12-25T11:54:00Z",
        },
        "provenance": {
            "commit_sha": REV_A,
            "artifact_sha256": HASH_A,
            "attestation": {
                "kind": "SLSA",
                "bundle_link": "https://github.com/szl-holdings/a11oy/blob/" + REV_A + "/evidence/provenance-bundle.json",
                "bundle_sha256": HASH_B,
                "workflow_run_link": "https://github.com/szl-holdings/a11oy/actions/runs/12345",
                "sbom_sha256": HASH_B,
            },
            "published_by": PUBLISHER,
            "published_at": "2026-12-25T11:52:00Z",
            "human_approved_by": "release-owner",
            "human_approved_at": "2026-12-25T11:53:00Z",
        },
        "approval": {
            "status": "APPROVED",
            "visibility": "public",
            "approved_by": "release-owner",
            "approved_at": "2026-12-25T11:00:00Z",
        },
        "registry_verification": {
            "status": "VERIFIED",
            "verified_by": "registry-verifier",
            "verified_at": "2026-12-25T11:55:00Z",
            "record_sha256": "",
        },
    }
    record.update(overrides)
    return _seal(record)


def make_envelope(records, *, records_digest=None):
    body = {
        "schema": srr.REGISTRY_SCHEMA,
        "registry_id": "synthetic-test-registry",
        "records_sha256": records_digest or _digest(records),
        "records": records,
    }
    payload = {
        "schema": srr.REGISTRY_PAYLOAD_SCHEMA,
        "body": body,
        "payload_digest": _digest(body),
    }
    raw = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return {
        "schema": srr.REGISTRY_ENVELOPE_SCHEMA,
        "envelope": {
            "payloadType": "application/json",
            "payload": base64.b64encode(raw).decode("ascii"),
            "signatures": [{"keyid": "synthetic-test-key"}],
        },
    }


def payload_for_records(records, **kwargs):
    """Write a synthetic signed envelope and exercise the real loader path."""
    outer = make_envelope(records)
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "registry.json"
        path.write_text(json.dumps(outer), encoding="utf-8")
        return srr.release_reconciliation_payload(
            registry_path=path,
            _verifier=verified_verifier,
            **kwargs,
        )


def verified_verifier(_envelope):
    """Test double for envelope orchestration; not a production verifier."""
    return {"checks": [
        {"check": "signature", "status": "VERIFIED"},
        {"check": "payload_digest", "status": "VERIFIED"},
        {"check": "hash_chain", "status": "UNAVAILABLE"},
    ]}


def unverified_verifier(_envelope):
    return {"checks": [
        {"check": "signature", "status": "UNSIGNED-LOCAL"},
        {"check": "payload_digest", "status": "VERIFIED"},
    ]}


class QualificationMatrixTests(unittest.TestCase):
    def reconcile(self, record):
        return srr.reconcile_release_record(record, now=NOW)

    def test_build_green_hf_old_is_publication_lag(self):
        result = self.reconcile(make_record(observed_revision=REV_B, revision_relation="older"))
        self.assertEqual(result["state"], "DEGRADED")
        self.assertEqual(result["reason_code"], "PUBLICATION_LAG")
        self.assertFalse(result["revision_match"])

    def test_explicitly_newer_revision_is_not_mislabeled_as_lag(self):
        result = self.reconcile(make_record(observed_revision=REV_B, revision_relation="newer"))
        self.assertEqual(result["state"], "DENIED")
        self.assertEqual(result["reason_code"], "RELEASE_CONFLICT")

    def test_correct_hf_revision_wrong_artifact_hash_is_integrity_failure(self):
        result = self.reconcile(make_record(observed_artifact_sha256=HASH_B))
        self.assertEqual(result["state"], "DEGRADED")
        self.assertEqual(result["reason_code"], "INTEGRITY_FAILURE")
        self.assertTrue(result["revision_match"])
        self.assertFalse(result["artifact_match"])

    def test_correct_artifact_upstream_unavailable_is_not_ready(self):
        result = self.reconcile(make_record(upstream_available=False))
        self.assertEqual(result["state"], "DEGRADED")
        self.assertEqual(result["reason_code"], "NOT_READY")

    def test_expired_registry_record_is_stale(self):
        result = self.reconcile(make_record(expires_at="2026-12-24T11:50:00Z"))
        self.assertEqual(result["state"], "STALE")
        self.assertEqual(result["reason_code"], "STALE")
        self.assertEqual(result["freshness"]["state"], "STALE")

    def test_unauthorized_publisher_is_denied(self):
        result = self.reconcile(make_record(observed_publisher="unauthorized-publisher"))
        self.assertEqual(result["state"], "DENIED")
        self.assertEqual(result["reason_code"], "DENIED")

    def test_replayed_successful_publication_has_no_duplicate_side_effect(self):
        receipts = [{
            "release_id": "release-1",
            "artifact_sha256": HASH_A,
            "publisher": PUBLISHER,
            "published_at": "2026-12-25T11:52:00Z",
        }] * 2
        record = make_record(publication_receipts=receipts)
        before = copy.deepcopy(record)
        first = self.reconcile(record)
        second = self.reconcile(record)
        self.assertEqual(first, second)
        self.assertEqual(record, before, "reconciliation must not mutate the registry record")
        self.assertEqual(first["state"], "PRODUCTION_READY")
        self.assertTrue(first["idempotency"]["duplicate_publication"])
        self.assertEqual(first["idempotency"]["side_effect"], "NONE")
        self.assertEqual(first["idempotency"]["replayed_release_ids"], ["release-1"])

    def test_volatile_only_difference_is_publication_lag_with_exact_fields(self):
        difference = {
            "field": "observed_hub_revision_before_binding",
            "existing": REV_B,
            "intended": REV_A,
        }
        result = self.reconcile(make_record(
            release_id="release-1",
            observed_release_id="release-1",
            publication_differences=[difference],
            release_identity_readback_verified=True,
            stable_content_match=True,
            exact_byte_readback_verified=False,
        ))
        self.assertEqual(result["state"], "DEGRADED")
        self.assertEqual(result["reason_code"], "PUBLICATION_LAG")
        self.assertEqual(result["publication"]["differences"], [difference])
        self.assertTrue(result["publication"]["volatile_only"])

    def test_same_release_stable_content_mismatch_is_integrity_failure(self):
        result = self.reconcile(make_record(
            stable_content_match=False,
            publication_differences=[{
                "field": "artifact_sha256",
                "existing": HASH_B,
                "intended": HASH_A,
            }],
        ))
        self.assertEqual(result["state"], "DEGRADED")
        self.assertEqual(result["reason_code"], "INTEGRITY_FAILURE")

    def test_different_release_identity_is_a_conflict(self):
        result = self.reconcile(make_record(
            expected_release_id="release-a",
            observed_release_id="release-b",
        ))
        self.assertEqual(result["state"], "DENIED")
        self.assertEqual(result["reason_code"], "RELEASE_CONFLICT")

    def test_malformed_release_conflict_is_unknown_without_differences(self):
        result = self.reconcile(make_record(release_conflict="yes"))
        self.assertEqual(result["state"], "UNKNOWN")
        self.assertEqual(result["reason_code"], "RELEASE_CONFLICT_UNKNOWN")

    def test_malformed_stable_content_match_is_unknown_without_differences(self):
        result = self.reconcile(make_record(stable_content_match="false"))
        self.assertEqual(result["state"], "UNKNOWN")
        self.assertEqual(result["reason_code"], "STABLE_CONTENT_UNKNOWN")

    def test_exact_byte_retry_is_idempotent_success(self):
        receipts = [{
            "release_id": "release-1",
            "artifact_sha256": HASH_A,
            "publisher": PUBLISHER,
            "published_at": "2026-12-25T11:52:00Z",
        }] * 2
        result = self.reconcile(make_record(
            release_id="release-1",
            publication_receipts=receipts,
            exact_byte_readback_verified=True,
            release_identity_readback_verified=True,
            stable_content_match=True,
        ))
        self.assertEqual(result["state"], "PRODUCTION_READY")
        self.assertTrue(result["publication"]["exact_byte_retry"])
        self.assertTrue(result["idempotency"]["exact_byte_retry"])
        self.assertEqual(result["idempotency"]["side_effect"], "NONE")

    def test_incompatible_rollback_migration_is_rollback_blocked(self):
        result = self.reconcile(make_record(rollback_migration_compatible=False))
        self.assertEqual(result["state"], "DEGRADED")
        self.assertEqual(result["reason_code"], "ROLLBACK_BLOCKED")
        self.assertEqual(result["rollback"]["state"], "ROLLBACK_BLOCKED")

    def test_all_proofs_verified_is_production_ready(self):
        result = self.reconcile(make_record())
        self.assertEqual(result["state"], "PRODUCTION_READY")
        self.assertEqual(result["reason_code"], "PRODUCTION_READY")
        self.assertEqual(result["age_seconds"], 600)
        self.assertEqual(result["last_successful_verification"], "2026-12-25T11:55:00Z")
        self.assertEqual(set(result["stages"]), set(srr.STAGES))
        self.assertTrue(all(stage["state"] == "PASS" for stage in result["stages"].values()))
        self.assertEqual(result["accessibility"]["state"], "PASS")
        self.assertEqual(result["provenance"]["state"], "PASS")

    def test_ready_requires_accessibility_evidence(self):
        record = make_record()
        record.pop("accessibility")
        _seal(record)
        result = self.reconcile(record)
        self.assertEqual(result["state"], "UNKNOWN")
        self.assertEqual(result["reason_code"], "VERIFICATION_INCOMPLETE")
        self.assertEqual(result["accessibility"]["state"], "UNKNOWN")

    def test_accessibility_failure_is_not_ready(self):
        record = make_record()
        record["accessibility"]["automated_result"] = "FAIL"
        _seal(record)
        result = self.reconcile(record)
        self.assertEqual(result["state"], "DEGRADED")
        self.assertEqual(result["reason_code"], "NOT_READY")
        self.assertEqual(result["accessibility"]["state"], "FAIL")

    def test_provenance_commit_mismatch_is_integrity_failure(self):
        record = make_record()
        record["provenance"]["commit_sha"] = REV_B
        _seal(record)
        result = self.reconcile(record)
        self.assertEqual(result["state"], "DEGRADED")
        self.assertEqual(result["reason_code"], "INTEGRITY_FAILURE")
        self.assertEqual(result["provenance"]["state"], "FAIL")

    def test_provenance_publisher_is_denied(self):
        record = make_record()
        record["provenance"]["published_by"] = "unauthorized-publisher"
        _seal(record)
        result = self.reconcile(record)
        self.assertEqual(result["state"], "DENIED")
        self.assertEqual(result["reason_code"], "DENIED")
        self.assertEqual(result["provenance"]["state"], "DENIED")

    def test_ready_requires_signed_provenance(self):
        record = make_record()
        record.pop("provenance")
        _seal(record)
        result = self.reconcile(record)
        self.assertEqual(result["state"], "UNKNOWN")
        self.assertEqual(result["reason_code"], "VERIFICATION_INCOMPLETE")
        self.assertEqual(result["provenance"]["state"], "UNKNOWN")

    def test_future_provenance_approval_is_unknown(self):
        record = make_record()
        record["provenance"]["human_approved_at"] = "2026-12-26T12:00:00Z"
        _seal(record)
        result = self.reconcile(record)
        self.assertEqual(result["state"], "UNKNOWN")
        self.assertEqual(result["reason_code"], "VERIFICATION_INCOMPLETE")
        self.assertEqual(result["provenance"]["state"], "UNKNOWN")

    def test_passing_stage_without_revision_is_unknown(self):
        stages = copy.deepcopy(make_record()["stages"])
        stages["BUILD"].pop("revision")
        result = self.reconcile(make_record(stages=stages))
        self.assertEqual(result["state"], "UNKNOWN")
        self.assertEqual(result["reason_code"], "VERIFICATION_INCOMPLETE")

    def test_stage_revision_mismatch_is_integrity_failure(self):
        stages = copy.deepcopy(make_record()["stages"])
        stages["DEPLOY"]["revision"] = REV_B
        result = self.reconcile(make_record(stages=stages))
        self.assertEqual(result["state"], "DEGRADED")
        self.assertEqual(result["reason_code"], "INTEGRITY_FAILURE")

    def test_equal_revisions_with_newer_relation_is_conflict(self):
        result = self.reconcile(make_record(revision_relation="newer"))
        self.assertEqual(result["state"], "DENIED")
        self.assertEqual(result["reason_code"], "RELEASE_CONFLICT")

    def test_mismatch_without_relation_is_unknown(self):
        result = self.reconcile(make_record(observed_revision=REV_B, revision_relation=None))
        self.assertEqual(result["state"], "UNKNOWN")
        self.assertEqual(result["reason_code"], "REVISION_RELATION_UNKNOWN")

    def test_equal_revisions_with_unknown_relation_are_not_ready(self):
        result = self.reconcile(make_record(revision_relation="bogus"))
        self.assertEqual(result["state"], "UNKNOWN")
        self.assertEqual(result["reason_code"], "REVISION_RELATION_UNKNOWN")

    def test_equal_revisions_without_relation_are_not_ready(self):
        result = self.reconcile(make_record(revision_relation=None))
        self.assertEqual(result["state"], "UNKNOWN")
        self.assertEqual(result["reason_code"], "REVISION_RELATION_UNKNOWN")

    def test_failed_detailed_proof_overrides_summary_true(self):
        result = self.reconcile(make_record(
            proofs_verified=True,
            proofs=[{"name": "verify", "verified": False}],
        ))
        self.assertEqual(result["state"], "DEGRADED")
        self.assertEqual(result["reason_code"], "VERIFICATION_INCOMPLETE")

    def test_malformed_detailed_proof_cannot_pass_with_string_false(self):
        result = self.reconcile(make_record(
            proofs_verified=True,
            proofs=[{"name": "verify", "verified": "false", "state": "PASS"}],
        ))
        self.assertEqual(result["state"], "DEGRADED")
        self.assertEqual(result["reason_code"], "VERIFICATION_INCOMPLETE")

    def test_unrecognized_detailed_proofs_cannot_be_discarded(self):
        for proofs in ([{"name": "verify", "state": "PENDING"}], {"verify": "false"}):
            with self.subTest(proofs=proofs):
                result = self.reconcile(make_record(
                    proofs_verified=True,
                    proofs=proofs,
                ))
                self.assertEqual(result["state"], "UNKNOWN")
                self.assertEqual(result["reason_code"], "VERIFICATION_INCOMPLETE")

    def test_contradictory_rollback_states_block(self):
        result = self.reconcile(make_record(
            rollback_migration_compatible=True,
            rollback={"migration_compatible": False},
        ))
        self.assertEqual(result["state"], "DEGRADED")
        self.assertEqual(result["reason_code"], "ROLLBACK_BLOCKED")

    def test_unknown_nested_rollback_state_is_not_compatible(self):
        result = self.reconcile(make_record(
            rollback_migration_compatible=True,
            rollback={"state": "UNKNOWN"},
        ))
        self.assertEqual(result["state"], "UNKNOWN")
        self.assertEqual(result["reason_code"], "ROLLBACK_STATUS_UNKNOWN")

    def test_missing_observation_is_unknown_not_ready(self):
        result = self.reconcile(make_record(observed_revision=None))
        self.assertEqual(result["state"], "UNKNOWN")
        self.assertEqual(result["reason_code"], "OBSERVED_REVISION_UNKNOWN")

    def test_ready_requires_stage_evidence_links(self):
        stages = copy.deepcopy(make_record()["stages"])
        stages["VERIFY"]["evidence_link"] = None
        result = self.reconcile(make_record(stages=stages))
        self.assertEqual(result["state"], "UNKNOWN")
        self.assertEqual(result["reason_code"], "VERIFICATION_INCOMPLETE")

    def test_ready_requires_last_successful_verification_timestamp(self):
        result = self.reconcile(make_record(last_successful_verification_at=None))
        self.assertEqual(result["state"], "UNKNOWN")
        self.assertEqual(result["reason_code"], "VERIFICATION_INCOMPLETE")

    def test_unverified_record_cannot_become_a_graph_node(self):
        record = make_record()
        record["registry_verification"]["status"] = "UNVERIFIED"
        result = self.reconcile(record)
        self.assertEqual(result["state"], "UNKNOWN")
        self.assertEqual(result["reason_code"], "REGISTRY_RECORD_UNVERIFIED")
        payload = payload_for_records([record], now=NOW)
        self.assertEqual(payload["graph"]["nodes"], [])
        self.assertEqual(payload["items"], [])


class RegistryAndPaginationTests(unittest.TestCase):
    def test_missing_registry_is_explicit_unknown(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "missing.json"
            registry = srr.load_verified_release_registry(path)
            payload = srr.release_reconciliation_payload(registry_path=path, now=NOW)
        self.assertEqual(registry["status"], "UNKNOWN")
        self.assertEqual(registry["reason_code"], "REGISTRY_UNAVAILABLE")
        self.assertEqual(payload["state"], "UNKNOWN")
        self.assertEqual(payload["items"], [])
        self.assertEqual(payload["graph"]["nodes"], [])
        self.assertTrue(payload["graph"]["verified_only"])

    def test_pagination_and_dependency_graph_use_only_verified_records(self):
        first = make_record("service-a")
        second = make_record("service-b", dependencies=["service-a"])
        third = make_record("service-c", dependencies=["service-missing"])
        payload = payload_for_records([first, second, third], now=NOW, limit=2, offset=1)
        self.assertEqual(payload["pagination"]["total"], 3)
        self.assertEqual(payload["pagination"]["count"], 2)
        self.assertFalse(payload["pagination"]["has_more"])
        self.assertEqual([item["service"] for item in payload["items"]], ["service-b", "service-c"])
        next_page = payload_for_records([first, second, third], now=NOW, limit=1, offset=1)
        self.assertTrue(next_page["pagination"]["has_more"])
        self.assertEqual([item["service"] for item in next_page["items"]], ["service-b"])
        self.assertEqual({node["id"] for node in payload["graph"]["nodes"]}, {"service-b", "service-c"})
        self.assertEqual(payload["graph"]["edges"], [])
        self.assertEqual(payload["graph"]["unresolved_dependencies"], [
            {"source": "service-b", "target": "service-a"},
            {"source": "service-c", "target": "service-missing"},
        ])
        self.assertEqual(payload["graph"]["scope"], "page")
        full_page = payload_for_records([first, second, third], now=NOW, limit=3, offset=0)
        self.assertIn({"source": "service-b", "target": "service-a"}, full_page["graph"]["edges"])
        self.assertEqual(full_page["graph"]["unresolved_dependencies"], [{"source": "service-c", "target": "service-missing"}])
        self.assertTrue(payload["graph"]["verified_only"])

    def test_overall_state_preserves_denied_stale_and_unknown(self):
        denied = payload_for_records([make_record("service-a"), make_record("service-b", observed_publisher="unauthorized")], now=NOW)
        self.assertEqual(denied["state"], "DENIED")
        self.assertEqual(denied["reason_code"], "DENIED")
        stale = payload_for_records([make_record("service-a"), make_record("service-b", expires_at="2026-12-24T00:00:00Z")], now=NOW)
        self.assertEqual(stale["state"], "STALE")
        unknown = payload_for_records([make_record("service-a"), make_record("service-b", observed_revision=None)], now=NOW)
        self.assertEqual(unknown["state"], "UNKNOWN")

    def test_payload_never_trusts_bare_records_or_verdict_strings(self):
        with self.assertRaises(TypeError):
            srr.release_reconciliation_payload(
                registry={"status": "VERIFIED", "records": [make_record()]},
                now=NOW,
            )
        outer = make_envelope([make_record()])
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "registry.json"
            path.write_text(json.dumps(outer), encoding="utf-8")
            payload = srr.release_reconciliation_payload(
                registry_path=path,
                now=NOW,
                _verifier=unverified_verifier,
            )
        self.assertEqual(payload["state"], "DENIED")
        self.assertEqual(payload["reason_code"], "REGISTRY_VERIFICATION_FAILED")
        self.assertEqual(payload["items"], [])
        self.assertEqual(payload["graph"]["nodes"], [])

    def test_duplicate_services_are_rejected_even_for_direct_payload_callers(self):
        payload = payload_for_records(
            [make_record("service-a"), make_record("service-a")],
            now=NOW,
        )
        self.assertEqual(payload["state"], "DENIED")
        self.assertEqual(payload["reason_code"], "REGISTRY_RECORD_INVALID")
        self.assertEqual(payload["graph"]["nodes"], [])

    def test_invalid_pagination_is_rejected(self):
        with self.assertRaises(ValueError):
            payload_for_records([], now=NOW, limit=0)
        with self.assertRaises(ValueError):
            payload_for_records([], now=NOW, offset=-1)

    def test_loader_accepts_only_verified_envelope_contract(self):
        record = make_record()
        outer = make_envelope([record])
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "registry.json"
            path.write_text(json.dumps(outer), encoding="utf-8")
            registry = srr.load_verified_release_registry(path, verifier=verified_verifier)
        self.assertEqual(registry["status"], "VERIFIED")
        self.assertEqual(registry["records"], [record])
        self.assertEqual(registry["registry_id"], "synthetic-test-registry")

    def test_loader_rejects_malformed_accessibility_evidence(self):
        record = make_record()
        record["accessibility"].pop("manual_audit_link")
        _seal(record)
        outer = make_envelope([record])
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "registry.json"
            path.write_text(json.dumps(outer), encoding="utf-8")
            registry = srr.load_verified_release_registry(path, verifier=verified_verifier)
        self.assertEqual(registry["status"], "DENIED")
        self.assertEqual(registry["reason_code"], "REGISTRY_RECORD_INVALID")

    def test_loader_denies_unsigned_envelope(self):
        outer = make_envelope([make_record()])
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "registry.json"
            path.write_text(json.dumps(outer), encoding="utf-8")
            registry = srr.load_verified_release_registry(path, verifier=unverified_verifier)
        self.assertEqual(registry["status"], "DENIED")
        self.assertEqual(registry["reason_code"], "REGISTRY_VERIFICATION_FAILED")
        self.assertEqual(registry["records"], [])

    def test_loader_rejects_missing_revision_relation(self):
        record = make_record()
        record.pop("revision_relation")
        _seal(record)
        outer = make_envelope([record])
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "registry.json"
            path.write_text(json.dumps(outer), encoding="utf-8")
            registry = srr.load_verified_release_registry(path, verifier=verified_verifier)
        self.assertEqual(registry["status"], "DENIED")
        self.assertEqual(registry["reason_code"], "REGISTRY_RECORD_INVALID")

    def test_loader_denies_record_digest_tampering(self):
        record = make_record()
        record["observed_revision"] = REV_B  # invalidate the sealed record digest
        outer = make_envelope([record])
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "registry.json"
            path.write_text(json.dumps(outer), encoding="utf-8")
            registry = srr.load_verified_release_registry(path, verifier=verified_verifier)
        self.assertEqual(registry["status"], "DENIED")
        self.assertEqual(registry["reason_code"], "REGISTRY_RECORD_INVALID")

    def test_loader_denies_snapshot_digest_mismatch(self):
        outer = make_envelope([make_record()], records_digest="0" * 64)
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "registry.json"
            path.write_text(json.dumps(outer), encoding="utf-8")
            registry = srr.load_verified_release_registry(path, verifier=verified_verifier)
        self.assertEqual(registry["status"], "DENIED")
        self.assertEqual(registry["reason_code"], "REGISTRY_DIGEST_MISMATCH")


if __name__ == "__main__":
    unittest.main()
