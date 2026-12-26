#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
# (c) 2026 Lutar, Stephen P. - SZL Holdings - ORCID 0009-0001-0110-4173
"""Offline governed-operator lifecycle fixtures. No live execution or secrets."""
from __future__ import annotations

import copy
from datetime import datetime, timedelta, timezone
import importlib.util
import json
from pathlib import Path
import sys

import httpx
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import szl_governed_operator_lifecycle as lifecycle

NOW = datetime(2026, 12, 26, 12, 0, tzinfo=timezone.utc)
COLLECTOR_PATH = ROOT / ".github" / "scripts" / "collect_execution_readiness.py"
LIFECYCLE_COLLECTOR_PATH = ROOT / ".github" / "scripts" / "collect_governed_operator_export.py"


def stamp(value):
    return value.isoformat().replace("+00:00", "Z")


def keypair():
    key = ec.generate_private_key(ec.SECP256R1())
    pem = key.public_key().public_bytes(
        serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo)
    return key, pem, lifecycle.acceptance.digest(pem.strip())


def load_module(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def world():
    private, pem, key_id = keypair()
    infra = lifecycle.infrastructure_pin(
        "synthetic-fixture-host", lifecycle.SYNTHETIC, "a" * 40, "b" * 40)
    request = lifecycle.build_request(
        request_id="c" * 64, tenant_id="tenant-a", source_revision="a" * 40,
        runtime_revision="b" * 40, boot_id="boot-1", nonce="d" * 64,
        requested_at=stamp(NOW - timedelta(minutes=2)),
        expires_at=stamp(NOW + timedelta(minutes=10)),
        infrastructure=infra)
    authorization = lifecycle.sign_authorization(
        request, private, pem, key_id, approval_id="e" * 64,
        authorized_at=stamp(NOW - timedelta(minutes=1)),
        expires_at=stamp(NOW + timedelta(minutes=8)), now=NOW)
    context = {
        "tenant_id": "tenant-a",
        "source_revision": "a" * 40,
        "runtime_revision": "b" * 40,
        "boot_id": "boot-1",
        "nonce": "d" * 64,
    }
    return {
        "private": private, "pem": pem, "key_id": key_id, "infra": infra,
        "request": request, "authorization": authorization, "context": context,
        "ledger": lifecycle.NonceLedger(),
    }


def execute(world, **overrides):
    values = {
        "request": world["request"],
        "authorization": world["authorization"],
        "context": world["context"],
        "infrastructure": world["infra"],
        "ledger": world["ledger"],
        "authority_public_key": world["pem"],
        "authority_key_id": world["key_id"],
        "authority_private_key": world["private"],
        "now": NOW,
    }
    values.update(overrides)
    request = values.pop("request")
    authorization = values.pop("authorization")
    return lifecycle.execute_bounded(request, authorization, **values)


def blocked(excinfo):
    assert len(excinfo.value.args) == 1
    return excinfo.value.args[0]


def test_happy_path_signed_synthetic_fixture_full_chain(world):
    export = execute(world)
    assert export["provenance"] == "SYNTHETIC_FIXTURE"
    assert export["live_execution"] is False
    assert export["protected_main_readmitted"] is False
    assert export["execution_authorized"] is False
    collector = load_module("lifecycle_collector_happy", LIFECYCLE_COLLECTOR_PATH)
    requests = []

    def handler(request):
        requests.append(request)
        assert request.method == "GET"
        body = lifecycle.acceptance.canonical(export)
        return httpx.Response(
            200, headers={"Content-Type": "application/json", "Content-Length": str(len(body))},
            content=body, request=request)

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        collected, report = collector.collect(
            client, "http://127.0.0.1/exports/" + world["request"]["nonce"],
            operator_token="fixture-operator", tenant="tenant-a",
            context=world["context"], infrastructure=world["infra"],
            authority_public_key=world["pem"], authority_key_id=world["key_id"], now=NOW)
    assert [item.method for item in requests] == ["GET"]
    assert report["method"] == "GET_ONLY"
    assert report["export_sha256"] == export["export_sha256"]
    verdict = lifecycle.readmission_verdict(
        collected, context=world["context"], infrastructure=world["infra"],
        authority_public_key=world["pem"], authority_key_id=world["key_id"],
        collection=report, ledger=lifecycle.NonceLedger(), now=NOW)
    assert verdict["status"] == "SYNTHETIC_CHAIN_VERIFIED"
    assert verdict["protected_main_readmitted"] is False
    assert verdict["live_execution"] is False


def test_absent_operator_is_operator_required_and_never_bypassed(world):
    with pytest.raises(lifecycle.LifecycleBlocked) as excinfo:
        execute(world, operator_present=False)
    assert blocked(excinfo) == "OPERATOR_REQUIRED"
    collector = load_module("lifecycle_collector_absent", LIFECYCLE_COLLECTOR_PATH)
    requests = []

    def handler(request):
        requests.append(request)
        return httpx.Response(200, json={"unexpected": True}, request=request)

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        with pytest.raises(collector.CollectionBlocked) as caught:
            collector.collect(
                client, "http://127.0.0.1/exports/" + world["request"]["nonce"],
                operator_token="", tenant="tenant-a", context=world["context"],
                infrastructure=world["infra"], authority_public_key=world["pem"],
                authority_key_id=world["key_id"], now=NOW)
    assert str(caught.value) == "OPERATOR_REQUIRED"
    assert requests == []


def test_live_collector_still_names_operator_required_conflict():
    collector = load_module("live_collector_operator_required", COLLECTOR_PATH)
    export_url = collector.ORIGIN + collector.EXPORT_PREFIX + "a" * 64

    def handler(request):
        assert request.method == "GET"
        return collector.httpx.Response(
            409, json={"status": "BLOCKED", "error": "OPERATOR_REQUIRED"})

    with collector.httpx.Client(transport=collector.httpx.MockTransport(handler)) as client:
        with pytest.raises(collector.CollectionBlocked) as caught:
            collector.fetch_json(
                client, export_url, authorization="fixture-auth", tenant="fixture-tenant")
    assert str(caught.value) == "OPERATOR_REQUIRED"
    source = COLLECTOR_PATH.read_text(encoding="utf-8")
    assert 'client.stream("GET"' in source
    assert "POST" not in source
    assert "OPERATOR_REQUIRED" in source


def test_wrong_tenant_is_rejected(world):
    context = dict(world["context"], tenant_id="tenant-b")
    with pytest.raises(lifecycle.LifecycleBlocked) as excinfo:
        execute(world, context=context)
    assert blocked(excinfo) == "TENANT_MISMATCH"


def test_expired_approval_is_rejected(world):
    later = NOW + timedelta(minutes=9)
    with pytest.raises(lifecycle.LifecycleBlocked) as excinfo:
        execute(world, now=later)
    assert blocked(excinfo) == "APPROVAL_EXPIRED_OR_INVALID"


def test_revoked_key_is_rejected(world):
    revocation = {
        "schema": lifecycle.REVOCATION_SCHEMA,
        "revoked_key_ids": [world["key_id"]],
        "revoked_approval_ids": [],
    }
    with pytest.raises(lifecycle.LifecycleBlocked) as excinfo:
        execute(world, revocation=revocation)
    assert blocked(excinfo) == "KEY_REVOKED"


def test_revoked_approval_is_rejected(world):
    revocation = {
        "schema": lifecycle.REVOCATION_SCHEMA,
        "revoked_key_ids": [],
        "revoked_approval_ids": ["e" * 64],
    }
    with pytest.raises(lifecycle.LifecycleBlocked) as excinfo:
        execute(world, revocation=revocation)
    assert blocked(excinfo) == "APPROVAL_REVOKED"


def test_replayed_nonce_is_rejected(world):
    execute(world)
    with pytest.raises(lifecycle.LifecycleBlocked) as excinfo:
        execute(world)
    assert blocked(excinfo) == "NONCE_REPLAYED"


def test_source_runtime_and_boot_movement_are_rejected(world):
    cases = (
        ({"source_revision": "f" * 40}, "SOURCE_REVISION_MISMATCH"),
        ({"runtime_revision": "f" * 40}, "RUNTIME_REVISION_MISMATCH"),
        ({"boot_id": "boot-moved"}, "BOOT_ID_MISMATCH"),
    )
    for change, code in cases:
        with pytest.raises(lifecycle.LifecycleBlocked) as excinfo:
            execute(world, context=dict(world["context"], **change), ledger=lifecycle.NonceLedger())
        assert blocked(excinfo) == code


def test_storage_drift_is_rejected(world):
    export = execute(world)
    drifted = copy.deepcopy(export)
    drifted["observation_export"]["bundle"]["nonce"] = "0" * 64
    with pytest.raises(lifecycle.LifecycleBlocked) as excinfo:
        lifecycle.validate_export(
            drifted, context=world["context"], infrastructure=world["infra"],
            authority_public_key=world["pem"], authority_key_id=world["key_id"], now=NOW)
    assert blocked(excinfo) == "STORAGE_DRIFT"
    with pytest.raises(lifecycle.LifecycleBlocked) as stored:
        lifecycle.validate_export(
            export, context=world["context"], infrastructure=world["infra"],
            authority_public_key=world["pem"], authority_key_id=world["key_id"],
            stored_sha256="0" * 64, now=NOW)
    assert blocked(stored) == "STORAGE_DRIFT"


def test_malformed_export_is_rejected(world):
    export = execute(world)
    malformed = copy.deepcopy(export)
    del malformed["storage_sha256"]
    with pytest.raises(lifecycle.LifecycleBlocked) as excinfo:
        lifecycle.validate_export(
            malformed, context=world["context"], infrastructure=world["infra"],
            authority_public_key=world["pem"], authority_key_id=world["key_id"], now=NOW)
    assert blocked(excinfo) == "MALFORMED_EXPORT"


def test_unknown_and_mismatched_key_ids_are_rejected(world):
    other_private, other_pem, other_id = keypair()
    with pytest.raises(lifecycle.LifecycleBlocked) as unknown:
        execute(world, authority_public_key=other_pem, authority_key_id=world["key_id"])
    assert blocked(unknown) == "UNKNOWN_KEY_ID"
    mismatched_auth = copy.deepcopy(world["authorization"])
    mismatched_auth["signatures"][0]["keyid"] = other_id
    with pytest.raises(lifecycle.LifecycleBlocked) as mismatched:
        execute(world, authorization=mismatched_auth)
    assert blocked(mismatched) == "KEY_ID_MISMATCH"
    del other_private


def test_unqualified_live_infrastructure_cannot_dispatch(world):
    live_pin = lifecycle.infrastructure_pin(
        "unqualified-host", lifecycle.UNQUALIFIED, "a" * 40, "b" * 40)
    request = lifecycle.build_request(
        request_id="1" * 64, tenant_id="tenant-a", source_revision="a" * 40,
        runtime_revision="b" * 40, boot_id="boot-1", nonce="2" * 64,
        requested_at=stamp(NOW - timedelta(minutes=2)),
        expires_at=stamp(NOW + timedelta(minutes=10)),
        infrastructure=live_pin)
    authorization = lifecycle.sign_authorization(
        request, world["private"], world["pem"], world["key_id"], approval_id="3" * 64,
        authorized_at=stamp(NOW - timedelta(minutes=1)),
        expires_at=stamp(NOW + timedelta(minutes=8)), now=NOW)
    context = dict(world["context"], nonce="2" * 64)
    with pytest.raises(lifecycle.LifecycleBlocked) as excinfo:
        lifecycle.execute_bounded(
            request, authorization, context=context, infrastructure=live_pin,
            ledger=lifecycle.NonceLedger(), authority_public_key=world["pem"],
            authority_key_id=world["key_id"], provenance=lifecycle.LIVE, now=NOW)
    assert blocked(excinfo) == "INFRASTRUCTURE_UNQUALIFIED"


def test_qualified_live_path_still_does_not_dispatch(world):
    live_pin = lifecycle.infrastructure_pin(
        "qualified-host", lifecycle.QUALIFIED, "a" * 40, "b" * 40)
    request = lifecycle.build_request(
        request_id="4" * 64, tenant_id="tenant-a", source_revision="a" * 40,
        runtime_revision="b" * 40, boot_id="boot-1", nonce="5" * 64,
        requested_at=stamp(NOW - timedelta(minutes=2)),
        expires_at=stamp(NOW + timedelta(minutes=10)),
        infrastructure=live_pin)
    authorization = lifecycle.sign_authorization(
        request, world["private"], world["pem"], world["key_id"], approval_id="6" * 64,
        authorized_at=stamp(NOW - timedelta(minutes=1)),
        expires_at=stamp(NOW + timedelta(minutes=8)), now=NOW)
    context = dict(world["context"], nonce="5" * 64)
    with pytest.raises(lifecycle.LifecycleBlocked) as excinfo:
        lifecycle.execute_bounded(
            request, authorization, context=context, infrastructure=live_pin,
            ledger=lifecycle.NonceLedger(), authority_public_key=world["pem"],
            authority_key_id=world["key_id"], provenance=lifecycle.LIVE, now=NOW)
    assert blocked(excinfo) == "LIVE_DISPATCH_NOT_PERFORMED"


def test_offline_verifier_cli_accepts_synthetic_fixture(world, tmp_path):
    now = datetime.now(timezone.utc)
    request = lifecycle.build_request(
        request_id="c" * 64, tenant_id="tenant-a", source_revision="a" * 40,
        runtime_revision="b" * 40, boot_id="boot-1", nonce="d" * 64,
        requested_at=stamp(now - timedelta(minutes=1)),
        expires_at=stamp(now + timedelta(minutes=10)),
        infrastructure=world["infra"])
    authorization = lifecycle.sign_authorization(
        request, world["private"], world["pem"], world["key_id"], approval_id="e" * 64,
        authorized_at=stamp(now - timedelta(seconds=30)),
        expires_at=stamp(now + timedelta(minutes=8)), now=now)
    export = lifecycle.execute_bounded(
        request, authorization, context=world["context"], infrastructure=world["infra"],
        ledger=lifecycle.NonceLedger(), authority_public_key=world["pem"],
        authority_key_id=world["key_id"], authority_private_key=world["private"], now=now)
    _, report = lifecycle.collect_completed_export(
        lambda token, tenant: export, operator_token="fixture-operator", tenant="tenant-a",
        context=world["context"], infrastructure=world["infra"],
        authority_public_key=world["pem"], authority_key_id=world["key_id"], now=now)
    export_path = tmp_path / "export.json"
    context_path = tmp_path / "context.json"
    infra_path = tmp_path / "infra.json"
    key_path = tmp_path / "authority.pem"
    collection_path = tmp_path / "collection.json"
    ledger_path = tmp_path / "nonce-ledger.jsonl"
    export_path.write_bytes(lifecycle.acceptance.canonical(export))
    context_path.write_text(json.dumps(world["context"]), encoding="utf-8")
    infra_path.write_bytes(lifecycle.acceptance.canonical(world["infra"]))
    key_path.write_bytes(world["pem"])
    collection_path.write_bytes(lifecycle.acceptance.canonical(report))
    import subprocess
    result = subprocess.run(
        [sys.executable, str(ROOT / "tools/verify_governed_operator_lifecycle.py"),
         "--export", str(export_path), "--context", str(context_path),
         "--infrastructure", str(infra_path), "--authority-key", str(key_path),
         "--authority-key-id", world["key_id"], "--collection", str(collection_path),
         "--nonce-ledger", str(ledger_path)],
        check=False, capture_output=True, text=True)
    assert result.returncode == 0, result.stdout + result.stderr
    verdict = json.loads(result.stdout)
    assert verdict["status"] == "SYNTHETIC_CHAIN_VERIFIED"
    assert verdict["protected_main_readmitted"] is False


def reseal(export):
    """Recompute content hashes after an unsigned edit. Does not re-sign."""
    observation = export["observation_export"]
    bundle = observation["bundle"]
    if type(bundle) is dict:
        observation["storage_acknowledgment"]["sha256"] = lifecycle.acceptance.digest(
            lifecycle.acceptance.canonical(bundle))
    export["storage_sha256"] = lifecycle.acceptance.digest(
        lifecycle.acceptance.canonical(observation))
    export["export_sha256"] = lifecycle.export_digest(export)
    return export


def validate(world, export):
    return lifecycle.validate_export(
        export, context=world["context"], infrastructure=world["infra"],
        authority_public_key=world["pem"], authority_key_id=world["key_id"], now=NOW)


def test_gap1_bundle_fields_must_match_signed_request_and_authorization(world):
    export = execute(world)
    for field, value in (
        ("boot_id", "boot-tampered"),
        ("source_revision", "f" * 40),
        ("runtime_revision", "f" * 40),
        ("tenant_id", "tenant-b"),
        ("nonce", "0" * 64),
        ("request_sha256", "0" * 64),
    ):
        tampered = copy.deepcopy(export)
        tampered["observation_export"]["bundle"][field] = value
        reseal(tampered)
        with pytest.raises(lifecycle.LifecycleBlocked) as excinfo:
            validate(world, tampered)
        assert blocked(excinfo) in (
            "BUNDLE_BINDING_MISMATCH", "EXPORT_SIGNATURE_MISMATCH", "STORAGE_DRIFT")


def test_gap2_tampered_or_inverted_timestamps_are_rejected(world):
    export = execute(world)
    cases = []
    inverted = copy.deepcopy(export)
    inverted["execution"]["started_at"] = stamp(NOW + timedelta(minutes=1))
    inverted["execution"]["completed_at"] = stamp(NOW)
    inverted["observation_export"]["bundle"]["completed_at"] = stamp(NOW)
    cases.append(inverted)
    before_auth = copy.deepcopy(export)
    before_auth["execution"]["started_at"] = stamp(NOW - timedelta(minutes=2))
    cases.append(before_auth)
    after_expiry = copy.deepcopy(export)
    after_expiry["execution"]["completed_at"] = stamp(NOW + timedelta(minutes=9))
    after_expiry["observation_export"]["bundle"]["completed_at"] = stamp(NOW + timedelta(minutes=9))
    cases.append(after_expiry)
    tampered_completed = copy.deepcopy(export)
    tampered_completed["observation_export"]["bundle"]["completed_at"] = stamp(
        NOW + timedelta(seconds=1))
    cases.append(tampered_completed)
    for tampered in cases:
        reseal(tampered)
        with pytest.raises(lifecycle.LifecycleBlocked) as excinfo:
            validate(world, tampered)
        assert blocked(excinfo) in (
            "EXECUTION_TIME_INVALID", "EXPORT_SIGNATURE_MISMATCH")


def test_gap3_storage_acknowledgment_digest_must_match_bundle(world):
    export = execute(world)
    tampered = copy.deepcopy(export)
    tampered["observation_export"]["storage_acknowledgment"]["sha256"] = "0" * 64
    tampered["storage_sha256"] = lifecycle.acceptance.digest(
        lifecycle.acceptance.canonical(tampered["observation_export"]))
    tampered["export_sha256"] = lifecycle.export_digest(tampered)
    with pytest.raises(lifecycle.LifecycleBlocked) as excinfo:
        validate(world, tampered)
    assert blocked(excinfo) in ("STORAGE_DRIFT", "EXPORT_SIGNATURE_MISMATCH")


def test_gap4_unknown_fields_and_honesty_tampering_are_rejected(world):
    export = execute(world)
    injected = copy.deepcopy(export)
    injected["forged_authority"] = True
    with pytest.raises(lifecycle.LifecycleBlocked) as extra_top:
        validate(world, injected)
    assert blocked(extra_top) == "MALFORMED_EXPORT"
    claimed = copy.deepcopy(export)
    claimed["execution_authorized"] = True
    with pytest.raises(lifecycle.LifecycleBlocked) as authority:
        validate(world, claimed)
    assert blocked(authority) == "EXPORT_AUTHORITY_CLAIM_FORBIDDEN"
    nested = copy.deepcopy(export)
    nested["observation_export"]["bundle"]["execution_authorized"] = True
    reseal(nested)
    with pytest.raises(lifecycle.LifecycleBlocked) as extra_nested:
        validate(world, nested)
    assert blocked(extra_nested) == "MALFORMED_EXPORT"
    limitation = copy.deepcopy(export)
    limitation["observation_export"]["bundle"]["limitation"] = "LIVE PRODUCTION EXECUTION VERIFIED"
    reseal(limitation)
    with pytest.raises(lifecycle.LifecycleBlocked) as honesty:
        validate(world, limitation)
    assert blocked(honesty) in (
        "SYNTHETIC_OBSERVATION_REQUIRED", "EXPORT_SIGNATURE_MISMATCH")
    unsigned = copy.deepcopy(export)
    unsigned["observation_export"]["bundle"]["boot_id"] = "boot-forged"
    reseal(unsigned)
    with pytest.raises(lifecycle.LifecycleBlocked) as forged:
        validate(world, unsigned)
    assert blocked(forged) in (
        "BUNDLE_BINDING_MISMATCH", "EXPORT_SIGNATURE_MISMATCH")


def test_gap5_execution_record_must_match_pin_and_window(world):
    export = execute(world)
    infra = copy.deepcopy(export)
    infra["execution"]["infrastructure_id"] = "other-host"
    reseal(infra)
    with pytest.raises(lifecycle.LifecycleBlocked) as pin:
        validate(world, infra)
    assert blocked(pin) in ("EXECUTION_RECORD_MISMATCH", "EXPORT_SIGNATURE_MISMATCH")
    started = copy.deepcopy(export)
    started["execution"]["started_at"] = stamp(NOW - timedelta(minutes=3))
    reseal(started)
    with pytest.raises(lifecycle.LifecycleBlocked) as window:
        validate(world, started)
    assert blocked(window) in ("EXECUTION_TIME_INVALID", "EXPORT_SIGNATURE_MISMATCH")
    completed = copy.deepcopy(export)
    completed["execution"]["completed_at"] = stamp(NOW + timedelta(seconds=5))
    reseal(completed)
    with pytest.raises(lifecycle.LifecycleBlocked) as mismatch:
        validate(world, completed)
    assert blocked(mismatch) in ("EXECUTION_TIME_INVALID", "EXPORT_SIGNATURE_MISMATCH")


def test_gap6_collector_rejects_caller_tenant_mismatch(world):
    export = execute(world)
    collector = load_module("lifecycle_collector_tenant", LIFECYCLE_COLLECTOR_PATH)

    def handler(request):
        assert request.method == "GET"
        body = lifecycle.acceptance.canonical(export)
        return httpx.Response(
            200, headers={"Content-Type": "application/json", "Content-Length": str(len(body))},
            content=body, request=request)

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        with pytest.raises(collector.CollectionBlocked) as context_mismatch:
            collector.collect(
                client, "http://127.0.0.1/exports/" + world["request"]["nonce"],
                operator_token="fixture-operator", tenant="tenant-b",
                context=world["context"], infrastructure=world["infra"],
                authority_public_key=world["pem"], authority_key_id=world["key_id"], now=NOW)
        assert str(context_mismatch.value) == "TENANT_MISMATCH"
        with pytest.raises(collector.CollectionBlocked) as export_mismatch:
            collector.collect(
                client, "http://127.0.0.1/exports/" + world["request"]["nonce"],
                operator_token="fixture-operator", tenant="tenant-b",
                context=dict(world["context"], tenant_id="tenant-b"),
                infrastructure=world["infra"], authority_public_key=world["pem"],
                authority_key_id=world["key_id"], now=NOW)
        assert str(export_mismatch.value) == "TENANT_MISMATCH"


def test_gap7_file_nonce_ledger_rejects_replay_across_processes(world, tmp_path):
    ledger_path = tmp_path / "nonce-ledger.jsonl"
    first = lifecycle.FileNonceLedger(ledger_path)
    execute(world, ledger=first)
    second = lifecycle.FileNonceLedger(ledger_path)
    with pytest.raises(lifecycle.LifecycleBlocked) as replayed:
        execute(world, ledger=second)
    assert blocked(replayed) == "NONCE_REPLAYED"
    export = execute(world, ledger=lifecycle.NonceLedger())
    _, report = lifecycle.collect_completed_export(
        lambda token, tenant: export, operator_token="fixture-operator", tenant="tenant-a",
        context=world["context"], infrastructure=world["infra"],
        authority_public_key=world["pem"], authority_key_id=world["key_id"], now=NOW)
    verify_ledger = tmp_path / "verify-ledger.jsonl"
    lifecycle.verify_lifecycle(
        export, context=world["context"], infrastructure=world["infra"],
        authority_public_key=world["pem"], authority_key_id=world["key_id"],
        collection=report, ledger=lifecycle.FileNonceLedger(verify_ledger), now=NOW)
    with pytest.raises(lifecycle.LifecycleBlocked) as verify_replay:
        lifecycle.verify_lifecycle(
            export, context=world["context"], infrastructure=world["infra"],
            authority_public_key=world["pem"], authority_key_id=world["key_id"],
            collection=report, ledger=lifecycle.FileNonceLedger(verify_ledger), now=NOW)
    assert blocked(verify_replay) == "NONCE_REPLAYED"


def test_gap8_verifier_requires_collection(world, tmp_path):
    export = execute(world)
    export_path = tmp_path / "export.json"
    context_path = tmp_path / "context.json"
    infra_path = tmp_path / "infra.json"
    key_path = tmp_path / "authority.pem"
    ledger_path = tmp_path / "nonce-ledger.jsonl"
    export_path.write_bytes(lifecycle.acceptance.canonical(export))
    context_path.write_text(json.dumps(world["context"]), encoding="utf-8")
    infra_path.write_bytes(lifecycle.acceptance.canonical(world["infra"]))
    key_path.write_bytes(world["pem"])
    import subprocess
    omitted = subprocess.run(
        [sys.executable, str(ROOT / "tools/verify_governed_operator_lifecycle.py"),
         "--export", str(export_path), "--context", str(context_path),
         "--infrastructure", str(infra_path), "--authority-key", str(key_path),
         "--authority-key-id", world["key_id"], "--nonce-ledger", str(ledger_path)],
        check=False, capture_output=True, text=True)
    assert omitted.returncode != 0
    with pytest.raises(lifecycle.LifecycleBlocked) as missing:
        lifecycle.verify_lifecycle(
            export, context=world["context"], infrastructure=world["infra"],
            authority_public_key=world["pem"], authority_key_id=world["key_id"],
            collection=None, ledger=lifecycle.NonceLedger(), now=NOW)
    assert blocked(missing) == "COLLECTION_REQUIRED"
