from __future__ import annotations

import base64
import hashlib
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec

import szl_compute_pool_contract as contract
import szl_dsse


def _pool(reachable: bool = True) -> dict:
    return {
        "cached_at": datetime.now(timezone.utc).isoformat(),
        "nodes": [{
            "name": "local-test", "kind": "sovereign-gpu", "sovereign": True,
            "endpoint": "sovereign node - private tailnet", "reachable": reachable,
        }],
    }


def _payload(now: datetime, *, serving: bool = False) -> dict:
    return {
        "schema_version": contract.RECEIPT_SCHEMA,
        "node_id": "local-test",
        "model_id": "szl-test:exact",
        "model_digest_sha256": "a" * 64,
        "observed_at": now.isoformat().replace("+00:00", "Z"),
        "request_sha256": "b" * 64,
        "response_sha256": "c" * 64,
        "duration_ms": 41.5,
        "success": True,
        "serving": serving,
        "bounds": {"timeout_ms": 5000, "max_input_tokens": 64, "max_output_tokens": 32},
        "issuer": "a11oy-pool-attester",
        "audience": "a11oy-compute-pool",
        "predicate_type": "szl.compute-pool.inference-qualification/v1",
        "measurement_contract": "szl.compute-pool.measurement-contract/v1",
    }


def _write_signed(tmp_path, monkeypatch, payload: dict, filename: str = "receipt.dsse.json", private=None):
    private = private or ec.generate_private_key(ec.SECP256R1())
    public_pem = private.public_key().public_bytes(
        serialization.Encoding.PEM,
        serialization.PublicFormat.SubjectPublicKeyInfo,
    ).decode()
    public_der = private.public_key().public_bytes(
        serialization.Encoding.DER,
        serialization.PublicFormat.SubjectPublicKeyInfo,
    )
    monkeypatch.setenv("A11OY_POOL_RECEIPT_PUBLIC_KEY_PEM", public_pem)
    monkeypatch.setenv("A11OY_POOL_RECEIPT_PUBLIC_KEY_SHA256", hashlib.sha256(public_der).hexdigest())
    monkeypatch.setenv("A11OY_COMPUTE_POOL_RECEIPT_DIR", str(tmp_path))
    body = szl_dsse.canonical_json(payload)
    signature = private.sign(
        szl_dsse.pae(contract.RECEIPT_PAYLOAD_TYPE, body),
        ec.ECDSA(hashes.SHA256()),
    )
    envelope = {
        "payloadType": contract.RECEIPT_PAYLOAD_TYPE,
        "payload": base64.b64encode(body).decode("ascii"),
        "signatures": [{
            "keyid": "a11oy-pool-attester-v1",
            "sig": base64.b64encode(signature).decode("ascii"),
        }],
    }
    (tmp_path / filename).write_text(json.dumps(envelope), encoding="utf-8")
    return private


def test_pool_projection_preserves_json_and_strict_models(tmp_path, monkeypatch):
    from pydantic import ValidationError

    monkeypatch.setenv("A11OY_COMPUTE_POOL_RECEIPT_DIR", str(tmp_path))
    observed = contract.build_compute_pool_contract(_pool())
    # The wire object must contain strings even when the underlying enums inherit str.
    node = observed["nodes"][0]
    for value in (node["state"], node["evidence_class"],
                  node["reachability"]["evidence_class"],
                  node["inference_receipt"]["evidence_class"]):
        assert type(value) is str
    assert json.loads(json.dumps(observed, allow_nan=False)) == observed
    for model, data in (
        (contract.ComputePoolResponse, observed),
        (contract.PoolNode, node),
        (contract.ReceiptSummary, node["inference_receipt"]),
        (contract.Evidence, node["reachability"]),
    ):
        model.model_validate(data)
        with pytest.raises(ValidationError) as error:
            model.model_validate({**data, "unrecognized_field": True})
        assert [item["type"] for item in error.value.errors()] == ["extra_forbidden"]


def test_reachability_alone_is_never_ready(monkeypatch):
    monkeypatch.delenv("A11OY_COMPUTE_POOL_RECEIPT_DIR", raising=False)
    monkeypatch.delenv("A11OY_POOL_RECEIPT_PUBLIC_KEY_PEM", raising=False)
    monkeypatch.delenv("A11OY_POOL_RECEIPT_PUBLIC_KEY_SHA256", raising=False)
    result = contract.build_compute_pool_contract(_pool())
    assert result["nodes"][0]["state"] == "REACHABLE"
    assert result["nodes"][0]["ready"] is False
    assert result["counts"]["ready"] == 0


@pytest.mark.parametrize("serving,expected", [(False, "QUALIFIED"), (True, "SERVING")])
def test_fresh_signed_bounded_receipt_is_ready(tmp_path, monkeypatch, serving, expected):
    now = datetime.now(timezone.utc).replace(microsecond=0)
    _write_signed(tmp_path, monkeypatch, _payload(now, serving=serving))
    result = contract.build_compute_pool_contract(_pool(), now)
    node = result["nodes"][0]
    assert node["state"] == expected
    assert node["ready"] is True
    assert node["inference_receipt"]["verified"] is True
    assert node["inference_receipt"]["receipt_sha256"]


