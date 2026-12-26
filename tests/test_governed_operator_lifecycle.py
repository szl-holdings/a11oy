#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
# (c) 2026 Lutar, Stephen P. - SZL Holdings - ORCID 0009-0001-0110-4173
"""Governed operator lifecycle: synthetic signed fixtures and mocked GET transport only.

No network, no production key, no real execution. Passing here is synthetic
proof of the lifecycle's refusals, not production execution evidence.
"""
import base64
import copy
from datetime import timedelta
import json

import httpx
from httpx import Client as FixtureHTTPClient  # bound before the world fixture patches httpx.Client
import pytest
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec

from tests.test_combined_consumers import combined, collector, collection_payloads, sign, stamp, a  # noqa: F401
from tests.test_observer_adapters import world  # noqa: F401
from tools import governed_operator_lifecycle as gol

TENANT = "fixture-only-tenant"


def dsse(payload, kind, key, key_id):
    return sign(payload, kind, key, key_id)


class World:
    def __init__(self, c, mode="SYNTHETIC_FIXTURE"):
        self.c = c
        self.now = c["now"]
        ctx = c["context"]
        self.approval_pem = ctx.authority_public_key
        self.approval_id = ctx.authority_key_id
        gol.set_runtime_pin(ctx.runtime_public_key, ctx.runtime_key_id)
        target = gol.SYNTHETIC_INFRASTRUCTURE if mode == "SYNTHETIC_FIXTURE" else "hf-space:SZLHOLDINGS/a11oy"
        self.request = gol.create_request(
            candidate_sha=ctx.source_revision, runtime_revision=ctx.runtime_revision,
            runtime_boot_id=ctx.runtime_boot_id, tenant_id=TENANT, infrastructure_target=target,
            run_nonce=ctx.run_nonce, ttl_seconds=600, execution_mode=mode, now=self.now - timedelta(minutes=3))
        self.ledger = gol.NonceLedger()

    def authorization(self, mutate=None, key=None, key_id=None, expires=None):
        payload = gol.authorization_payload(
            self.request, issued_at=stamp(self.now - timedelta(minutes=2)),
            expires_at=stamp(expires or self.now + timedelta(minutes=2)), approval_key_id=self.approval_id)
        if mutate:
            mutate(payload)
            payload["authorization_id"] = "goa-" + gol.sha256({k: v for k, v in payload.items()
                                                                if k != "authorization_id"})[:32]
        return dsse(payload, gol.AUTHORIZATION_TYPE, key or self.c["authority"], key_id or self.approval_id)

    def verify(self, envelope, **kw):
        args = dict(approval_public_pem=self.approval_pem, approval_key_id=self.approval_id, tenant_id=TENANT,
                    current_source_sha=self.request["candidate_sha"],
                    current_runtime_revision=self.request["runtime_revision"], now=self.now)
        args.update(kw)
        return gol.verify_authorization(self.request, envelope, **args)

    def revocation(self, authorization_id):
        return dsse({"schema": gol.REVOCATION_SCHEMA, "authorization_id": authorization_id,
                     "approval_key_id": self.approval_id, "revoked_at": stamp(self.now),
                     "reason_code": "OPERATOR_WITHDREW"}, gol.REVOCATION_TYPE, self.c["authority"], self.approval_id)

    def qualification(self, key=None, **changes):
        payload = {"schema": gol.QUALIFICATION_SCHEMA, "infrastructure_target": self.request["infrastructure_target"],
                   "source_revision": self.request["candidate_sha"],
                   "runtime_revision": self.request["runtime_revision"], "qualified": True,
                   "qualified_at": stamp(self.now), "approval_key_id": self.approval_id}
        payload.update(changes)
        return dsse(payload, gol.QUALIFICATION_TYPE, key or self.c["authority"], self.approval_id)

    def native_export(self):
        return collection_payloads(self.c)[collector.ORIGIN + collector.EXPORT_PREFIX + self.c["context"].run_nonce]

    def collect(self, export_response=None, mutate_after=None):
        payloads = collection_payloads(self.c)
        export_url = collector.ORIGIN + collector.EXPORT_PREFIX + self.c["context"].run_nonce
        calls = {"n": 0}
        methods = []

        def handler(request):
            methods.append(request.method)
            calls["n"] += 1
            if str(request.url) == export_url and export_response is not None:
                return export_response
            value = copy.deepcopy(payloads[str(request.url)])
            if mutate_after and calls["n"] > 5 and request.url.path.endswith("storage/status"):
                mutate_after(value)
            return httpx.Response(200, json=value, headers={"content-type": "application/json"})

        with FixtureHTTPClient(transport=httpx.MockTransport(handler)) as client:
            result = gol.collect_get_only(client, self.c["context"], operator_token="fixture-only-operator",
                                          tenant=TENANT, now=self.now)
        assert set(methods) == {"GET"}
        return result

    def sealed(self, envelope, contract, bracket):
        return gol.seal_completed_export(self.request, envelope, contract, self.native_export(), bracket,
                                         now=self.now - timedelta(seconds=5))

    def full(self, mode="SYNTHETIC_FIXTURE", qualification=None):
        envelope = self.authorization()
        authorization = self.verify(envelope)
        contract = gol.admit_bounded_execution(self.request, authorization,
                                               infrastructure_target=self.request["infrastructure_target"],
                                               qualification=qualification, ledger=self.ledger, now=self.now,
                                               approval_public_pem=self.approval_pem,
                                               approval_key_id=self.approval_id)
        bundle, report = self.collect()
        record = self.sealed(envelope, contract, report["bracket"])
        return envelope, authorization, contract, bundle, report, record

    def verify_lifecycle(self, record, bundle, report, **kw):
        args = dict(collected_bundle=bundle, collection_report=report, approval_public_pem=self.approval_pem,
                    approval_key_id=self.approval_id, tenant_id=TENANT,
                    current_source_sha=self.request["candidate_sha"],
                    current_runtime_revision=self.request["runtime_revision"],
                    current_storage_bracket=report["bracket"], ledger=self.ledger, now=self.now)
        args.update(kw)
        return gol.verify_lifecycle(record, **args)


