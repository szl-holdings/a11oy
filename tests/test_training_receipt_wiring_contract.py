"""CPU-only contract tests for szl.training_receipt_wiring.v1.

Deterministic. No network, no GPU, no trainer, no signing of real receipts.
The Ed25519 keypair used below is generated in-process for the test only and
is never written to disk.
"""
from __future__ import annotations

import base64
import copy
import hashlib
import importlib.util
import json
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
CONTRACT = ROOT / "contracts" / "training-receipt-wiring"
_spec = importlib.util.spec_from_file_location("trw_validator", CONTRACT / "validator.py")
V = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(V)

SNAPSHOT = Path("/var/tmp/dojo-live-snapshot-20261219-fresh/receipts/simi/simi_receipt.json")
COFFEE_BINDING = ROOT / "receipts" / "coffee-material-binding.json"  # present in dojo-living-anatomy only

RECEIPT = json.dumps({"kind": "simi_gpu_training", "steps": 1200, "utc": "2026-12-19T23:56:46Z"},
                     sort_keys=True).encode()
RECEIPT_SHA = hashlib.sha256(RECEIPT).hexdigest()
FEED = b'{"feed":"fixture","entries":8}'
FEED_SHA = hashlib.sha256(FEED).hexdigest()
SRC_SHA = hashlib.sha256(b"source").hexdigest()


def base(surface, **kw):
    env = {
        "schema": "szl.training_receipt_wiring.v1",
        "surface": surface,
        "subject": {"kind": "student", "id": "SIMI"},
        "training_receipt": {"sha256": RECEIPT_SHA, "kind": "simi_gpu_training"},
        "claims": {},
    }
    env.update(kw)
    return env


def sb_block(rights="public-open", read=True):
    rr = None
    if read:
        rr = {"target": "feed", "sha256": FEED_SHA, "read_at_utc": "2026-12-26T15:00:00Z",
              "derived_from": [{"source": "SZLHOLDINGS/example", "sha256": SRC_SHA, "rights": rights}]}
    return {"read_receipt": rr, "training_authority": "NONE"}


def signed_fixture():
    ed = pytest.importorskip("cryptography.hazmat.primitives.asymmetric.ed25519")
    from cryptography.hazmat.primitives import serialization
    key = ed.Ed25519PrivateKey.generate()
    pub = key.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)
    sig = key.sign(RECEIPT)
    return base64.b64encode(sig).decode(), {"keys": {"test-root": base64.b64encode(pub).decode()}}


# ---------- schema file ----------

def test_schema_file_is_valid_json_schema():
    schema = json.loads((CONTRACT / "envelope.schema.json").read_text())
    assert schema["properties"]["schema"]["const"] == V.SCHEMA_ID
    js = pytest.importorskip("jsonschema")
    js.Draft202012Validator.check_schema(schema)
    js.Draft202012Validator(schema).validate(base("living_anatomy"))
    bad = base("living_anatomy", unexpected=1)
    with pytest.raises(js.ValidationError):
        js.Draft202012Validator(schema).validate(bad)


# ---------- valid receipts ----------

def test_valid_unsigned_receipt_is_bound_but_unverified():
    res = V.validate(base("living_anatomy"), RECEIPT)
    assert res["decision"] == "ACCEPT_UNVERIFIED"
    assert res["receipt_state"] == "PRESENT"
    assert res["signature_state"] == "SIGNATURE_ABSENT"
    assert res["evidence_state"] == "UNVERIFIED"
    assert res["surface_state"] == "RECEIPT_BOUND_UNVERIFIED"
    assert res["live"] is False and res["publication_eligible"] is False


def test_deterministic_output():
    a = V.validate(base("living_anatomy"), RECEIPT)
    b = V.validate(copy.deepcopy(base("living_anatomy")), bytes(RECEIPT))
    assert V.canonical_bytes(a) == V.canonical_bytes(b)


@pytest.mark.skipif(not SNAPSHOT.exists(), reason="dojo snapshot receipt copy not on this machine")
def test_real_snapshot_simi_receipt_bytes_bind_unsigned():
    data = SNAPSHOT.read_bytes()
    env = base("living_anatomy")
    env["training_receipt"] = {"sha256": hashlib.sha256(data).hexdigest(), "kind": "simi_gpu_training",
                               "source": "snapshot receipts/simi/simi_receipt.json"}
    res = V.validate(env, data)
    assert res["decision"] == "ACCEPT_UNVERIFIED"
    assert res["signature_state"] == "SIGNATURE_ABSENT"