def test_stale_signed_receipt_only_proves_discovery(tmp_path, monkeypatch):
    now = datetime.now(timezone.utc).replace(microsecond=0)
    _write_signed(tmp_path, monkeypatch, _payload(now - timedelta(hours=2), serving=True))
    result = contract.build_compute_pool_contract(_pool(), now)
    assert result["nodes"][0]["state"] == "DISCOVERED"
    assert result["nodes"][0]["ready"] is False


def test_future_dated_receipt_does_not_mask_fresh_one(tmp_path, monkeypatch):
    now = datetime.now(timezone.utc).replace(microsecond=0)
    fresh = _payload(now, serving=True)
    private = _write_signed(tmp_path, monkeypatch, fresh, "a-fresh.dsse.json")
    _write_signed(tmp_path, monkeypatch, _payload(now + timedelta(hours=1), serving=True), "b-future.dsse.json", private)
    node = contract.build_compute_pool_contract(_pool(), now)["nodes"][0]
    assert node["state"] == "SERVING"
    assert node["ready"] is True
    assert node["inference_receipt"]["observed_at"] == fresh["observed_at"]


def test_future_dated_receipt_alone_only_proves_discovery(tmp_path, monkeypatch):
    now = datetime.now(timezone.utc).replace(microsecond=0)
    _write_signed(tmp_path, monkeypatch, _payload(now + timedelta(hours=1), serving=True))
    node = contract.build_compute_pool_contract(_pool(), now)["nodes"][0]
    assert node["state"] == "DISCOVERED"
    assert node["ready"] is False
    assert node["inference_receipt"]["reason"] == "verified receipt is stale or future-dated"


def test_unsigned_or_content_bearing_receipt_cannot_promote(tmp_path, monkeypatch):
    now = datetime.now(timezone.utc).replace(microsecond=0)
    payload = _payload(now, serving=True)
    payload["raw_prompt"] = "must never enter a pool receipt"
    body = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode()
    envelope = {
        "payloadType": contract.RECEIPT_PAYLOAD_TYPE,
        "payload": __import__("base64").b64encode(body).decode(),
        "signatures": [],
    }
    monkeypatch.setenv("A11OY_COMPUTE_POOL_RECEIPT_DIR", str(tmp_path))
    (tmp_path / "bad.dsse.json").write_text(json.dumps(envelope), encoding="utf-8")
    result = contract.build_compute_pool_contract(_pool(), now)
    assert result["nodes"][0]["state"] == "REACHABLE"
    assert result["nodes"][0]["ready"] is False


def test_non_object_envelope_is_ignored_not_raised(tmp_path, monkeypatch):
    private = ec.generate_private_key(ec.SECP256R1())
    public_pem = private.public_key().public_bytes(
        serialization.Encoding.PEM,
        serialization.PublicFormat.SubjectPublicKeyInfo,
    ).decode()
    public_der = private.public_key().public_bytes(
        serialization.Encoding.DER,
        serialization.PublicFormat.SubjectPublicKeyInfo,
    )
    monkeypatch.setenv("A11OY_POOL_RECEIPT_PUBLIC_KEY_PEM", public_pem)
    monkeypatch.setenv("A11OY_POOL_RECEIPT_PUBLIC_KEY_SHA256", hashlib.sha256(public_der).hexdigest())
    monkeypatch.setenv("A11OY_COMPUTE_POOL_RECEIPT_DIR", str(tmp_path))
    (tmp_path / "receipt.dsse.json").write_text("[]", encoding="utf-8")
    result = contract.build_compute_pool_contract(_pool())
    assert result["nodes"][0]["state"] == "REACHABLE"
    assert result["nodes"][0]["ready"] is False


def test_wrong_or_missing_pool_trust_root_cannot_promote(tmp_path, monkeypatch):
    now = datetime.now(timezone.utc).replace(microsecond=0)
    _write_signed(tmp_path, monkeypatch, _payload(now))
    monkeypatch.setenv("A11OY_POOL_RECEIPT_PUBLIC_KEY_SHA256", "0" * 64)
    assert contract.build_compute_pool_contract(_pool(), now)["nodes"][0]["ready"] is False
    monkeypatch.delenv("A11OY_POOL_RECEIPT_PUBLIC_KEY_PEM")
    assert contract.build_compute_pool_contract(_pool(), now)["nodes"][0]["ready"] is False


def test_invalid_and_duplicate_node_descriptors_are_excluded(monkeypatch):
    monkeypatch.delenv("A11OY_COMPUTE_POOL_RECEIPT_DIR", raising=False)
    pool = _pool()
    pool["nodes"] = [
        {},
        {"name": "valid", "endpoint": "redacted", "reachable": True},
        {"name": "valid", "endpoint": "redacted", "reachable": True},
        "not-a-node",
    ]
    result = contract.build_compute_pool_contract(pool)
    assert [node["node_id"] for node in result["nodes"]] == ["valid"]


def test_static_schema_accepts_generated_contract(monkeypatch):
    jsonschema = pytest.importorskip("jsonschema")
    monkeypatch.delenv("A11OY_COMPUTE_POOL_RECEIPT_DIR", raising=False)
    schema = json.loads((Path(__file__).parents[1] / "schemas/compute-pool/compute-pool.v1.schema.json").read_text())
    jsonschema.Draft202012Validator(schema).validate(contract.build_compute_pool_contract(_pool()))


_KEY_B = "a11oy-pool-attester-node-b-v1"


