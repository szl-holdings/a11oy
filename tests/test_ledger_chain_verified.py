# SPDX-License-Identifier: Apache-2.0
"""chain_verified on the public ledger window is an honest boolean.

Keys here are throwaway test keys generated in-process; nothing is signed with a
production key and no fixture signature is committed.
"""
from __future__ import annotations

import base64
import copy
import hashlib
import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import szl_dsse  # noqa: E402
import szl_public_verify as szl_ledger_chain  # noqa: E402

ec = pytest.importorskip("cryptography.hazmat.primitives.asymmetric.ec")
from cryptography.hazmat.primitives import hashes, serialization  # noqa: E402

PTYPE = szl_dsse.KHIPU_PAYLOAD_TYPE


def _keypair():
    priv = ec.generate_private_key(ec.SECP256R1())
    pem = priv.public_key().public_bytes(
        serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo
    ).decode("ascii")
    return priv, pem


def _sign(priv, keyid: str, receipt: dict) -> dict:
    body = szl_dsse.canonical_json(receipt)
    sig = priv.sign(szl_dsse.pae(PTYPE, body), ec.ECDSA(hashes.SHA256()))
    return {
        "payloadType": PTYPE,
        "payload": base64.b64encode(body).decode("ascii"),
        "signatures": [{"sig": base64.b64encode(sig).decode("ascii"), "keyid": keyid}],
        "signed": True,
    }


def _chain(priv, keyid: str, n: int = 3) -> list[dict]:
    nodes: list[dict] = []
    for i in range(n):
        receipt = {"schema": "test.receipt/v1", "n": i}
        env = _sign(priv, keyid, receipt)
        parents = [nodes[-1]["digest"]] if nodes else []
        body = szl_dsse.canonical_json(receipt)
        digest = hashlib.sha256(body + b"".join(p.encode() for p in parents)).hexdigest()
        nodes.append({"index": i, "receipt": receipt, "dsse": env, "parents": parents,
                      "signed": True, "keyid": keyid, "digest": digest})
    return nodes


@pytest.fixture()
def trusted(monkeypatch):
    priv, pem = _keypair()
    keyid = szl_dsse.configure_runtime_public_key(pem)
    return priv, keyid


def _verify(nodes):
    return szl_ledger_chain.verify_ledger_window(
        nodes, verify_envelope=szl_dsse.verify_envelope,
        canonical_json=szl_dsse.canonical_json, payload_type=PTYPE)


def test_valid_trusted_chain_is_true(trusted):
    priv, keyid = trusted
    out = _verify(_chain(priv, keyid))
    assert out["chain_verified"] is True
    assert out["structure_verified"] is True
    assert out["chain_verification"] == "WINDOW_VERIFIED"
    assert out["chain_scope"] == "RETURNED_WINDOW_ONLY"
    assert out["signatures_verified"] == 3 and out["failures"] == []


def test_empty_window_is_false_not_null():
    out = _verify([])
    assert out["chain_verified"] is False
    assert out["structure_verified"] is False
    assert out["chain_verification"] == "NO_RECEIPTS_TO_VERIFY"


def test_unknown_key_id_is_rejected_with_no_fallback(trusted):
    # Signed by a real key, but under a key id the deployment does not trust.
    other_priv, _ = _keypair()
    out = _verify(_chain(other_priv, "9926bf69" + "0" * 56))
    assert out["chain_verified"] is False
    assert out["structure_verified"] is True  # structure is fine; trust is not
    assert any(f["check"] == "signature" for f in out["failures"])


def test_valid_signature_under_untrusted_key_does_not_pass_even_if_keyid_claims_trusted(trusted):
    _, keyid = trusted
    other_priv, _ = _keypair()  # signature is by another key but claims the trusted key id
    out = _verify(_chain(other_priv, keyid))
    assert out["chain_verified"] is False


def test_tampered_payload_fails_structure(trusted):
    priv, keyid = trusted
    nodes = _chain(priv, keyid)
    forged = {"schema": "test.receipt/v1", "n": 99}
    nodes[1]["dsse"]["payload"] = base64.b64encode(szl_dsse.canonical_json(forged)).decode("ascii")
    out = _verify(nodes)
    assert out["chain_verified"] is False
    assert out["structure_verified"] is False


def test_broken_parent_link_fails(trusted):
    priv, keyid = trusted
    nodes = _chain(priv, keyid)
    nodes[2]["parents"] = ["a" * 64]
    out = _verify(nodes)
    assert out["chain_verified"] is False
    assert any(f["check"] in ("parent_link", "digest") for f in out["failures"])


def test_unsigned_node_fails(trusted):
    priv, keyid = trusted
    nodes = _chain(priv, keyid)
    nodes[0]["dsse"]["signatures"] = []
    nodes[0]["dsse"]["signed"] = False
    nodes[0]["signed"] = False
    out = _verify(nodes)
    assert out["chain_verified"] is False
    assert any("unsigned" in f["reason"] for f in out["failures"])


def test_legacy_alias_key_id_is_not_accepted_by_the_window_check(trusted):
    priv, _ = trusted
    out = _verify(_chain(priv, szl_dsse.KEYID))
    assert out["chain_verified"] is False


def test_malformed_node_never_raises():
    out = _verify([{"index": 0}, "junk", None])  # type: ignore[list-item]
    assert out["chain_verified"] is False
    assert out["structure_verified"] is False