# ---------- missing receipt ----------

def test_missing_receipt_is_not_run_and_unknown():
    env = base("living_anatomy", training_receipt=None)
    res = V.validate(env, None)
    assert res["decision"] == "ABSTAIN"
    assert res["receipt_state"] == "NOT_RUN"
    assert res["evidence_state"] == "UNKNOWN"
    assert res["surface_state"] == "NOT_RUN"


@pytest.mark.parametrize("claim", ["live", "measured", "publication_eligible", "wired"])
def test_missing_receipt_cannot_claim(claim):
    env = base("living_anatomy", training_receipt=None, claims={claim: True})
    res = V.validate(env, None)
    assert res["decision"] == "REJECT"
    assert any("OVERCLAIM" in e for e in res["errors"])


def test_fallback_used_rejected():
    res = V.validate(base("living_anatomy", fallback_used=True), RECEIPT)
    assert res["decision"] == "REJECT"
    assert any("SILENT_FALLBACK" in e for e in res["errors"])


def test_rendered_from_receipt_without_receipt_rejected():
    env = base("living_anatomy", training_receipt=None, living_anatomy={"rendered_from": "training_receipt"})
    res = V.validate(env, None)
    assert res["decision"] == "REJECT"


def test_reference_without_bytes_rejected():
    res = V.validate(base("living_anatomy"), None)
    assert res["decision"] == "REJECT"
    assert res["receipt_state"] == "UNKNOWN"


# ---------- hash mismatch ----------

def test_hash_mismatch_rejected():
    res = V.validate(base("living_anatomy"), RECEIPT + b" ")
    assert res["decision"] == "REJECT"
    assert res["receipt_state"] == "HASH_MISMATCH"


# ---------- schema drift ----------

@pytest.mark.parametrize("mutate", [
    lambda e: e.update(schema="szl.training_receipt.v2"),
    lambda e: e.update(surface="other"),
    lambda e: e.update(extra_field=1),
    lambda e: e["training_receipt"].update(sha256=RECEIPT_SHA.upper()),
    lambda e: e["claims"].update(live="yes"),
    lambda e: e.pop("subject"),
])
def test_schema_drift_rejected(mutate):
    env = base("living_anatomy")
    mutate(env)
    res = V.validate(env, RECEIPT)
    assert res["decision"] == "REJECT"
    assert res["errors"]


def test_non_object_envelope_rejected():
    assert V.validate(["not", "an", "object"])["decision"] == "REJECT"


# ---------- signatures / trust root ----------

def test_signed_without_trust_root_stays_unverified():
    sig, _ = signed_fixture()
    env = base("living_anatomy")
    env["training_receipt"]["signature"] = {"alg": "ed25519", "key_id": "test-root", "value_b64": sig}
    res = V.validate(env, RECEIPT, None)
    assert res["signature_state"] == "SIGNED_UNVERIFIED"
    assert res["trust_root_state"] == "TRUST_ROOT_UNKNOWN"
    assert res["decision"] == "ACCEPT_UNVERIFIED"
    env["claims"] = {"measured": True}
    assert V.validate(env, RECEIPT, None)["decision"] == "REJECT"


def test_signed_with_external_trust_root_verifies():
    sig, roots = signed_fixture()
    env = base("living_anatomy")
    env["training_receipt"]["signature"] = {"alg": "ed25519", "key_id": "test-root", "value_b64": sig}
    res = V.validate(env, RECEIPT, roots)
    assert res["signature_state"] == "SIGNED_VERIFIED"
    assert res["decision"] == "ACCEPT_BOUND"
    assert res["evidence_state"] == "VERIFIED"
    assert res["publication_eligible"] is False  # eligibility is never granted by this validator


def test_bad_signature_rejected():
    sig, roots = signed_fixture()
    env = base("living_anatomy")
    raw = bytearray(base64.b64decode(sig))
    raw[0] ^= 0xFF
    env["training_receipt"]["signature"] = {"alg": "ed25519", "key_id": "test-root",
                                            "value_b64": base64.b64encode(bytes(raw)).decode()}
    res = V.validate(env, RECEIPT, roots)
    assert res["decision"] == "REJECT"
    assert res["signature_state"] == "SIGNATURE_INVALID"