def _two_node_pool() -> dict:
    return {"cached_at": datetime.now(timezone.utc).isoformat(), "nodes": [
        {"name": name, "kind": "sovereign-gpu", "sovereign": True, "endpoint": "redacted", "reachable": True}
        for name in ("node-a", "node-b")
    ]}


def _public(private) -> tuple:
    public = private.public_key()
    pem = public.public_bytes(serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo).decode()
    der = public.public_bytes(serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo)
    return pem, hashlib.sha256(der).hexdigest()


def _root_entry(private, keyid: str = _KEY_B, node_ids=("node-b",)) -> dict:
    pem, pin = _public(private)
    return {"keyid": keyid, "public_key_pem": pem, "sha256": pin, "node_ids": list(node_ids)}


def _place(tmp_path, private, keyid: str, node_id: str, now: datetime, filename: str,
           *, duration_ms=41.5) -> None:
    payload = _payload(now, serving=True)
    payload["node_id"] = node_id
    payload["duration_ms"] = duration_ms
    body = szl_dsse.canonical_json(payload)
    signature = private.sign(szl_dsse.pae(contract.RECEIPT_PAYLOAD_TYPE, body), ec.ECDSA(hashes.SHA256()))
    envelope = {
        "payloadType": contract.RECEIPT_PAYLOAD_TYPE,
        "payload": base64.b64encode(body).decode("ascii"),
        "signatures": [{"keyid": keyid, "sig": base64.b64encode(signature).decode("ascii")}],
    }
    (tmp_path / filename).write_text(json.dumps(envelope), encoding="utf-8")


@pytest.fixture()
def two_keys(tmp_path, monkeypatch):
    key_a = ec.generate_private_key(ec.SECP256R1())
    key_b = ec.generate_private_key(ec.SECP256R1())
    pem, pin = _public(key_a)
    monkeypatch.setenv("A11OY_POOL_RECEIPT_PUBLIC_KEY_PEM", pem)
    monkeypatch.setenv("A11OY_POOL_RECEIPT_PUBLIC_KEY_SHA256", pin)
    monkeypatch.setenv("A11OY_COMPUTE_POOL_RECEIPT_DIR", str(tmp_path))
    monkeypatch.setenv("A11OY_POOL_RECEIPT_TRUST_ROOTS", json.dumps([_root_entry(key_b)]))
    return key_a, key_b


def _states(now: datetime) -> dict:
    result = contract.build_compute_pool_contract(_two_node_pool(), now)
    return {node["node_id"]: node for node in result["nodes"]} | {"counts": result["counts"]}


def test_second_attester_key_qualifies_only_its_bound_node(tmp_path, two_keys):
    _, key_b = two_keys
    now = datetime.now(timezone.utc).replace(microsecond=0)
    _place(tmp_path, key_b, _KEY_B, "node-b", now, "b.dsse.json")
    states = _states(now)
    assert states["node-b"]["state"] == "SERVING" and states["node-b"]["ready"] is True
    assert states["node-a"]["ready"] is False
    assert states["counts"]["ready"] == 1


def test_bound_key_cannot_attest_another_node(tmp_path, two_keys):
    _, key_b = two_keys
    now = datetime.now(timezone.utc).replace(microsecond=0)
    _place(tmp_path, key_b, _KEY_B, "node-a", now, "a.dsse.json")
    states = _states(now)
    assert states["node-a"]["ready"] is False
    assert states["node-a"]["inference_receipt"]["evidence_class"] == "UNAVAILABLE"
    assert states["counts"]["ready"] == 0


def test_two_nodes_two_keys_both_serving(tmp_path, two_keys):
    key_a, key_b = two_keys
    now = datetime.now(timezone.utc).replace(microsecond=0)
    _place(tmp_path, key_a, "a11oy-pool-attester-v1", "node-a", now, "a.dsse.json")
    _place(tmp_path, key_b, _KEY_B, "node-b", now, "b.dsse.json")
    counts = _states(now)["counts"]
    assert counts["ready"] == 2
    assert counts["serving"] == 2


def test_signature_keyid_selects_key_no_cross_key_fallback(tmp_path, two_keys):
    key_a, key_b = two_keys
    now = datetime.now(timezone.utc).replace(microsecond=0)
    _place(tmp_path, key_b, "a11oy-pool-attester-v1", "node-b", now, "b-as-a.dsse.json")
    _place(tmp_path, key_a, _KEY_B, "node-b", now, "a-as-b.dsse.json")
    _place(tmp_path, key_b, "a11oy-pool-attester-v1", "node-a", now, "b-as-a-2.dsse.json")
    states = _states(now)
    assert states["counts"]["ready"] == 0
    assert states["node-a"]["inference_receipt"]["verified"] is False
    assert states["node-b"]["inference_receipt"]["verified"] is False


def test_map_absent_legacy_key_still_attests_any_declared_node(tmp_path, two_keys, monkeypatch):
    key_a, key_b = two_keys
    monkeypatch.delenv("A11OY_POOL_RECEIPT_TRUST_ROOTS")
    now = datetime.now(timezone.utc).replace(microsecond=0)
    _place(tmp_path, key_a, "a11oy-pool-attester-v1", "node-a", now, "a.dsse.json")
    _place(tmp_path, key_a, "a11oy-pool-attester-v1", "node-b", now, "b.dsse.json")
    assert _states(now)["counts"]["ready"] == 2
    (tmp_path / "b.dsse.json").unlink()
    _place(tmp_path, key_b, _KEY_B, "node-b", now, "b.dsse.json")
    assert _states(now)["counts"]["ready"] == 1