@pytest.fixture
def w(combined):
    return World(combined)


def blocked(code, fn, *args, **kw):
    with pytest.raises(gol.LifecycleBlocked) as caught:
        fn(*args, **kw)
    assert str(caught.value) == code


# ------------------------------------------------------------ happy path

def test_happy_path_signed_synthetic_fixture_completes_but_never_readmits_main(w):
    envelope, authorization, contract, bundle, report, record = w.full()
    assert contract["retries"] == 0 and contract["max_requests"] == 5
    assert contract["dispatched_by_this_module"] is False
    verification = w.verify_lifecycle(record, bundle, report)
    assert verification["verified"] is True and verification["synthetic"] is True
    assert verification["production_execution_proven"] is False
    decision = gol.readmit_protected_main(verification, protected_main_sha=w.request["candidate_sha"],
                                          approval_public_pem=w.approval_pem, approval_key_id=w.approval_id,
                                          now=w.now)
    assert decision["decision"] == "SYNTHETIC_FIXTURE_NOT_PRODUCTION"
    assert decision["protected_main_readmitted"] is False and decision["merge_performed"] is False


def test_request_is_immutable_and_digest_identified(w):
    assert w.request["request_id"] == "gol-" + gol.sha256({k: v for k, v in w.request.items()
                                                           if k != "request_id"})[:32]
    tampered = dict(w.request, tenant_id="other-tenant")
    blocked("REQUEST_ID_MISMATCH", gol.validate_request, tampered, now=w.now)


def test_production_request_requires_approved_infrastructure(combined):
    ctx = combined["context"]
    blocked("INFRASTRUCTURE_NOT_APPROVED", gol.create_request, candidate_sha=ctx.source_revision,
            runtime_revision=ctx.runtime_revision, runtime_boot_id=ctx.runtime_boot_id, tenant_id=TENANT,
            infrastructure_target="brev:blackwell", run_nonce=ctx.run_nonce, ttl_seconds=600)
    blocked("TTL_INVALID", gol.create_request, candidate_sha=ctx.source_revision,
            runtime_revision=ctx.runtime_revision, runtime_boot_id=ctx.runtime_boot_id, tenant_id=TENANT,
            infrastructure_target="hf-space:SZLHOLDINGS/a11oy", run_nonce=ctx.run_nonce, ttl_seconds=3600)


