#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
# (c) 2026 Lutar, Stephen P. - SZL Holdings - ORCID 0009-0001-0110-4173
"""Governed operator lifecycle matrix: synthetic signed fixtures, no live writes."""
import base64
import hashlib
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
import sys

from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
import pytest

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))
from tools import execution_acceptance as acceptance  # noqa: E402
from tools import execution_operator_lifecycle as lifecycle  # noqa: E402

SOURCE = "a" * 40
RUNTIME = "b" * 40
BOOT = "boot-1234"
NOW = datetime(2026, 3, 1, tzinfo=timezone.utc)
ADMIN = "admin-secret-value"
TENANT = "tenant-alpha"
ORIGIN = acceptance.ORIGIN
CHALLENGE_TYPE = lifecycle.CHALLENGE_TYPE


def keypair():
    key = ec.generate_private_key(ec.SECP256R1())
    pem = key.public_key().public_bytes(serialization.Encoding.PEM,
                                        serialization.PublicFormat.SubjectPublicKeyInfo)
    return key, pem, hashlib.sha256(pem.strip()).hexdigest()


def pae(payload_type, body):
    kind = payload_type.encode("utf-8")
    return b"DSSEv1 " + str(len(kind)).encode() + b" " + kind + b" " + \
        str(len(body)).encode() + b" " + body


def sign(key, key_id, payload_type, payload):
    raw = acceptance.canonical(payload)
    signature = key.sign(pae(payload_type, raw), ec.ECDSA(hashes.SHA256()))
    return {"payloadType": payload_type, "payload": base64.b64encode(raw).decode(),
            "signatures": [{"keyid": key_id, "sig": base64.b64encode(signature).decode()}]}


class World:
    def __init__(self, *, source=SOURCE, boot=BOOT):
        self.approval_key, approval_pem, self.approval_id = keypair()
        self.runtime_key, runtime_pem, self.runtime_id = keypair()
        self.pins = {"schema": "szl.execution-authority-pins/v1",
                     "approval_public_pem": approval_pem.decode(),
                     "approval_key_id": self.approval_id,
                     "runtime_public_pem": runtime_pem.decode(),
                     "runtime_key_id": self.runtime_id}
        self.source = source
        self.boot = boot
        self.nonce = "c" * 64
        self.export_raw = acceptance.canonical({
            "schema": "szl.execution-observation-export/v1",
            "bundle": {"schema": "szl.execution-acceptance-bundle/v1", "plan": {}, "observations": []},
            "storage_acknowledgment": {"schema": "szl.state-restored-snapshot/v1"},
            "archive_only": False, "publication_eligible": False,
            "execution_authorized": False, "passive_probe_modified": False})
        self.run_allowed = True
        self.run_calls = 0
        self.client = FakeClient(self)

    def challenge_payload(self, *, tenant=TENANT, issued=NOW, expires=None):
        expires = expires or issued + timedelta(minutes=15)
        return {"schema": "szl.execution-observation-challenge/v1", "origin": ORIGIN,
                "source_revision": self.source, "runtime_revision": RUNTIME,
                "runtime_boot_id": self.boot, "run_nonce": self.nonce,
                "operator_reference": lifecycle.operator_reference(tenant),
                "issued_at": lifecycle.stamp(issued), "expires_at": lifecycle.stamp(expires),
                "approval_key_id": self.approval_id, "runtime_key_id": self.runtime_id,
                "execution_authorized": False}

    def series_status(self):
        return {"schema": "szl.series-a-status/v1", "source_revision": self.source,
                "runtime_boot_id": self.boot, "signing_key_source": lifecycle.SIGNING_KEY_SOURCE,
                "valid_until": lifecycle.stamp(NOW + timedelta(minutes=5)),
                "observed_at": lifecycle.stamp(NOW)}


class FakeClient:
    def __init__(self, world):
        self.world = world
        self.calls = []
        self.run_response = None
        self.export_response = None

    def get(self, url, admin_key=None, tenant=None):
        self.calls.append(("GET", url))
        world = self.world
        if url.endswith("/api/build-info"):
            return 200, acceptance.canonical({"build": {"revision": world.source}})
        if url.endswith("/series-a/status"):
            return 200, acceptance.canonical(world.series_status())
        if "/exports/" in url:
            raw = self.export_response if self.export_response is not None else world.export_raw
            return 200, raw
        return 404, b"{}"

    def post(self, url, admin_key=None, tenant=None, payload=None):
        self.calls.append(("POST", url))
        world = self.world
        if url.endswith("/challenge"):
            if not admin_key or not tenant:
                return 401, acceptance.canonical({"error": "OPERATOR_REQUIRED"})
            challenge = world.challenge_payload()
            receipt = sign(world.runtime_key, world.runtime_id, CHALLENGE_TYPE, challenge)
            return 200, acceptance.canonical({"challenge": challenge, "receipt": receipt,
                                              "execution_authorized": False})
        if url.endswith("/run"):
            if not world.run_allowed:
                return 409, acceptance.canonical({"error": "OBSERVATION_CANCELLED"})
            world.run_calls += 1
            raw = self.run_response if self.run_response is not None else world.export_raw
            return 200, raw
        return 404, b"{}"