def test_trust_root_map_without_legacy_key_binds_every_key(tmp_path, two_keys, monkeypatch):
    key_a, key_b = two_keys
    monkeypatch.delenv("A11OY_POOL_RECEIPT_PUBLIC_KEY_PEM")
    monkeypatch.delenv("A11OY_POOL_RECEIPT_PUBLIC_KEY_SHA256")
    now = datetime.now(timezone.utc).replace(microsecond=0)
    _place(tmp_path, key_a, "a11oy-pool-attester-v1", "node-a", now, "a.dsse.json")
    _place(tmp_path, key_b, _KEY_B, "node-b", now, "b.dsse.json")
    states = _states(now)
    assert states["node-b"]["ready"] is True
    assert states["node-a"]["ready"] is False


def _malformed_maps(key_a, key_b) -> dict:
    good = _root_entry(key_b)
    other = ec.generate_private_key(ec.SECP256R1())
    p384_pem, p384_pin = _public(ec.generate_private_key(ec.SECP384R1()))
    return {
        "bad_json": "[{",
        "non_list": json.dumps({"roots": [good]}),
        "empty_list": "[]",
        "non_object_entry": json.dumps(["x"]),
        "too_many": json.dumps([
            _root_entry(ec.generate_private_key(ec.SECP256R1()), f"a11oy-pool-attester-n{i}-v1") for i in range(9)
        ]),
        "extra_key": json.dumps([{**good, "note": "x"}]),
        "missing_key": json.dumps([{k: v for k, v in good.items() if k != "node_ids"}]),
        "pin_mismatch": json.dumps([{**good, "sha256": "0" * 64}]),
        "not_p256": json.dumps([{**good, "public_key_pem": p384_pem, "sha256": p384_pin}]),
        "legacy_keyid": json.dumps([{**good, "keyid": "a11oy-pool-attester-v1"}]),
        "bad_keyid": json.dumps([{**good, "keyid": "some-other-key"}]),
        "duplicate_keyid": json.dumps([good, _root_entry(other)]),
        "duplicate_public_key": json.dumps([good, _root_entry(key_b, "a11oy-pool-attester-node-c-v1")]),
        "duplicate_of_legacy_key": json.dumps([_root_entry(key_a)]),
        "empty_node_ids": json.dumps([{**good, "node_ids": []}]),
        "blank_node_id": json.dumps([{**good, "node_ids": [" "]}]),
        "non_string_node_id": json.dumps([{**good, "node_ids": [7]}]),
        "too_many_node_ids": json.dumps([{**good, "node_ids": [f"n{i}" for i in range(17)]}]),
    }


@pytest.mark.parametrize("case", [
    "bad_json", "non_list", "empty_list", "non_object_entry", "too_many", "extra_key", "missing_key",
    "pin_mismatch", "not_p256", "legacy_keyid", "bad_keyid", "duplicate_keyid", "duplicate_public_key",
    "duplicate_of_legacy_key", "empty_node_ids", "blank_node_id", "non_string_node_id", "too_many_node_ids",
])
def test_malformed_trust_root_map_fails_closed(tmp_path, two_keys, monkeypatch, case):
    key_a, key_b = two_keys
    now = datetime.now(timezone.utc).replace(microsecond=0)
    _place(tmp_path, key_a, "a11oy-pool-attester-v1", "node-a", now, "a.dsse.json")
    _place(tmp_path, key_b, _KEY_B, "node-b", now, "b.dsse.json")
    assert _states(now)["counts"]["ready"] == 2
    monkeypatch.setenv("A11OY_POOL_RECEIPT_TRUST_ROOTS", _malformed_maps(key_a, key_b)[case])
    states = _states(now)
    assert states["counts"]["ready"] == 0
    assert states["node-a"]["inference_receipt"]["verified"] is False


def test_valid_map_with_broken_legacy_pin_fails_closed(tmp_path, two_keys, monkeypatch):
    _, key_b = two_keys
    now = datetime.now(timezone.utc).replace(microsecond=0)
    _place(tmp_path, key_b, _KEY_B, "node-b", now, "b.dsse.json")
    monkeypatch.setenv("A11OY_POOL_RECEIPT_PUBLIC_KEY_SHA256", "0" * 64)
    assert _states(now)["counts"]["ready"] == 0


@pytest.fixture()
def home_pin(monkeypatch):
    bh = contract.szl_backend_hardening
    monkeypatch.setenv(bh.BLACKWELL_PORT_ENV, "19765")
    monkeypatch.setenv(bh.BLACKWELL_MODEL_ENV, "szl-test:exact")
    monkeypatch.setenv(bh.BLACKWELL_DIGEST_ENV, "a" * 64)
    monkeypatch.delenv(bh.RENTED_GPU_NODES_ENV, raising=False)
    monkeypatch.setattr(bh, "DEFAULT_FABRIC_NODES", [])
    return bh


