#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
# (c) 2026 Lutar, Stephen P. - SZL Holdings - ORCID 0009-0001-0110-4173
"""Governed operator lifecycle: synthetic signed fixtures and mocked GET transport only.

No network, no production key, no real execution. Passing here is synthetic
proof of the lifecycle's refusals, not production execution evidence.
"""
import base64
import copy
import multiprocessing
import sqlite3
import tempfile
from datetime import timedelta
import json
from pathlib import Path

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
        # PRODUCTION admission requires the durable ledger; fixtures stay in memory.
        if mode == "PRODUCTION":
            self.ledger = gol.SqliteNonceLedger(Path(tempfile.mkdtemp(prefix="gol-nonce-")) / "nonces.sqlite")
        else:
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

    def pins(self):
        return dict(approval_public_pem=self.approval_pem, approval_key_id=self.approval_id, tenant_id=TENANT,
                    current_source_sha=self.request["candidate_sha"],
                    current_runtime_revision=self.request["runtime_revision"])

    def admit(self, envelope, *, ledger=None, **kw):
        args = dict(infrastructure_target=self.request["infrastructure_target"],
                    ledger=self.ledger if ledger is None else ledger, now=self.now, **self.pins())
        args.update(kw)
        return gol.admit_bounded_execution(self.request, envelope, **args)

    def readmit(self, record, bundle, report, **kw):
        args = dict(collected_bundle=bundle, collection_report=report,
                    protected_main_sha=self.request["candidate_sha"],
                    current_storage_bracket=report["bracket"] if type(report) is dict else None,
                    ledger=self.ledger, now=self.now, **self.pins())
        args.update(kw)
        return gol.readmit_protected_main(record, **args)

    def sealed(self, envelope, contract, bracket):
        return gol.seal_completed_export(self.request, envelope, contract, self.native_export(), bracket,
                                         now=self.now - timedelta(seconds=5))

    def full(self, mode="SYNTHETIC_FIXTURE", qualification=None):
        envelope = self.authorization()
        authorization = self.verify(envelope)
        contract = self.admit(envelope, qualification=qualification)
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
    decision = w.readmit(record, bundle, report)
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
    envelope = w.authorization()
    target = w.request["infrastructure_target"]
    w.admit(envelope)
    blocked("NONCE_REPLAYED", w.admit, envelope)


def test_source_movement_is_refused_at_authorization_and_readmission(w):
    blocked("SOURCE_MOVED", w.verify, w.authorization(), current_source_sha="d" * 40)
    blocked("RUNTIME_REVISION_MOVED", w.verify, w.authorization(), current_runtime_revision="d" * 40)
    _, _, _, bundle, report, record = w.full()
    verification = w.verify_lifecycle(record, bundle, report)
    blocked("SOURCE_MOVED", w.readmit, record, bundle, report, protected_main_sha="d" * 40)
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
    blocked("AUTHORIZATION_REVOKED", w.readmit, record, bundle, report, revocations=[revocation])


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
    envelope = w.authorization()
    target = w.request["infrastructure_target"]
    blocked("QUALIFIED_INFRASTRUCTURE_REQUIRED", w.admit, envelope)
    unsigned = {"schema": gol.QUALIFICATION_SCHEMA, "infrastructure_target": target,
                "source_revision": w.request["candidate_sha"], "runtime_revision": w.request["runtime_revision"],
                "qualified": True, "qualified_at": stamp(w.now), "approval_key_id": w.approval_id}
    with pytest.raises(gol.LifecycleBlocked):
        w.admit(envelope, qualification=unsigned)
    other = ec.generate_private_key(ec.SECP256R1())
    blocked("QUALIFICATION_SIGNATURE_INVALID", w.admit, envelope, qualification=w.qualification(key=other))
    blocked("QUALIFIED_INFRASTRUCTURE_REQUIRED", w.admit, envelope,
            qualification=w.qualification(source_revision="d" * 40))
    assert not w.ledger.used(w.request["run_nonce"])
    qualification = w.qualification()
    contract = w.admit(envelope, qualification=qualification)
    assert contract["execution_mode"] == "PRODUCTION"