def default_case_spec():
    limits = {"max_model_requests": 1, "max_output_tokens": 16, "max_elapsed_seconds": 5}
    simple = {"response_assertions": {"/status": "REAL"}, "readback_assertions": {"/status": "REAL"}}
    return {
        "policy-decide": {"body": {"request_id": "r1", "agent": "a", "lambda_value": 0.9,
                                   "signals": []}, "expected_status": 200, **simple},
        "policy-compliance": {"body": {"framework": "NIST"}, "expected_status": 200, **simple},
        "operator-ask": {"body": {"question": "q", "topic": "general"},
                         "expected_status": 200, **simple},
        "eval-run": {"body": {"model_id": "m", "suite": "s", "execution_mode": "live",
                              "execution_limits": dict(limits)}, "expected_status": 200, **simple},
        "agentloop-run": {"body": {"model_id": "m", "task": "t", "eval_suite": "s",
                                   "mode": "chat", "sandbox": False, "max_retries": 0,
                                   "consult_brain": False, "allocate_energy": False,
                                   "execution_limits": dict(limits)},
                          "expected_status": 200, **simple},
    }


def run_happy(world=None, journal_path=None, *, tenant=TENANT, spec=None):
    world = world or World()
    challenge = lifecycle.request(world.client, world.pins, SOURCE,
                                  admin_key=ADMIN, tenant=tenant, now=NOW)
    spec = spec or default_case_spec()
    plan = lifecycle.plan_template(challenge, spec, now=NOW)
    envelope = sign(world.approval_key, world.approval_id, acceptance.PLAN_TYPE, plan)
    journal = lifecycle.Journal(journal_path) if journal_path else None
    export, report = lifecycle.admit(world.client, world.pins, challenge, envelope,
                                     admin_key=ADMIN, tenant=tenant, expected_source=SOURCE,
                                     journal=journal, now=NOW)
    return world, challenge, plan, export, report


def code_of(exc):
    text = str(exc)
    assert text.isupper() and text.replace("_", "").isalnum(), text
    return text


def posts(world):
    return [call for call in world.client.calls if call[0] == "POST" and call[1].endswith("/run")]


def test_happy_path_signed_synthetic_fixture(tmp_path):
    world, challenge, plan, export, report = run_happy(journal_path=tmp_path / "journal.jsonl")
    assert challenge["run_nonce"] == world.nonce
    assert report["schema"] == lifecycle.PUBLICATION_SCHEMA
    assert report["run_nonce"] == world.nonce
    assert report["runtime_revision"] == RUNTIME and report["runtime_boot_id"] == BOOT
    assert report["execution_authorized"] is False
    assert export["archive_only"] is False
    assert world.run_calls == 1
    published = lifecycle.publish(report, tmp_path / "publication.json")
    value = json.loads(published.read_text())
    assert value["run_nonce"] == world.nonce
    assert ADMIN not in published.read_text() and TENANT not in published.read_text()


def test_absent_operator_refuses_before_any_request():
    world = World()
    with pytest.raises(lifecycle.LifecycleBlocked) as exc:
        lifecycle.admit(world.client, world.pins, world.challenge_payload(),
                        {"payloadType": acceptance.PLAN_TYPE, "payload": "", "signatures": []},
                        admin_key="", tenant=TENANT, expected_source=SOURCE, now=NOW)
    assert code_of(exc.value) == "OPERATOR_CREDENTIAL_REQUIRED"
    assert posts(world) == []


def test_credentials_refuse_missing_or_injected_values():
    with pytest.raises(lifecycle.LifecycleBlocked):
        lifecycle.credentials({lifecycle.OPERATOR_KEY_ENV: "", lifecycle.TENANT_ENV: "t"})
    with pytest.raises(lifecycle.LifecycleBlocked):
        lifecycle.credentials({lifecycle.OPERATOR_KEY_ENV: "a\r\nb", lifecycle.TENANT_ENV: "t"})
    with pytest.raises(lifecycle.LifecycleBlocked):
        lifecycle.credentials({lifecycle.OPERATOR_KEY_ENV: "same", lifecycle.TENANT_ENV: "same"})