@pytest.mark.parametrize("custom_cache", [True, False])
def test_breaker_fallback_only_reads_current_home_inventory(home_pin, monkeypatch, custom_cache):
    import szl_resilience as resilience

    bh = home_pin
    breaker = resilience.CircuitBreaker("test_pool", failure_threshold=1, cooldown=60)
    monkeypatch.setattr(resilience, "FABRIC_BREAKER", breaker)
    monkeypatch.setattr(bh, "_FABRIC_CACHE", bh.TTLCache())
    cache = bh.TTLCache() if custom_cache else bh._FABRIC_CACHE
    kwargs = {"cache": cache} if custom_cache else {}
    # A default-key snapshot must never leak into a pinned lookup.
    cache.get_or_compute(lambda: {"nodes": ["other"]})
    monkeypatch.setattr(bh, "_probe_fabric_uncached",
                        lambda *args: {"nodes": ["fixture"], "cached_at": "prior"})
    prior = bh.probe_fabric_pool(**kwargs)
    breaker.record_failure()
    monkeypatch.setattr(bh, "probe_fabric_pool", lambda **kw: pytest.fail("re-probed"))
    fallback = resilience.protected_probe_fabric_pool(**kwargs)
    assert fallback["breaker_open"] is True
    assert fallback["nodes"] == ["fixture"] and fallback["cached_at"] == "prior"
    assert "breaker_open" not in prior

    for name, value in [(bh.BLACKWELL_DIGEST_ENV, "b" * 64),
                        (bh.BLACKWELL_MODEL_ENV, "changed"),
                        (bh.BLACKWELL_PORT_ENV, "19766")]:
        with monkeypatch.context() as pin_change:
            pin_change.setenv(name, value)
            missing = resilience.protected_probe_fabric_pool(**kwargs)
            assert missing["breaker_open"] and missing["status"] == "degraded"
            assert "nodes" not in missing

    monkeypatch.delenv(bh.BLACKWELL_PORT_ENV)
    assert resilience.protected_probe_fabric_pool(**kwargs)["nodes"] == ["other"]


def test_home_disabled_without_both_valid_pins(home_pin, monkeypatch):
    bh = home_pin
    monkeypatch.setenv(bh.BLACKWELL_DIGEST_ENV, "invalid")
    assert bh.probe_fabric_pool(cache=bh.TTLCache())["nodes"] == []
    monkeypatch.setenv(bh.BLACKWELL_DIGEST_ENV, "a" * 64)
    monkeypatch.delenv(bh.BLACKWELL_MODEL_ENV)
    assert bh.probe_fabric_pool(cache=bh.TTLCache())["nodes"] == []


@pytest.mark.parametrize("name", ["blackwell-primary", "Blackwell-Primary"])
def test_rental_cannot_claim_home_identity(home_pin, monkeypatch, name):
    bh = home_pin
    monkeypatch.delenv(bh.BLACKWELL_MODEL_ENV)
    monkeypatch.setenv(bh.RENTED_GPU_NODES_ENV, json.dumps([
        {"name": name, "host": "example.invalid", "port": 443, "provider": "rented"},
    ]))
    nodes, rejected = bh.rented_gpu_nodes()
    assert not nodes and len(rejected) == 1


@pytest.mark.parametrize("status,body,expected", [
    (200, b'{"data":[{"id":"szl-test:exact"}]}', True),
    (200, b'{"data":[{"id":"szl-test:exact"}],"models":[{"name":"szl-test:exact","model":"other"}]}', False),
    (200, b'{"data":[{"id":"szl-test:exact","status":{"value":"unloaded"}}]}', False),
    (200, b'{"data":[{"id":"szl-test:exact","aliases":[]}]}', True),
    (200, b'{"data":[{"id":"szl-test:exact","aliases":["szl-test:exact"]}]}', True),
    (200, b'{"data":[{"id":"szl-test:exact","aliases":["other"]}]}', False),
    (200, b'{"data":[{"id":"szl-test:exact","aliases":["szl-test:exact","other"]}]}', False),
    (200, b'{"data":[{"id":"szl-test:exact","aliases":null}]}', False),
    (200, b'{"data":[{"id":"szl-test:exact"}],"error":"unavailable"}', False),
    (200, b'{"data":[{"id":"wrong"}]}', False),
    (200, b'{"data":[{"id":"szl-test:exact"},{"id":"wrong"}]}', False),
    (200, b'{"data":[]}', False),
    (200, b'{"data":[{"id":"wrong","id":"szl-test:exact"}]}', False),
    (200, b'{"data":[],"data":[{"id":"szl-test:exact"}]}', False),
    (200, b'{"data":[{"id":"szl-test:exact","note":"\xff"}]}', False),
    (200, b'{"data":[{"id":"szl-test:exact","note":NaN}]}', False),
    (200, '{"data":[{"id":"szl-test:exact"}]}'.encode("utf-16"), False),
    (200, b"bad json", False),
    (200, b'{"data":[{"id":"szl-test:exact"}]}' + b" " * 65536, False),
    (302, b'{"data":[{"id":"szl-test:exact"}]}', False),
    (503, b"", False),
    (0, b"", False),
])
def test_home_checks_upstream_model_and_is_never_an_ollama_anchor(
    home_pin, monkeypatch, status, body, expected,
):
    from email.message import Message
    from unittest.mock import MagicMock

    bh = home_pin
    # A real timestamp can contain the private port digits in its microseconds.
    cached_at = "2026-07-16T20:00:00+00:00"
    monkeypatch.setattr(bh, "_now_iso", lambda: cached_at)
    monkeypatch.delenv("A11OY_COMPUTE_POOL_RECEIPT_DIR", raising=False)
    monkeypatch.setenv("A11OY_GPU_NODE_BLACKWELL_PRIMARY_IP", "example.invalid")
    connection = MagicMock()
    monkeypatch.setattr(bh.http.client, "HTTPConnection", connection)
    conn = connection.return_value
    if status == 0:
        conn.getresponse.side_effect = ConnectionResetError("sensitive")
    response = conn.getresponse.return_value.__enter__.return_value
    response.status = status
    response.headers = Message()
    response.headers["Content-Type"] = "application/json"
    response.read.return_value = body
    cache = bh.TTLCache()
    pool = bh.probe_fabric_pool(cache=cache, timeout=0.4)
    assert pool["cached_at"] == cached_at
    connection.assert_called_once_with("127.0.0.1", 19765, timeout=0.4)
    conn.request.assert_called_once_with("GET", "/v1/models", headers={"Accept": "application/json"})
    conn.close.assert_called_once()
    node, = pool["nodes"]
    assert node["probe_kind"] == "MODEL_INVENTORY"
    assert node["reachable"] is expected
    assert not node["inference_verified"] and not node["ownership_verified"]
    assert pool["counts"]["sovereign_gpu_nodes_reachable"] == int(expected)
    assert bh.select_anchor_worker(pool)["anchor"] is None
    assert contract.build_compute_pool_contract(pool)["counts"]["ready"] == 0
    for private in ("127.0.0.1", "19765", "sensitive", "szl-test:exact"):
        assert private not in json.dumps(pool)
    monkeypatch.setenv(bh.BLACKWELL_MODEL_ENV, "changed")
    assert not bh.probe_fabric_pool(cache=cache)["nodes"][0]["reachable"]