def test_production_lifecycle_with_signed_qualification_is_readmission_eligible_in_fixture(combined):
    w = World(combined, mode="PRODUCTION")
    target = w.request["infrastructure_target"]
    qualification = w.qualification()
    _, _, _, bundle, report, record = w.full(qualification=qualification)
    verification = w.verify_lifecycle(record, bundle, report)
    decision = w.readmit(record, bundle, report)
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
    blocked("INFRASTRUCTURE_TARGET_MISMATCH", w.admit, w.authorization(),
            infrastructure_target="hf-space:SZLHOLDINGS/a11oy")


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
    # ECDSA signatures are variable-length DER, so one envelope may carry no "="
    # padding at all. Re-sign (fresh random nonce each time) until a pad-bit
    # variant exists, so the check is never vacuous.
    for _ in range(64):
        if any(_pad_bit_variant(v) not in (None, v)
               for v in (envelope["payload"], envelope["signatures"][0]["sig"])):
            break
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


# ------------------------------------------- Amaru review blockers (regression)

def _forged_authorization(w):
    # Amaru probe: unsigned dict that merely looks like a verified authorization.
    return {"decision": "AUTHORIZE", "expires_at": stamp(w.now + timedelta(minutes=2)),
            "infrastructure_target": w.request["infrastructure_target"], "authorization_id": "goa-" + "0" * 32}


def test_admit_rejects_forged_unsigned_authorization_dict(w):
    forged = _forged_authorization(w)
    with pytest.raises(gol.LifecycleBlocked):
        w.admit(forged)
    # A genuinely verified payload dict is still not a signed envelope.
    verified = w.verify(w.authorization())
    blocked("SIGNED_AUTHORIZATION_ENVELOPE_REQUIRED", w.admit, verified)
    blocked("OPERATOR_REQUIRED", w.admit, None)
    assert not w.ledger.used(w.request["run_nonce"])
    w.admit(w.authorization())
    assert w.ledger.used(w.request["run_nonce"])


def test_admit_rejects_tampered_or_untrusted_authorization_envelope(w):
    envelope = w.authorization()
    tampered = copy.deepcopy(envelope)
    payload = json.loads(base64.b64decode(tampered["payload"]))
    payload["expires_at"] = stamp(w.now + timedelta(minutes=5))
    tampered["payload"] = base64.b64encode(gol.canonical(payload)).decode("ascii")
    blocked("SIGNATURE_INVALID", w.admit, tampered)
    other = ec.generate_private_key(ec.SECP256R1())
    blocked("SIGNATURE_INVALID", w.admit, w.authorization(key=other))
    blocked("TENANT_MISMATCH", w.admit, envelope, tenant_id="other-tenant")
    blocked("SOURCE_MOVED", w.admit, envelope, current_source_sha="d" * 40)
    blocked("RUNTIME_REVISION_MOVED", w.admit, envelope, current_runtime_revision="d" * 40)
    authorization = w.verify(envelope)
    blocked("AUTHORIZATION_REVOKED", w.admit, envelope,
            revocations=[w.revocation(authorization["authorization_id"])])
    blocked("APPROVAL_EXPIRED", w.admit, w.authorization(expires=w.now - timedelta(seconds=1)))
    assert not w.ledger.used(w.request["run_nonce"])


def test_production_admit_rejects_forged_authorization_even_with_valid_qualification(combined):
    w = World(combined, mode="PRODUCTION")
    qualification = w.qualification()
    with pytest.raises(gol.LifecycleBlocked):
        w.admit(_forged_authorization(w), qualification=qualification)
    blocked("SIGNED_AUTHORIZATION_ENVELOPE_REQUIRED", w.admit, w.verify(w.authorization()),
            qualification=qualification)
    assert not w.ledger.used(w.request["run_nonce"])


def _production_lifecycle(combined):
    w = World(combined, mode="PRODUCTION")
    _, _, _, bundle, report, record = w.full(qualification=w.qualification())
    return w, bundle, report, record


def test_readmit_rejects_caller_supplied_verification_dict(combined):
    w, bundle, report, record = _production_lifecycle(combined)
    verification = w.verify_lifecycle(record, bundle, report)
    assert w.readmit(record, bundle, report)["decision"] == "READMIT"
    # Even a genuine verification result is not accepted in place of the sealed export.
    blocked("SEALED_EXPORT_RECORD_REQUIRED", w.readmit, verification, bundle, report)
    forged = dict(verification, synthetic=False, execution_mode="PRODUCTION", production_execution_proven=True)
    blocked("SEALED_EXPORT_RECORD_REQUIRED", w.readmit, forged, bundle, report)