def test_wrong_tenant_refuses_before_the_run_post():
    world = World()
    challenge = lifecycle.request(world.client, world.pins, SOURCE,
                                  admin_key=ADMIN, tenant=TENANT, now=NOW)
    plan = lifecycle.plan_template(challenge, default_case_spec(), now=NOW)
    envelope = sign(world.approval_key, world.approval_id, acceptance.PLAN_TYPE, plan)
    with pytest.raises(lifecycle.LifecycleBlocked) as exc:
        lifecycle.admit(world.client, world.pins, challenge, envelope,
                         admin_key=ADMIN, tenant="tenant-beta", expected_source=SOURCE, now=NOW)
    assert code_of(exc.value) == "TENANT_BINDING_CHANGED"
    assert posts(world) == []


def test_expired_approval_refuses_before_the_run_post():
    world = World()
    challenge = lifecycle.request(world.client, world.pins, SOURCE,
                                  admin_key=ADMIN, tenant=TENANT, now=NOW)
    spec = default_case_spec()
    plan = lifecycle.plan_template(challenge, spec, now=NOW - timedelta(minutes=20))
    envelope = sign(world.approval_key, world.approval_id, acceptance.PLAN_TYPE, plan)
    with pytest.raises(acceptance.EvidenceError) as exc:
        lifecycle.admit(world.client, world.pins, challenge, envelope,
                        admin_key=ADMIN, tenant=TENANT, expected_source=SOURCE, now=NOW)
    assert code_of(exc.value) == "PLAN_EXPIRED_OR_INVALID"
    assert posts(world) == []


def test_unsigned_or_foreign_authorization_never_admits():
    world = World()
    challenge = lifecycle.request(world.client, world.pins, SOURCE,
                                  admin_key=ADMIN, tenant=TENANT, now=NOW)
    plan = lifecycle.plan_template(challenge, default_case_spec(), now=NOW)
    stranger_key, _, stranger_id = keypair()
    envelope = sign(stranger_key, stranger_id, acceptance.PLAN_TYPE, plan)
    with pytest.raises(acceptance.EvidenceError):
        lifecycle.admit(world.client, world.pins, challenge, envelope,
                        admin_key=ADMIN, tenant=TENANT, expected_source=SOURCE, now=NOW)
    assert posts(world) == []


def test_replayed_nonce_is_refused_by_the_journal(tmp_path):
    journal = tmp_path / "journal.jsonl"
    run_happy(journal_path=journal)
    world = World()
    challenge = lifecycle.request(world.client, world.pins, SOURCE,
                                  admin_key=ADMIN, tenant=TENANT, now=NOW)
    plan = lifecycle.plan_template(challenge, default_case_spec(), now=NOW)
    envelope = sign(world.approval_key, world.approval_id, acceptance.PLAN_TYPE, plan)
    same_nonce = "c" * 64
    assert challenge["run_nonce"] == same_nonce
    with pytest.raises(lifecycle.LifecycleBlocked) as exc:
        lifecycle.admit(world.client, world.pins, challenge, envelope,
                        admin_key=ADMIN, tenant=TENANT, expected_source=SOURCE,
                        journal=lifecycle.Journal(journal), now=NOW)
    assert code_of(exc.value) == "NONCE_REPLAY_REFUSED"
    assert posts(world) == []


def test_source_movement_between_challenge_and_admission_refuses():
    world = World()
    challenge = lifecycle.request(world.client, world.pins, SOURCE,
                                  admin_key=ADMIN, tenant=TENANT, now=NOW)
    plan = lifecycle.plan_template(challenge, default_case_spec(), now=NOW)
    envelope = sign(world.approval_key, world.approval_id, acceptance.PLAN_TYPE, plan)
    world.source = "d" * 40
    with pytest.raises(lifecycle.LifecycleBlocked) as exc:
        lifecycle.admit(world.client, world.pins, challenge, envelope,
                        admin_key=ADMIN, tenant=TENANT, expected_source=SOURCE, now=NOW)
    assert code_of(exc.value) in ("SOURCE_MOVED", "PROCESS_IDENTITY_CHANGED")
    assert posts(world) == []


def test_storage_drift_changes_runtime_boot_identity():
    world = World()
    challenge = lifecycle.request(world.client, world.pins, SOURCE,
                                  admin_key=ADMIN, tenant=TENANT, now=NOW)
    plan = lifecycle.plan_template(challenge, default_case_spec(), now=NOW)
    envelope = sign(world.approval_key, world.approval_id, acceptance.PLAN_TYPE, plan)
    world.boot = "boot-9999"
    with pytest.raises(lifecycle.LifecycleBlocked) as exc:
        lifecycle.admit(world.client, world.pins, challenge, envelope,
                        admin_key=ADMIN, tenant=TENANT, expected_source=SOURCE, now=NOW)
    assert code_of(exc.value) == "RUNTIME_BOOT_CHANGED"
    assert posts(world) == []