@pytest.mark.parametrize("binding,model,digest,ready", [
    (["blackwell-primary"], "szl-test:exact", "a" * 64, True),
    (["blackwell-primary"], "changed", "a" * 64, False),
    (["blackwell-primary"], "szl-test:exact", "b" * 64, False),
    (["node-b"], "szl-test:exact", "a" * 64, False),
    (["node-b", "blackwell-primary"], "szl-test:exact", "a" * 64, False),
    (None, "szl-test:exact", "a" * 64, False),
])
def test_home_requires_exclusive_attester_and_matching_model(
    home_pin, tmp_path, monkeypatch, two_keys, binding, model, digest, ready,
):
    bh = home_pin
    key_a, key_b = two_keys
    now = datetime.now(timezone.utc).replace(microsecond=0)
    monkeypatch.setenv(bh.BLACKWELL_MODEL_ENV, model)
    monkeypatch.setenv(bh.BLACKWELL_DIGEST_ENV, digest)
    if binding is None:
        _place(tmp_path, key_a, contract._POOL_KEY_ID, bh.BLACKWELL_ID, now, "home.dsse.json")
    else:
        monkeypatch.setenv("A11OY_POOL_RECEIPT_TRUST_ROOTS", json.dumps([
            _root_entry(key_b, node_ids=binding),
        ]))
        _place(tmp_path, key_b, _KEY_B, bh.BLACKWELL_ID, now, "home.dsse.json")
    pool = _pool()
    pool["nodes"][0]["name"] = bh.BLACKWELL_ID
    node, = contract.build_compute_pool_contract(pool, now)["nodes"]
    assert node["ready"] is ready
    assert node["inference_receipt"]["verified"] is ready
    pool["nodes"][0]["reachable"] = False
    assert contract.build_compute_pool_contract(pool, now)["counts"]["ready"] == 0


@pytest.mark.parametrize("port", ["", "443", "65536", "19765/path", "localhost:19765"])
def test_blackwell_refuses_invalid_forward_port(home_pin, monkeypatch, port):
    monkeypatch.setenv(home_pin.BLACKWELL_PORT_ENV, port)
    assert home_pin.blackwell_pin() is None


@pytest.mark.parametrize("port,meter,accepted", [
    ("11434", "", False), ("19765", "19765", False), ("19765", "", True),
    ("1024", "65535", True), ("65535", "1024", True), ("65536", "", False),
    ("01024", "", False), ("19765\n", "", False), ("\uff11\uff10\uff12\uff14", "", False),
])
def test_private_forward_agreement(home_pin, monkeypatch, port, meter, accepted):
    bh = home_pin
    monkeypatch.setenv(bh.BLACKWELL_PORT_ENV, port)
    monkeypatch.setenv("A11OY_BLACKWELL_METER_FORWARD_PORT", meter)
    pin = bh.blackwell_pin()
    assert (pin is not None) is accepted
    if accepted:
        assert pin[2] == int(port)
    else:
        assert bh.fabric_cache_key(pin) == "_"