def test_readmit_rejects_synthetic_fixture_relabelled_as_production(w):
    _, _, _, bundle, report, record = w.full()
    verification = w.verify_lifecycle(record, bundle, report)
    forged = dict(verification, synthetic=False, execution_mode="PRODUCTION", production_execution_proven=True)
    blocked("SEALED_EXPORT_RECORD_REQUIRED", w.readmit, forged, bundle, report)
    decision = w.readmit(record, bundle, report)
    assert decision["decision"] == "SYNTHETIC_FIXTURE_NOT_PRODUCTION"
    assert decision["protected_main_readmitted"] is False
    relabelled = copy.deepcopy(record)
    relabelled["synthetic"] = False
    relabelled["execution_mode"] = "PRODUCTION"
    with pytest.raises(gol.LifecycleBlocked):
        w.readmit(relabelled, bundle, report)


def test_readmit_reverifies_evidence_instead_of_trusting_caller(combined):
    w, bundle, report, record = _production_lifecycle(combined)
    other_bundle = copy.deepcopy(bundle)
    other_bundle["observations"] = list(reversed(other_bundle["observations"]))
    blocked("COLLECTED_EXPORT_MISMATCH", w.readmit, record, other_bundle, report)
    blocked("DURABLE_NONCE_LEDGER_REQUIRED", w.readmit, record, bundle, report, ledger=gol.NonceLedger())
    fresh = gol.SqliteNonceLedger(Path(tempfile.mkdtemp(prefix="gol-nonce-fresh-")) / "nonces.sqlite")
    blocked("EXECUTION_NOT_ADMITTED", w.readmit, record, bundle, report, ledger=fresh)
    blocked("NONCE_LEDGER_REQUIRED", w.readmit, record, bundle, report, ledger=None)
    blocked("TENANT_MISMATCH", w.readmit, record, bundle, report, tenant_id="other-tenant")
    tampered = copy.deepcopy(record)
    tampered["native_export"]["storage_acknowledgment"] = {"snapshot_confirmed": False}
    blocked("EXPORT_DIGEST_MISMATCH", w.readmit, record=tampered, bundle=bundle, report=report)


CONTRACT_MUTATIONS = {
    "candidate_sha": "d" * 40,
    "runtime_boot_id": "other-boot",
    "expires_at": "2099-01-01T00:00:00Z",
    "runtime_revision": "d" * 40,
}


def _mutate_contract(record, field, value, refresh_digest):
    altered = copy.deepcopy(record)
    altered["execution_contract"][field] = value
    if refresh_digest:
        altered["execution_contract_sha256"] = gol.sha256(altered["execution_contract"])
    return altered


CONTRACT_CODES = {"EXECUTION_CONTRACT_MISMATCH", "EXECUTION_CONTRACT_DIGEST_MISMATCH",
                  "EXECUTION_CONTRACT_BINDING_MISMATCH"}


def _refused_with_contract_code(fn, *args, **kw):
    with pytest.raises(gol.LifecycleBlocked) as caught:
        fn(*args, **kw)
    assert str(caught.value) in CONTRACT_CODES


CONTRACT_CASES = [(field, refresh) for field in sorted(CONTRACT_MUTATIONS) for refresh in (False, True)]


@pytest.mark.parametrize("field,refresh_digest", CONTRACT_CASES)
def test_post_signing_execution_contract_mutation_is_refused(w, field, refresh_digest):
    _, _, _, bundle, report, record = w.full()
    assert w.verify_lifecycle(record, bundle, report)["verified"] is True
    altered = _mutate_contract(record, field, CONTRACT_MUTATIONS[field], refresh_digest)
    _refused_with_contract_code(w.verify_lifecycle, altered, bundle, report)
    _refused_with_contract_code(w.readmit, altered, bundle, report)