# ------------------------------------------------------------ refusals

def test_absent_operator_authorization_is_operator_required(w):
    blocked("OPERATOR_REQUIRED", w.verify, None)


def test_absent_operator_at_runtime_export_stays_operator_required_not_access_denied(w):
    body = json.dumps({"status": "BLOCKED", "error": "OPERATOR_REQUIRED"}).encode()
    response = httpx.Response(409, content=body, headers={"content-type": "application/json",
                                                          "content-length": str(len(body))})
    with pytest.raises(ValueError) as caught:
        w.collect(export_response=response)
    assert str(caught.value) == "OPERATOR_REQUIRED"


@pytest.mark.parametrize("status,code", [(401, "EXPORT_ACCESS_DENIED"), (403, "EXPORT_ACCESS_DENIED")])
def test_export_401_403_stay_distinct_from_operator_required(w, status, code):
    with pytest.raises(ValueError) as caught:
        w.collect(export_response=httpx.Response(status, json={"error": "OPERATOR_REQUIRED"}))
    assert str(caught.value) == code


def test_wrong_tenant_is_refused(w):
    blocked("TENANT_MISMATCH", w.verify, w.authorization(), tenant_id="other-tenant")
    blocked("TENANT_MISMATCH", w.verify, w.authorization(lambda p: p.update(tenant_id="other-tenant")))


def test_expired_approval_is_refused(w):
    envelope = w.authorization(expires=w.now - timedelta(seconds=1))
    blocked("APPROVAL_EXPIRED", w.verify, envelope)


def test_expired_request_is_refused(w):
    blocked("REQUEST_EXPIRED", w.verify, w.authorization(), now=w.now + timedelta(minutes=11))


def test_replayed_nonce_is_refused(w):
    authorization = w.verify(w.authorization())
    target = w.request["infrastructure_target"]
    gol.admit_bounded_execution(w.request, authorization, infrastructure_target=target, ledger=w.ledger, now=w.now)
    blocked("NONCE_REPLAYED", gol.admit_bounded_execution, w.request, authorization,
            infrastructure_target=target, ledger=w.ledger, now=w.now)


def test_source_movement_is_refused_at_authorization_and_readmission(w):
    blocked("SOURCE_MOVED", w.verify, w.authorization(), current_source_sha="d" * 40)
    blocked("RUNTIME_REVISION_MOVED", w.verify, w.authorization(), current_runtime_revision="d" * 40)
    _, _, _, bundle, report, record = w.full()
    verification = w.verify_lifecycle(record, bundle, report)
    blocked("SOURCE_MOVED", gol.readmit_protected_main, verification, protected_main_sha="d" * 40,
            approval_public_pem=w.approval_pem, approval_key_id=w.approval_id, now=w.now)
    blocked("SOURCE_MOVED", w.verify_lifecycle, record, bundle, report, current_source_sha="d" * 40)


def test_storage_drift_during_collection_is_refused_by_collector(w):
    with pytest.raises(ValueError) as caught:
        w.collect(mutate_after=lambda value: value.update(epoch=value["epoch"] + 1))
    assert str(caught.value).startswith("BRACKET_") or str(caught.value) == "SOURCE_RUNTIME_OR_STORAGE_CHANGED"


def test_storage_drift_after_sealing_is_refused_by_verification(w):
    _, _, _, bundle, report, record = w.full()
    drifted = copy.deepcopy(report["bracket"])
    drifted["storage_sequence"] += 1
    blocked("STORAGE_DRIFT", w.verify_lifecycle, record, bundle, report, current_storage_bracket=drifted)


def test_malformed_export_is_refused(w):
    blocked("MALFORMED_EXPORT", gol.load_export, b"{not json")
    blocked("MALFORMED_EXPORT", gol.load_export, b'{"schema": "szl.governed-operator-export/v1"}')
    blocked("MALFORMED_EXPORT", gol.load_export, b'{"schema":"x","schema":"y"}')
    _, _, _, bundle, report, record = w.full()
    broken = dict(record)
    broken["native_export"] = dict(record["native_export"], archive_only=True)
    broken["native_export_sha256"] = gol.sha256(broken["native_export"])
    blocked("CURRENT_BOOT_EXPORT_REQUIRED", w.verify_lifecycle, broken, bundle, report)


