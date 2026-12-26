# SPDX-License-Identifier: Apache-2.0
"""Ledger window: explicit order field and anchored window start.

The ledger route returns its window oldest-first; the order field says so, so
receipts[0] is never read as the newest. A window that starts after genesis must
be anchored to exactly one parent digest, or structure_verified is false.
"""
import base64
import copy
import hashlib


def _dag(monkeypatch, count=3):
    import serve
    import szl_provenance

    dag = szl_provenance._KhipuDAG("a11oy")
    dag.managed = False
    for index in range(count):
        dag.append_signed({
            "schema": "szl.a11oy.policy_decision/v1",
            "op": "policy/evaluate",
            "decision": "allow",
            "action_id": f"order-anchor-{index}",
        })
    monkeypatch.setattr(serve.app.state, "szl_khipu_dag", dag, raising=False)
    return serve, dag


def _verify(nodes):
    import szl_dsse
    import szl_public_verify

    return szl_public_verify.verify_ledger_window(
        nodes,
        verify_envelope=szl_dsse.verify_envelope,
        canonical_json=szl_dsse.canonical_json,
        payload_type=szl_dsse.KHIPU_PAYLOAD_TYPE,
    )


def test_anchored_tail_window_keeps_structure(monkeypatch):
    _, dag = _dag(monkeypatch)
    assert _verify(copy.deepcopy(dag.recent(2)))["structure_verified"] is True


def test_unanchored_window_start_after_genesis_fails_structure(monkeypatch):
    _, dag = _dag(monkeypatch)
    window = copy.deepcopy(dag.recent(2))
    assert window[0]["index"] == 1
    body = base64.b64decode(window[0]["dsse"]["payload"])
    # Re-root the first node as if it had no parent, with a self-consistent digest.
    window[0]["parents"] = []
    window[0]["digest"] = hashlib.sha256(body).hexdigest()
    window[1]["parents"] = [window[0]["digest"]]
    body1 = base64.b64decode(window[1]["dsse"]["payload"])
    window[1]["digest"] = hashlib.sha256(body1 + window[0]["digest"].encode()).hexdigest()
    report = _verify(window)
    assert report["structure_verified"] is False
    assert report["chain_verified"] is False
    assert any(f["check"] == "parent_link" and f["index"] == 1 for f in report["failures"])


def test_route_states_ascending_order(monkeypatch):
    from fastapi.testclient import TestClient
    import serve

    with TestClient(serve.app) as client:
        _, dag = _dag(monkeypatch)
        body = client.get("/api/a11oy/v1/ledger").json()
        assert body["order"].startswith("ascending by index")
        indexes = [r["index"] for r in body["receipts"]]
        assert indexes == sorted(indexes) == [0, 1, 2]
        assert body["receipt_minted"] is False