@pytest.mark.parametrize("field,refresh_digest", CONTRACT_CASES)
def test_production_post_signing_execution_contract_mutation_is_refused(combined, field, refresh_digest):
    w, bundle, report, record = _production_lifecycle(combined)
    assert w.readmit(record, bundle, report)["decision"] == "READMIT"
    altered = _mutate_contract(record, field, CONTRACT_MUTATIONS[field], refresh_digest)
    _refused_with_contract_code(w.verify_lifecycle, altered, bundle, report)
    _refused_with_contract_code(w.readmit, altered, bundle, report)


def test_execution_contract_extra_field_or_schema_change_is_refused(w):
    _, _, _, bundle, report, record = w.full()
    extra = copy.deepcopy(record)
    extra["execution_contract"]["unexpected"] = True
    extra["execution_contract_sha256"] = gol.sha256(extra["execution_contract"])
    blocked("EXECUTION_CONTRACT_MISMATCH", w.verify_lifecycle, extra, bundle, report)
    schema = _mutate_contract(record, "schema", "szl.governed-operator-execution-contract/v2", True)
    blocked("EXECUTION_CONTRACT_MISMATCH", w.verify_lifecycle, schema, bundle, report)
    missing = copy.deepcopy(record)
    del missing["execution_contract_sha256"]
    blocked("MALFORMED_EXPORT", w.verify_lifecycle, missing, bundle, report)


def test_signed_authorization_commits_to_execution_contract_binding(w):
    envelope = w.authorization()
    payload = json.loads(base64.b64decode(envelope["payload"]))
    assert payload["execution_contract_binding_sha256"] == gol.expected_contract_binding(
        w.request, payload["expires_at"])
    wrong = w.authorization(lambda p: p.update(execution_contract_binding_sha256="0" * 64))
    blocked("EXECUTION_CONTRACT_BINDING_MISMATCH", w.verify, wrong)
    blocked("EXECUTION_CONTRACT_BINDING_MISMATCH", w.admit, wrong)
    assert not w.ledger.used(w.request["run_nonce"])


# ------------------------------------------- durable nonce ledger (condition C1)

def _sqlite_ledger(tmp_path, name="nonces.sqlite"):
    return gol.SqliteNonceLedger(tmp_path / name)


def _race_consume(path, tenant, nonce, start, results):
    ledger = gol.SqliteNonceLedger(path)
    start.wait(30)
    try:
        ledger.consume(nonce, tenant)
        results.put("ADMITTED")
    except gol.LifecycleBlocked as exc:
        results.put(str(exc))


def test_sqlite_nonce_ledger_uses_wal_full_sync_and_tenant_nonce_primary_key(tmp_path):
    ledger = _sqlite_ledger(tmp_path)
    with sqlite3.connect(ledger.path) as connection:
        assert connection.execute("PRAGMA journal_mode").fetchone()[0].lower() == "wal"
        columns = connection.execute("PRAGMA table_info(consumed_nonces)").fetchall()
    primary_key = [row[1] for row in sorted((c for c in columns if c[5]), key=lambda c: c[5])]
    assert primary_key == ["tenant_id", "nonce"]
    connection = ledger._connect()
    try:
        assert connection.execute("PRAGMA synchronous").fetchone()[0] == 2  # FULL
    finally:
        connection.close()
    for bad in ("", ":memory:"):
        blocked("DURABLE_NONCE_LEDGER_PATH_REQUIRED", gol.SqliteNonceLedger, bad)


def test_sqlite_nonce_ledger_rejects_replay_across_connections_and_restart(combined, tmp_path):
    w = World(combined, mode="PRODUCTION")
    path = tmp_path / "nonces.sqlite"
    first = gol.SqliteNonceLedger(path)
    envelope = w.authorization()
    qualification = w.qualification()
    contract = w.admit(envelope, qualification=qualification, ledger=first)
    assert contract["execution_mode"] == "PRODUCTION"
    nonce, tenant = w.request["run_nonce"], w.request["tenant_id"]
    # A second, independent connection to the same file sees the burn.
    second = gol.SqliteNonceLedger(path)
    assert second.used(nonce, tenant) is True
    blocked("NONCE_REPLAYED", w.admit, envelope, qualification=qualification, ledger=second)
    # Simulated restart: drop every reference, reopen from disk only.
    first = second = None  # drop every reference before reopening from disk
    reopened = gol.SqliteNonceLedger(path)
    assert reopened.used(nonce, tenant) is True
    blocked("NONCE_REPLAYED", w.admit, envelope, qualification=qualification, ledger=reopened)
    blocked("NONCE_REPLAYED", reopened.consume, nonce, tenant)
    # The same nonce under a different tenant is a distinct primary key.
    reopened.consume(nonce, "other-fixture-tenant")
    assert reopened.used(nonce, "other-fixture-tenant") is True
    blocked("TENANT_ID_REQUIRED", reopened.consume, nonce)