# ---------- second brain (J64) ----------

def test_second_brain_without_read_receipt_is_not_wired():
    res = V.validate(base("second_brain", second_brain=sb_block(read=False)), RECEIPT)
    assert res["decision"] == "ABSTAIN"
    assert res["surface_state"] == "NOT_WIRED"
    assert res["training_authority"] == "NONE"


def test_second_brain_wired_claim_without_read_receipt_rejected():
    res = V.validate(base("second_brain", second_brain=sb_block(read=False), claims={"wired": True}), RECEIPT)
    assert res["decision"] == "REJECT"


def test_second_brain_valid_read_receipt_bound():
    res = V.validate(base("second_brain", second_brain=sb_block()), RECEIPT, None, {"second_brain_read": FEED})
    assert res["surface_state"] == "READ_RECEIPT_BOUND"
    assert res["decision"] == "ACCEPT_UNVERIFIED"


def test_second_brain_content_hash_mismatch_rejected():
    res = V.validate(base("second_brain", second_brain=sb_block()), RECEIPT, None, {"second_brain_read": FEED + b"x"})
    assert res["decision"] == "REJECT"


@pytest.mark.parametrize("rights", ["all-rights-reserved", "review-only", "held-out-eval", "unknown"])
def test_second_brain_denied_rights(rights):
    res = V.validate(base("second_brain", second_brain=sb_block(rights=rights)), RECEIPT, None, {"second_brain_read": FEED})
    assert res["decision"] == "REJECT"
    assert res["surface_state"] == "DENIED"


def test_second_brain_authority_cannot_be_granted():
    blk = sb_block()
    blk["training_authority"] = "FULL"
    res = V.validate(base("second_brain", second_brain=blk), RECEIPT, None, {"second_brain_read": FEED})
    assert res["decision"] == "REJECT"


def test_second_brain_lineage_required():
    blk = sb_block()
    blk["read_receipt"]["derived_from"] = []
    res = V.validate(base("second_brain", second_brain=blk), RECEIPT, None, {"second_brain_read": FEED})
    assert res["decision"] == "REJECT"
    assert any("LINEAGE_MISSING" in e for e in res["errors"])


def test_second_brain_target_outside_contract_denied():
    blk = sb_block()
    blk["read_receipt"]["target"] = "monday_eval"
    res = V.validate(base("second_brain", second_brain=blk), RECEIPT, None, {"second_brain_read": FEED})
    assert res["decision"] == "REJECT"


# ---------- COFFEE (J62) ----------

def coffee_binding_fixture():
    doc = {"receipt_sha256": "a" * 64, "receipt": {"inputs_sha256": {"coffee_program": "b" * 64}}}
    data = json.dumps(doc, sort_keys=True).encode()
    mb = {"binding_sha256": hashlib.sha256(data).hexdigest(), "receipt_sha256": "a" * 64,
          "coffee_program_sha256": "b" * 64, "contract_id": "szl-verified-frontier/coffee_tmm_1d:v1",
          "physical_validation": "NOT_RUN", "honesty": "MODELED"}
    return data, mb


def test_coffee_material_certificate_is_not_training_wiring():
    data, mb = coffee_binding_fixture()
    env = base("coffee", coffee={"material_binding": mb, "training_binding": None})
    res = V.validate(env, RECEIPT, None, {"coffee_binding": data})
    assert res["surface_state"] == "NOT_WIRED"
    assert res["decision"] == "ABSTAIN"


def test_coffee_wired_claim_from_material_certificate_rejected():
    data, mb = coffee_binding_fixture()
    env = base("coffee", coffee={"material_binding": mb, "training_binding": None}, claims={"wired": True})
    assert V.validate(env, RECEIPT, None, {"coffee_binding": data})["decision"] == "REJECT"


def test_coffee_binding_hash_mismatch_rejected():
    data, mb = coffee_binding_fixture()
    env = base("coffee", coffee={"material_binding": mb})
    assert V.validate(env, RECEIPT, None, {"coffee_binding": data + b"\n"})["decision"] == "REJECT"


def test_coffee_abstention_preserved():
    env = base("coffee", coffee={"material_binding": None, "abstained": True})
    res = V.validate(env, RECEIPT)
    assert res["surface_state"] == "ABSTAINED"
    assert res["decision"] == "ABSTAIN"