@pytest.mark.parametrize("change", [
    "ok", "invalid_json", "error", "empty", "wrong_model", "no_choices",
    "truncated", "wrong_role", "wrong_reply", "no_usage", "over_input",
    "over_output", "invalid_count", "timeout",
])
def test_minter_requires_completed_bounded_probe(monkeypatch, change):
    from types import SimpleNamespace
    from unittest.mock import Mock
    from tools import mint_pool_receipt as mint

    args = SimpleNamespace(model="test", timeout_ms=5000, max_input_tokens=128,
                           max_output_tokens=16, token_file="unused", base_url="http://test.invalid")
    message = {"role": "assistant", "content": "READY"}
    choice = {"finish_reason": "stop", "message": message}
    usage = {"prompt_tokens": 25, "completion_tokens": 2}
    doc = {"model": "test", "choices": [choice], "usage": usage}
    if change == "error":
        doc["error"] = "gateway down"
    elif change == "empty":
        message["content"] = ""
    elif change == "wrong_model":
        doc["model"] = "other"
    elif change == "no_choices":
        doc["choices"] = []
    elif change == "truncated":
        choice["finish_reason"] = "length"
    elif change == "wrong_role":
        message["role"] = "user"
    elif change == "wrong_reply":
        message["content"] = "NOT READY"
    elif change == "no_usage":
        doc.pop("usage")
    elif change == "over_input":
        usage["prompt_tokens"] = 129
    elif change == "over_output":
        usage["completion_tokens"] = 17
    elif change == "invalid_count":
        usage["completion_tokens"] = True
    raw = b"not json" if change == "invalid_json" else json.dumps(doc).encode()
    duration = 5001 if change == "timeout" else 250
    assert mint._valid_probe(raw, args, duration) is (change == "ok")
    if change != "ok":
        monkeypatch.setattr(mint, "_read_secret", lambda path: "test")
        monkeypatch.setattr(mint, "_model_digest", lambda *args: "a" * 64)
        monkeypatch.setattr(mint, "time", SimpleNamespace(monotonic=iter([0, duration / 1000]).__next__))
        send = Mock(return_value=(200, raw))
        monkeypatch.setattr(mint, "_http_json", send)
        key = Mock()
        assert mint.mint_once(args, key) is False
        key.sign.assert_not_called()
        assert send.call_count == 1


def test_split_model_requires_all_shards_and_exact_manifest(tmp_path):
    from tools import mint_pool_receipt as mint

    first = tmp_path / "sample-00001-of-00002.gguf"
    second = tmp_path / "sample-00002-of-00002.gguf"
    first.write_bytes(b"first")
    pin = hashlib.sha256("".join(
        f"{hashlib.sha256(data).hexdigest()}  {p.name}\n"
        for p, data in [(first, b"first"), (second, b"second")]
    ).encode()).hexdigest()
    with pytest.raises(FileNotFoundError):
        mint.verify_split_model(first, pin)
    second.write_bytes(b"second")
    assert mint.verify_split_model(first, pin) == pin
    with pytest.raises(ValueError):
        mint.verify_split_model(second, pin)
    second.write_bytes(b"altered")
    with pytest.raises(ValueError):
        mint.verify_split_model(first, pin)


def test_home_breaker_fallback_keeps_canonical_expiry_after_private_reads(home_pin, monkeypatch):
    from types import SimpleNamespace
    import szl_resilience as resilience

    bh = home_pin
    clock = SimpleNamespace(now=0.0)
    monkeypatch.setattr(bh, "time", SimpleNamespace(monotonic=lambda: clock.now))
    cache = bh.TTLCache(ttl=10)
    monkeypatch.setattr(bh, "_probe_fabric_uncached", lambda nodes, *_: {"source": nodes[0]["name"]})
    initial = bh.probe_fabric_pool(cache=cache)
    assert initial["source"] == bh.BLACKWELL_ID
    custom = [{"name": "private"}]
    assert bh.probe_fabric_pool(nodes=custom, cache=cache, ttl=500)["source"] == "private"
    monkeypatch.setattr(resilience.FABRIC_BREAKER, "call", lambda fn, fallback, **kw: fallback(**kw))
    assert resilience.protected_probe_fabric_pool(cache=cache)["source"] == bh.BLACKWELL_ID
    for options in ({"nodes": custom}, {"force": True}, {"ttl": 500}, {"timeout": 0.2}, {"retries": 0}):
        result = resilience.protected_probe_fabric_pool(cache=cache, **options)
        assert result["status"] == "degraded" and "source" not in result
    clock.now = 10.0
    assert resilience.protected_probe_fabric_pool(cache=cache)["status"] == "degraded"


def test_pinned_refresh_retains_each_model_identity_during_rotation(home_pin, monkeypatch):
    from types import SimpleNamespace
    import threading

    bh = home_pin
    clock = SimpleNamespace(now=0.0)
    cache = bh.TTLCache(ttl=30)
    monkeypatch.setattr(bh, "_FABRIC_CACHE", cache)
    monkeypatch.setattr(bh, "time", SimpleNamespace(monotonic=lambda: clock.now))
    started, release = threading.Event(), threading.Event()
    calls = []

    def probe(nodes, *_):
        digest = bh.blackwell_pin()[1]
        calls.append(digest)
        if len(calls) == 2:
            started.set()
            assert release.wait(5)
        return {"fixture_digest": digest}

    monkeypatch.setattr(bh, "_probe_fabric_uncached", probe)
    old = bh.fabric_cache_key(bh.blackwell_pin())
    first = bh.probe_fabric_pool()
    clock.now = 29.0
    try:
        assert bh.probe_fabric_pool() is first
        assert started.wait(2)
        flight = cache._inflight[old]
        monkeypatch.setenv(bh.BLACKWELL_DIGEST_ENV, "b" * 64)
        new = bh.fabric_cache_key(bh.blackwell_pin())
        second = bh.probe_fabric_pool()
        assert second["fixture_digest"] == "b" * 64
    finally:
        release.set()
    flight.result(timeout=2)
    assert cache.peek(new) is second
    assert cache.peek(old)["fixture_digest"] == "a" * 64
    assert cache.peek() is None
    assert calls == ["a" * 64, "a" * 64, "b" * 64]