def test_sqlite_nonce_ledger_replay_is_refused_at_verification_after_restart(combined, tmp_path):
    w = World(combined, mode="PRODUCTION")
    path = tmp_path / "nonces.sqlite"
    w.ledger = gol.SqliteNonceLedger(path)
    _, _, _, bundle, report, record = w.full(qualification=w.qualification())
    assert w.readmit(record, bundle, report)["decision"] == "READMIT"
    w.ledger = None  # drop the admitting instance; only the file remains
    reopened = gol.SqliteNonceLedger(path)
    assert w.verify_lifecycle(record, bundle, report, ledger=reopened)["verified"] is True
    assert w.readmit(record, bundle, report, ledger=reopened)["decision"] == "READMIT"
    blocked("NONCE_REPLAYED", w.admit, w.authorization(), qualification=w.qualification(), ledger=reopened)


def test_sqlite_nonce_ledger_concurrent_processes_admit_exactly_once(tmp_path):
    path = str(tmp_path / "nonces.sqlite")
    gol.SqliteNonceLedger(path)
    context = multiprocessing.get_context("spawn")
    start, results = context.Event(), context.Queue()
    nonce, tenant = "a" * 64, TENANT
    workers = [context.Process(target=_race_consume, args=(path, tenant, nonce, start, results)) for _ in range(6)]
    for worker in workers:
        worker.start()
    start.set()
    outcomes = sorted(results.get(timeout=60) for _ in workers)
    for worker in workers:
        worker.join(60)
        assert worker.exitcode == 0
    assert outcomes == ["ADMITTED"] + ["NONCE_REPLAYED"] * 5
    assert gol.SqliteNonceLedger(path).used(nonce, tenant) is True


def test_production_refuses_in_memory_nonce_ledger(combined):
    w = World(combined, mode="PRODUCTION")
    envelope = w.authorization()
    qualification = w.qualification()
    memory = gol.NonceLedger()
    blocked("DURABLE_NONCE_LEDGER_REQUIRED", w.admit, envelope, qualification=qualification, ledger=memory)
    assert not memory.used(w.request["run_nonce"])
    _, _, _, bundle, report, record = w.full(qualification=qualification)
    blocked("DURABLE_NONCE_LEDGER_REQUIRED", w.verify_lifecycle, record, bundle, report, ledger=memory)
    blocked("DURABLE_NONCE_LEDGER_REQUIRED", w.readmit, record, bundle, report, ledger=memory)
    # Synthetic fixtures may still use the fast in-memory ledger.
    fixture = World(combined)
    fixture.admit(fixture.authorization())
    assert fixture.ledger.used(fixture.request["run_nonce"]) is True


def test_sqlite_nonce_ledger_storage_failure_fails_closed(combined, tmp_path):
    w = World(combined, mode="PRODUCTION")
    ledger = _sqlite_ledger(tmp_path)
    with sqlite3.connect(ledger.path) as connection:
        connection.execute("DROP TABLE consumed_nonces")
    blocked("NONCE_LEDGER_UNAVAILABLE", w.admit, w.authorization(), qualification=w.qualification(), ledger=ledger)


# ------------------------------------- verify_lifecycle requires a ledger (C2)

def test_verify_lifecycle_requires_nonce_ledger(w):
    _, _, _, bundle, report, record = w.full()
    assert w.verify_lifecycle(record, bundle, report)["verified"] is True
    blocked("NONCE_LEDGER_REQUIRED", w.verify_lifecycle, record, bundle, report, ledger=None)
    blocked("NONCE_LEDGER_REQUIRED", w.verify_lifecycle, record, bundle, report, ledger=object())
    blocked("EXECUTION_NOT_ADMITTED", w.verify_lifecycle, record, bundle, report, ledger=gol.NonceLedger())