def test_coffee_abstention_with_wiring_claim_rejected():
    env = base("coffee", coffee={"material_binding": None, "abstained": True}, claims={"wired": True})
    assert V.validate(env, RECEIPT)["decision"] == "REJECT"


def test_coffee_training_binding_must_match_receipt():
    data, mb = coffee_binding_fixture()
    tb = {"training_receipt_sha256": "c" * 64, "coffee_corpus_sha256": "d" * 64}
    env = base("coffee", coffee={"material_binding": mb, "training_binding": tb})
    assert V.validate(env, RECEIPT, None, {"coffee_binding": data})["decision"] == "REJECT"
    tb["training_receipt_sha256"] = RECEIPT_SHA
    res = V.validate(env, RECEIPT, None, {"coffee_binding": data})
    assert res["surface_state"] == "TRAINING_BINDING_PRESENT_UNVERIFIED"
    assert res["decision"] == "ACCEPT_UNVERIFIED"


@pytest.mark.skipif(not COFFEE_BINDING.exists(), reason="repo has no COFFEE material binding file")
def test_real_dojo_coffee_binding_checks_and_stays_not_wired():
    data = COFFEE_BINDING.read_bytes()
    doc = json.loads(data)
    mb = {"binding_sha256": hashlib.sha256(data).hexdigest(), "receipt_sha256": doc["receipt_sha256"],
          "coffee_program_sha256": doc["receipt"]["inputs_sha256"]["coffee_program"],
          "contract_id": doc["receipt"]["contract_id"], "physical_validation": doc.get("physical_validation"),
          "honesty": doc.get("honesty")}
    env = base("coffee", training_receipt=None, coffee={"material_binding": mb, "training_binding": None})
    res = V.validate(env, None, None, {"coffee_binding": data})
    assert res["errors"] == []
    assert res["surface_state"] == "NOT_WIRED"
    assert res["receipt_state"] == "NOT_RUN"


# ---------- Lambda (Conjecture 1) ----------

def lam(**kw):
    d = {"role": "advisory", "provenance": "CONJECTURE_1", "advisory_only": True,
         "formula": "Lambda (Conjecture 1 \u2014 advisory, NOT a theorem)", "lambda_value": 0.62, "gate_effect": "NONE"}
    d.update(kw)
    return d


def test_lambda_advisory_unsigned_receipt():
    res = V.validate(base("lambda_conjecture_1", lambda_conjecture_1=lam()), RECEIPT)
    assert res["decision"] == "ACCEPT_UNVERIFIED"
    assert res["surface_state"] == "ADVISORY_RECEIPT_BOUND_UNVERIFIED"
    assert res["advisory_only"] is True


def test_lambda_missing_receipt_not_run():
    res = V.validate(base("lambda_conjecture_1", training_receipt=None, lambda_conjecture_1=lam(lambda_value=None)), None)
    assert res["surface_state"] == "ADVISORY_NOT_RUN"
    assert res["decision"] == "ABSTAIN"


@pytest.mark.parametrize("change", [
    {"role": "gate"}, {"provenance": "THEOREM"}, {"advisory_only": False},
    {"formula": "Lambda (theorem)"}, {"gate_effect": "PASS"}, {"lambda_value": 1.0},
])
def test_lambda_boundary_violations_rejected(change):
    res = V.validate(base("lambda_conjecture_1", lambda_conjecture_1=lam(**change)), RECEIPT)
    assert res["decision"] == "REJECT"


def test_lambda_never_publication_eligible_even_if_signed():
    sig, roots = signed_fixture()
    env = base("lambda_conjecture_1", lambda_conjecture_1=lam(), claims={"publication_eligible": True})
    env["training_receipt"]["signature"] = {"alg": "ed25519", "key_id": "test-root", "value_b64": sig}
    res = V.validate(env, RECEIPT, roots)
    assert res["decision"] == "REJECT"
    assert any("ADVISORY_BOUNDARY" in e for e in res["errors"])


def test_lambda_live_claim_unsigned_rejected():
    env = base("lambda_conjecture_1", lambda_conjecture_1=lam(), claims={"live": True})
    assert V.validate(env, RECEIPT)["decision"] == "REJECT"