def test_result_never_null_and_input_not_mutated(trusted):
    priv, keyid = trusted
    nodes = _chain(priv, keyid)
    before = copy.deepcopy(nodes)
    out = _verify(nodes)
    assert nodes == before
    assert isinstance(out["chain_verified"], bool) and isinstance(out["structure_verified"], bool)

@pytest.mark.parametrize("bad_index", [-1, True, False, 1.0, "0", None])
def test_single_node_window_rejects_non_integer_or_negative_index(trusted, bad_index):
    priv, keyid = trusted
    nodes = _chain(priv, keyid, 1)
    nodes[0]["index"] = bad_index
    out = _verify(nodes)
    assert out["chain_verified"] is False
    assert out["structure_verified"] is False
    assert any(f["check"] == "index" for f in out["failures"])


def test_bool_index_cannot_masquerade_as_consecutive_integers(trusted):
    priv, keyid = trusted
    nodes = _chain(priv, keyid, 2)
    nodes[0]["index"] = False  # False == 0 and True == 1 would otherwise look consecutive
    nodes[1]["index"] = True
    out = _verify(nodes)
    assert out["chain_verified"] is False
    assert any(f["check"] == "index" for f in out["failures"])


def test_node_keyid_must_match_the_signed_envelope_keyid(trusted):
    priv, keyid = trusted
    nodes = _chain(priv, keyid)
    nodes[1]["keyid"] = "f" * 64  # metadata re-attributed to a different key id
    out = _verify(nodes)
    assert out["chain_verified"] is False
    assert out["structure_verified"] is True
    assert out["signatures_verified"] == 2
    assert any(f["check"] == "keyid" for f in out["failures"])


@pytest.mark.parametrize("bad_keyid", [None, 7, ["x"], ""])
def test_node_keyid_of_wrong_type_or_empty_fails(trusted, bad_keyid):
    priv, keyid = trusted
    nodes = _chain(priv, keyid)
    nodes[0]["keyid"] = bad_keyid
    out = _verify(nodes)
    assert out["chain_verified"] is False


def test_node_that_omits_keyid_keeps_existing_behaviour(trusted):
    priv, keyid = trusted
    nodes = _chain(priv, keyid)
    for n in nodes:
        del n["keyid"]
    out = _verify(nodes)
    assert out["chain_verified"] is True
    assert out["signatures_verified"] == 3


# ---------------------------------------------------------------------------
# Route level: GET /api/a11oy/v1/ledger reports the computed boolean.
# ---------------------------------------------------------------------------

class _FakeDag:
    def __init__(self, nodes):
        self._nodes = nodes

    def recent(self, n=10):
        return self._nodes[-n:]


def _route_get(nodes):
    pytest.importorskip("fastapi")
    pytest.importorskip("httpx")
    from fastapi.testclient import TestClient
    import serve

    previous = getattr(serve.app.state, "szl_khipu_dag", None)
    serve.app.state.szl_khipu_dag = _FakeDag(nodes)
    try:
        return TestClient(serve.app).get("/api/a11oy/v1/ledger").json()
    finally:
        serve.app.state.szl_khipu_dag = previous


def test_ledger_route_reports_true_for_trusted_signed_window(trusted):
    priv, keyid = trusted
    body = _route_get(_chain(priv, keyid))
    assert body["chain_verified"] is True
    assert body["structure_verified"] is True
    assert body["chain_verification"] == "WINDOW_VERIFIED"
    assert body["count"] == 3
    # the public view still never exposes the envelope or signature bytes
    assert all("dsse" not in r and "sig" not in r for r in body["receipts"])
    assert body["receipt_minted"] is False


def test_ledger_route_reports_false_for_unknown_signer(trusted):
    other_priv, _ = _keypair()
    body = _route_get(_chain(other_priv, "9926bf69" + "0" * 56))
    assert body["chain_verified"] is False
    assert body["chain_verification"] == "WINDOW_NOT_VERIFIED"
    assert body["chain_failures"]


class _BrokenDag:
    def recent(self, n=10):
        raise RuntimeError("store unavailable")


def test_ledger_route_503_keeps_the_chain_field_shape():
    pytest.importorskip("fastapi")
    pytest.importorskip("httpx")
    from fastapi.testclient import TestClient
    import serve

    previous = getattr(serve.app.state, "szl_khipu_dag", None)
    serve.app.state.szl_khipu_dag = _BrokenDag()
    try:
        resp = TestClient(serve.app).get("/api/a11oy/v1/ledger")
    finally:
        serve.app.state.szl_khipu_dag = previous
    body = resp.json()
    assert resp.status_code == 503
    assert body["chain_verified"] is False and body["structure_verified"] is False
    assert body["chain_nodes_checked"] == 0
    assert body["chain_signatures_verified"] == 0
    assert body["chain_failures"] == []
    ok = _route_get([])
    assert set(k for k in ok if k.startswith("chain_")) <= set(k for k in body if k.startswith("chain_"))


def test_ledger_route_reports_false_for_keyid_mismatch(trusted):
    priv, keyid = trusted
    nodes = _chain(priv, keyid)
    nodes[0]["keyid"] = "e" * 64
    body = _route_get(nodes)
    assert body["chain_verified"] is False
    assert any(f["check"] == "keyid" for f in body["chain_failures"])