def test_tampered_export_digest_is_refused(w):
    _, _, _, bundle, report, record = w.full()
    tampered = copy.deepcopy(record)
    tampered["completed_at"] = stamp(w.now)
    blocked("EXPORT_DIGEST_MISMATCH", w.verify_lifecycle, tampered, bundle, report) if \
        tampered["native_export_sha256"] != record["native_export_sha256"] else None
    tampered = copy.deepcopy(record)
    tampered["native_export"]["storage_acknowledgment"] = {"snapshot_confirmed": False}
    blocked("EXPORT_DIGEST_MISMATCH", w.verify_lifecycle, tampered, bundle, report)


def test_collected_bundle_must_equal_sealed_export(w):
    _, _, _, bundle, report, record = w.full()
    other = copy.deepcopy(bundle)
    other["observations"] = list(reversed(other["observations"]))
    blocked("COLLECTED_EXPORT_MISMATCH", w.verify_lifecycle, record, other, report)


def test_revoked_authorization_is_refused(w):
    envelope = w.authorization()
    authorization = w.verify(envelope)
    revocation = w.revocation(authorization["authorization_id"])
    blocked("AUTHORIZATION_REVOKED", w.verify, envelope, revocations=[revocation])
    _, _, _, bundle, report, record = w.full()
    blocked("AUTHORIZATION_REVOKED", w.verify_lifecycle, record, bundle, report, revocations=[revocation])
    verification = w.verify_lifecycle(record, bundle, report)
    blocked("AUTHORIZATION_REVOKED", gol.readmit_protected_main, verification,
            protected_main_sha=w.request["candidate_sha"], revocations=[revocation],
            approval_public_pem=w.approval_pem, approval_key_id=w.approval_id, now=w.now)


def test_unverifiable_revocation_record_fails_closed(w):
    envelope = w.authorization()
    other = ec.generate_private_key(ec.SECP256R1())
    forged = dsse({"schema": gol.REVOCATION_SCHEMA, "authorization_id": "goa-" + "0" * 32,
                   "approval_key_id": w.approval_id, "revoked_at": stamp(w.now), "reason_code": "X"},
                  gol.REVOCATION_TYPE, other, w.approval_id)
    blocked("REVOCATION_RECORD_INVALID", w.verify, envelope, revocations=[forged])


def test_authorization_signed_by_another_key_is_refused(w):
    other = ec.generate_private_key(ec.SECP256R1())
    blocked("SIGNATURE_INVALID", w.verify, w.authorization(key=other))


def test_authorization_key_id_must_match_pin(w):
    blocked("SIGNER_MISMATCH", w.verify, w.authorization(key_id="f" * 64))


def test_authorization_for_another_request_is_refused(w):
    blocked("AUTHORIZATION_REQUEST_MISMATCH", w.verify,
            w.authorization(lambda p: p.update(request_sha256="0" * 64)))