def test_malformed_completed_export_refuses():
    world = World()
    challenge = lifecycle.request(world.client, world.pins, SOURCE,
                                  admin_key=ADMIN, tenant=TENANT, now=NOW)
    plan = lifecycle.plan_template(challenge, default_case_spec(), now=NOW)
    envelope = sign(world.approval_key, world.approval_id, acceptance.PLAN_TYPE, plan)
    world.client.run_response = b"not-json"
    with pytest.raises(lifecycle.LifecycleBlocked) as exc:
        lifecycle.admit(world.client, world.pins, challenge, envelope,
                        admin_key=ADMIN, tenant=TENANT, expected_source=SOURCE, now=NOW)
    assert code_of(exc.value) == "EXPORT_INVALID"
    world.client.run_response = acceptance.canonical(
        {"schema": "szl.execution-observation-export/v1", "bundle": {}, "storage_acknowledgment": {},
         "archive_only": False, "publication_eligible": False, "execution_authorized": True,
         "passive_probe_modified": False})
    with pytest.raises(lifecycle.LifecycleBlocked) as exc:
        lifecycle.admit(world.client, world.pins, challenge, envelope,
                        admin_key=ADMIN, tenant=TENANT, expected_source=SOURCE, now=NOW)
    assert code_of(exc.value) == "EXPORT_INVALID"


def test_export_readback_must_match_the_admitted_export():
    world = World()
    challenge = lifecycle.request(world.client, world.pins, SOURCE,
                                  admin_key=ADMIN, tenant=TENANT, now=NOW)
    plan = lifecycle.plan_template(challenge, default_case_spec(), now=NOW)
    envelope = sign(world.approval_key, world.approval_id, acceptance.PLAN_TYPE, plan)
    world.client.export_response = acceptance.canonical(
        {"schema": "szl.execution-observation-export/v1", "bundle": {}, "storage_acknowledgment": {},
         "archive_only": False, "publication_eligible": False, "execution_authorized": False,
         "passive_probe_modified": False})
    with pytest.raises(lifecycle.LifecycleBlocked) as exc:
        lifecycle.admit(world.client, world.pins, challenge, envelope,
                        admin_key=ADMIN, tenant=TENANT, expected_source=SOURCE, now=NOW)
    assert code_of(exc.value) == "EXPORT_MISMATCH"


def test_challenge_receipt_must_verify_against_pinned_runtime_key():
    world = World()
    stranger_key, _, _ = keypair()
    challenge = world.challenge_payload()
    world.client.calls.clear()

    class BadReceiptClient(FakeClient):
        def post(self, url, admin_key=None, tenant=None, payload=None):
            self.calls.append(("POST", url))
            if url.endswith("/challenge"):
                receipt = sign(stranger_key, world.runtime_id, CHALLENGE_TYPE, challenge)
                return 200, acceptance.canonical({"challenge": challenge, "receipt": receipt,
                                                  "execution_authorized": False})
            return super().post(url, admin_key=admin_key, tenant=tenant, payload=payload)

    world.client = BadReceiptClient(world)
    with pytest.raises(acceptance.EvidenceError) as exc:
        lifecycle.request(world.client, world.pins, SOURCE, admin_key=ADMIN, tenant=TENANT, now=NOW)
    assert code_of(exc.value) in ("SIGNER_MISMATCH", "SIGNATURE_INVALID")


def test_publication_file_is_write_once(tmp_path):
    world, _, _, _, report = run_happy()
    lifecycle.publish(report, tmp_path / "p.json")
    with pytest.raises(lifecycle.LifecycleBlocked) as exc:
        lifecycle.publish(report, tmp_path / "p.json")
    assert code_of(exc.value) == "PUBLICATION_ALREADY_EXISTS"


def test_plan_window_cannot_exceed_the_challenge():
    world = World()
    challenge = lifecycle.request(world.client, world.pins, SOURCE,
                                  admin_key=ADMIN, tenant=TENANT, now=NOW)
    with pytest.raises(lifecycle.LifecycleBlocked) as exc:
        lifecycle.plan_template(challenge, default_case_spec(), now=NOW,
                                validity=timedelta(minutes=30))
    assert code_of(exc.value) == "PLAN_WINDOW_EXCEEDS_CHALLENGE"


def test_case_spec_must_cover_exactly_five_contracts():
    world = World()
    challenge = lifecycle.request(world.client, world.pins, SOURCE,
                                  admin_key=ADMIN, tenant=TENANT, now=NOW)
    spec = default_case_spec()
    spec.pop("operator-ask")
    with pytest.raises(lifecycle.LifecycleBlocked) as exc:
        lifecycle.plan_template(challenge, spec, now=NOW)
    assert code_of(exc.value) == "COMPLETE_CASE_SPEC_REQUIRED"