def test_production_verify_lifecycle_requires_nonce_ledger(combined):
    w, bundle, report, record = _production_lifecycle(combined)
    blocked("NONCE_LEDGER_REQUIRED", w.verify_lifecycle, record, bundle, report, ledger=None)


# --------------------------------------- qualification freshness window (C3)

def test_qualification_freshness_window_is_enforced_at_production_admission(combined):
    w = World(combined, mode="PRODUCTION")
    envelope = w.authorization()
    day = timedelta(days=400)
    blocked("QUALIFICATION_STALE", w.admit, envelope, qualification=w.qualification(qualified_at=stamp(w.now - day)))
    blocked("QUALIFICATION_FROM_FUTURE", w.admit, envelope,
            qualification=w.qualification(qualified_at=stamp(w.now + day)))
    blocked("QUALIFICATION_STALE", w.admit, envelope,
            qualification=w.qualification(
                qualified_at=stamp(w.now - timedelta(seconds=gol.DEFAULT_MAX_QUALIFICATION_AGE_SECONDS + 1))))
    blocked("QUALIFICATION_FROM_FUTURE", w.admit, envelope,
            qualification=w.qualification(
                qualified_at=stamp(w.now + timedelta(seconds=gol.DEFAULT_MAX_QUALIFICATION_CLOCK_SKEW_SECONDS + 1))))
    for bad in (-1, True, "3600", 1.5, gol.MAX_QUALIFICATION_AGE_LIMIT_SECONDS + 1):
        blocked("QUALIFICATION_FRESHNESS_BOUND_INVALID", w.admit, envelope, qualification=w.qualification(),
                max_qualification_age_seconds=bad)
    blocked("QUALIFICATION_FRESHNESS_BOUND_INVALID", w.admit, envelope, qualification=w.qualification(),
            max_qualification_clock_skew_seconds=gol.MAX_QUALIFICATION_CLOCK_SKEW_LIMIT_SECONDS + 1)
    blocked("INVALID_TIME", w.admit, envelope, qualification=w.qualification(qualified_at="yesterday"))
    assert not w.ledger.used(w.request["run_nonce"])
    # Inside the window, including a small future skew and a caller-narrowed bound.
    w.admit(envelope, qualification=w.qualification(qualified_at=stamp(w.now + timedelta(seconds=60))))
    narrow = World(combined, mode="PRODUCTION")
    blocked("QUALIFICATION_STALE", narrow.admit, narrow.authorization(),
            qualification=narrow.qualification(qualified_at=stamp(narrow.now - timedelta(hours=2))),
            max_qualification_age_seconds=3600)


def test_qualification_freshness_window_is_enforced_at_verification_and_readmission(combined):
    w = World(combined, mode="PRODUCTION")
    qualification = w.qualification()
    _, _, _, bundle, report, record = w.full(qualification=qualification)
    assert w.verify_lifecycle(record, bundle, report)["verified"] is True
    day = timedelta(days=400)
    for stale_or_future in ({"qualified_at": stamp(w.now - day)}, {"qualified_at": stamp(w.now + day)}):
        altered = copy.deepcopy(record)
        altered_qualification = w.qualification(**stale_or_future)
        altered["execution_contract"]["qualification"] = altered_qualification
        altered["execution_contract"]["qualification_sha256"] = gol.sha256(altered_qualification)
        altered["execution_contract_sha256"] = gol.sha256(altered["execution_contract"])
        code = "QUALIFICATION_STALE" if stale_or_future["qualified_at"] == stamp(w.now - day) \
            else "QUALIFICATION_FROM_FUTURE"
        blocked(code, w.verify_lifecycle, altered, bundle, report)
        blocked(code, w.readmit, altered, bundle, report)
    # The genuine qualification ages out under a caller-narrowed bound while the
    # request and approval are still valid.
    one_second_later = w.now + timedelta(seconds=1)
    blocked("QUALIFICATION_STALE", w.verify_lifecycle, record, bundle, report,
            max_qualification_age_seconds=0, now=one_second_later)
    blocked("QUALIFICATION_STALE", w.readmit, record, bundle, report,
            max_qualification_age_seconds=0, now=one_second_later)