def test_rotated_pin_cannot_probe_a_new_forward_under_an_old_cache_key(home_pin, monkeypatch):
    bh = home_pin
    pinned = {"name": bh.BLACKWELL_ID, "_inventory_pin": bh.blackwell_pin()}
    monkeypatch.setenv(bh.BLACKWELL_PORT_ENV, "19766")
    monkeypatch.setattr(bh, "_blackwell_probe", lambda *args: pytest.fail("probe after rotation"))
    assert bh._build_node_probe(pinned, 0.1)()["reachable"] is False


@pytest.mark.parametrize("duration,accepted", [
    (0, False), (2.5, True), (5000, True), (5000.1, False), (True, False), (10**400, False),
])
def test_signed_home_duration_respects_probe_budget(
    home_pin, tmp_path, monkeypatch, two_keys, duration, accepted,
):
    node = home_pin.BLACKWELL_ID
    now = datetime.now(timezone.utc).replace(microsecond=0)
    key = two_keys[1]
    monkeypatch.setenv("A11OY_POOL_RECEIPT_TRUST_ROOTS", json.dumps([
        _root_entry(key, node_ids=[node]),
    ]))
    _place(tmp_path, key, _KEY_B, node, now, "home.dsse.json", duration_ms=duration)
    pool = _pool()
    pool["nodes"][0]["name"] = node
    assert contract.build_compute_pool_contract(pool, now)["nodes"][0]["ready"] is accepted


def test_duplicate_trust_binding_cannot_narrow_a_shared_key(home_pin, two_keys, monkeypatch):
    entry = _root_entry(two_keys[1], node_ids=[home_pin.BLACKWELL_ID])
    raw = json.dumps([entry]).replace('"node_ids":', '"node_ids":["other"],"node_ids":')
    monkeypatch.setenv("A11OY_POOL_RECEIPT_TRUST_ROOTS", raw)
    assert contract._pool_trust_roots() is None


@pytest.mark.parametrize("field", ["model_digest_sha256", "request_sha256", "response_sha256"])
def test_digest_must_be_a_string(field):
    payload = _payload(datetime.now(timezone.utc))
    payload[field] = int("1" * 64)
    assert not contract._valid_receipt_payload(payload)


@pytest.mark.parametrize("reachable", [True, False])
@pytest.mark.parametrize(
    "cached_at",
    [
        None,
        "",
        "not-a-timestamp",
        "2024-01-01T00:00:00",
        "0001-01-01T00:00:00+01:00",
        "stale",
        "future",
    ],
)
def test_stale_transport_probe_invalidates_reachability(
    tmp_path, monkeypatch, reachable, cached_at
):
    now = datetime.now(timezone.utc)
    pool = _pool(reachable=reachable)
    if cached_at == "stale":
        pool["cached_at"] = (now - timedelta(seconds=120)).isoformat()
    elif cached_at == "future":
        pool["cached_at"] = (now + timedelta(seconds=31)).isoformat()
    elif cached_at is None:
        pool.pop("cached_at", None)
    else:
        pool["cached_at"] = cached_at

    payload = _payload(now, serving=True)
    _write_signed(tmp_path, monkeypatch, payload)
    result = contract.build_compute_pool_contract(pool, now)

    node, = result["nodes"]
    assert node["inference_receipt"]["fresh"] is True
    assert node["reachability"]["value"] is None
    assert node["reachability"]["evidence_class"] == "UNKNOWN"
    assert node["state"] == "CONFIGURED"
    assert node["ready"] is False
    assert all(
        result["counts"][key] == 0
        for key in ("reachable", "discovered", "qualified", "serving", "ready")
    )


@pytest.mark.parametrize("age", [-30, 0, 119.999])
def test_probe_deadline_does_not_extend_receipt(tmp_path, monkeypatch, age):
    now = datetime.now(timezone.utc)
    monkeypatch.setenv("A11OY_POOL_RECEIPT_MAX_AGE_S", "60")
    pool = _pool()
    pool["cached_at"] = (now - timedelta(seconds=age)).isoformat()
    _write_signed(tmp_path, monkeypatch, _payload(now - timedelta(seconds=60, microseconds=1), serving=True))
    node, = contract.build_compute_pool_contract(pool, now)["nodes"]
    assert node["reachability"]["value"] is True
    assert node["inference_receipt"]["fresh"] is False
    assert node["state"] == "DISCOVERED" and node["ready"] is False


def test_pool_http_never_renews_old_probe(tmp_path, monkeypatch):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    now = datetime.now(timezone.utc)
    _write_signed(tmp_path, monkeypatch, _payload(now, serving=True))
    pool = _pool()
    monkeypatch.setattr(contract.szl_backend_hardening, "probe_fabric_pool", lambda: pool)
    app = FastAPI()
    contract.register(app)
    with TestClient(app) as client:
        route = "/api/a11oy/v1/compute-pool/v1"
        assert client.get(route).json()["counts"]["serving"] == 1
        pool["cached_at"] = (now - timedelta(minutes=3)).isoformat()
        response = client.get(route)
        assert response.status_code == 200 and response.headers["cache-control"] == "no-store"
        result = response.json()
        assert result["counts"]["serving"] == result["counts"]["ready"] == 0
        assert result["nodes"][0]["reachability"]["value"] is None