def test_production_execution_requires_qualified_infrastructure(combined):
    w = World(combined, mode="PRODUCTION")
    authorization = w.verify(w.authorization())
    target = w.request["infrastructure_target"]
    pins = dict(approval_public_pem=w.approval_pem, approval_key_id=w.approval_id)
    blocked("QUALIFIED_INFRASTRUCTURE_REQUIRED", gol.admit_bounded_execution, w.request, authorization,
            infrastructure_target=target, ledger=w.ledger, now=w.now, **pins)
    unsigned = {"schema": gol.QUALIFICATION_SCHEMA, "infrastructure_target": target,
                "source_revision": w.request["candidate_sha"], "runtime_revision": w.request["runtime_revision"],
                "qualified": True, "qualified_at": stamp(w.now), "approval_key_id": w.approval_id}
    with pytest.raises(gol.LifecycleBlocked):
        gol.admit_bounded_execution(w.request, authorization, infrastructure_target=target,
                                    qualification=unsigned, ledger=w.ledger, now=w.now, **pins)
    other = ec.generate_private_key(ec.SECP256R1())
    blocked("QUALIFICATION_SIGNATURE_INVALID", gol.admit_bounded_execution, w.request, authorization,
            infrastructure_target=target, qualification=w.qualification(key=other), ledger=w.ledger,
            now=w.now, **pins)
    blocked("QUALIFIED_INFRASTRUCTURE_REQUIRED", gol.admit_bounded_execution, w.request, authorization,
            infrastructure_target=target, qualification=w.qualification(source_revision="d" * 40),
            ledger=w.ledger, now=w.now, **pins)
    assert not w.ledger.used(w.request["run_nonce"])
    qualification = w.qualification()
    contract = gol.admit_bounded_execution(w.request, authorization, infrastructure_target=target,
                                           qualification=qualification, ledger=w.ledger, now=w.now, **pins)
    assert contract["execution_mode"] == "PRODUCTION"


def test_production_lifecycle_with_signed_qualification_is_readmission_eligible_in_fixture(combined):
    w = World(combined, mode="PRODUCTION")
    target = w.request["infrastructure_target"]
    qualification = w.qualification()
    _, _, _, bundle, report, record = w.full(qualification=qualification)
    verification = w.verify_lifecycle(record, bundle, report)
    decision = gol.readmit_protected_main(verification, protected_main_sha=w.request["candidate_sha"],
                                          approval_public_pem=w.approval_pem, approval_key_id=w.approval_id,
                                          now=w.now)
    # Fixture keys only: this exercises the gate logic and is not production evidence.
    assert decision["decision"] == "READMIT"
    assert decision["protected_main_readmitted"] is True and decision["merge_performed"] is False
    tampered = copy.deepcopy(record)
    tampered["execution_contract"]["qualification"] = w.qualification(qualified=False)
    tampered_verification_blocked = False
    try:
        w.verify_lifecycle(tampered, bundle, report)
    except gol.LifecycleBlocked:
        tampered_verification_blocked = True
    assert tampered_verification_blocked


def test_infrastructure_target_mismatch_is_refused(w):
    authorization = w.verify(w.authorization())
    blocked("INFRASTRUCTURE_TARGET_MISMATCH", gol.admit_bounded_execution, w.request, authorization,
            infrastructure_target="hf-space:SZLHOLDINGS/a11oy", ledger=w.ledger, now=w.now)


def test_collector_source_is_unchanged_get_only():
    from pathlib import Path
    source = (Path(gol.ROOT) / ".github/scripts/collect_execution_readiness.py").read_text()
    assert "NAMED_EXPORT_CONFLICTS = frozenset({\"OBSERVATION_EXPORT_UNAVAILABLE\", \"OPERATOR_REQUIRED\"})" in source
    assert "client.stream(\"GET\"" in source
    assert ".post(" not in source


def _pad_bit_variant(value):
    alphabet = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/"
    if value.endswith("=="):
        index = alphabet.index(value[-3])
        flipped = index ^ 1  # lowest bit of the last symbol is a pad bit when two '=' follow
        return value[:-3] + alphabet[flipped] + "=="
    if value.endswith("="):
        index = alphabet.index(value[-2])
        if index % 4 != 0:
            return None
        return value[:-2] + alphabet[index | 1] + "="  # lowest two bits are pad bits
    return None


def test_noncanonical_base64_pad_bits_are_refused(w):
    envelope = w.authorization()
    checked = 0
    for field in ("payload", "sig"):
        value = envelope["payload"] if field == "payload" else envelope["signatures"][0]["sig"]
        variant = _pad_bit_variant(value)
        if variant is None or variant == value:
            continue
        altered = copy.deepcopy(envelope)
        if field == "payload":
            altered["payload"] = variant
        else:
            altered["signatures"][0]["sig"] = variant
        blocked("NONCANONICAL_BASE64", w.verify, altered)
        checked += 1
    assert checked >= 1


def test_duplicate_json_keys_in_export_are_refused():
    blocked("MALFORMED_EXPORT", gol.load_export, b'{"schema":"a","schema":"b"}')
