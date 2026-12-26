"""Read-only graph read model: /api/a11oy/v1/graph/snapshot and /graph/nodes/{id}."""
import hashlib
import json
import sys
from pathlib import Path

from fastapi import FastAPI
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import szl_evidence_graph as ceg  # noqa: E402


def _client() -> TestClient:
    app = FastAPI()
    ceg.register(app, ns="a11oy")
    return TestClient(app)


def test_snapshot_projects_contract_fields() -> None:
    r = _client().get("/api/a11oy/v1/graph/snapshot")
    assert r.status_code == 200
    assert r.headers["cache-control"] == "no-store"
    d = r.json()
    for key in ("snapshot_id", "schema_rev", "generated_at", "scope", "authority", "exact_source_ref",
                "source_tree_sha", "snapshot_hash", "coverage", "expiry", "nodes", "edges"):
        assert key in d, key
    assert d["schema"] == "szl.graph-snapshot/v1"
    assert d["authority"] == "READ_ONLY_OBSERVATION"
    assert d["execution_authority"] is False
    assert d["source_tree_sha"] is None
    assert d["expiry"] is None
    assert set(d["coverage"]) >= {"expected", "observed", "unknown", "partial"}
    assert d["snapshot_id"] == "snap-" + d["snapshot_hash"]
    expect = hashlib.sha256(ceg.canonical_json(
        {"schema": "szl.graph-snapshot/v1", "nodes": d["nodes"], "edges": d["edges"]}).encode()).hexdigest()
    assert d["snapshot_hash"] == expect
    ids = [n["stable_id"] for n in d["nodes"]]
    assert len(ids) == len(set(ids))
    assert d["node_count"] == len(d["nodes"])
    assert d["edge_count"] == len(d["edges"])


def test_snapshot_nodes_match_evidence_graph_and_edges_are_declared_parents_only() -> None:
    c = _client()
    snap = c.get("/api/a11oy/v1/graph/snapshot").json()
    src = c.get("/api/a11oy/v1/evidence/graph").json()["graph"]
    returned = {e["receipt_id"] for e in src["edges"]}
    node_ids = {n["stable_id"] for n in snap["nodes"]}
    assert returned <= node_ids
    declared = {(p, e["receipt_id"]) for e in src["edges"] for p in e["parents"]}
    projected = {(l["from"], l["to"]) for l in snap["edges"]}
    assert projected == declared
    for n in snap["nodes"]:
        if n["stable_id"] not in returned:
            assert n["status"] == "MISSING"
    assert snap["source_graph_digest_sha256"] == src["digest_sha256"]


def test_snapshot_projection_marks_missing_parent_without_inventing_content() -> None:
    current = {
        "state": "OBSERVED",
        "reason": "TEST",
        "retrieved_at": "2026-12-26T00:00:00Z",
        "graph": {
            "digest_sha256": "d" * 64,
            "bounded": False,
            "total_input_edges": 1,
            "missing_parent_ids": ["edge-" + "c" * 64],
            "omitted_parent_ids": [],
            "edges": [{
                "receipt_id": "edge-" + "a" * 64,
                "subject": {"kind": "evaluation", "id": "sha256:" + "b" * 64},
                "parents": ["edge-" + "c" * 64],
                "verdict": "OBSERVED",
                "evidence": {"kind": "receipt-artifact", "signature_status": "UNVERIFIED"},
            }],
        },
    }
    m = ceg.graph_read_model(current)
    missing = [n for n in m["nodes"] if n["status"] == "MISSING"]
    assert len(missing) == 1
    assert missing[0]["stable_id"] == "edge-" + "c" * 64
    assert missing[0]["observed_at"] is None and missing[0]["proof_ref"] is None
    assert m["edges"][0]["parent_returned"] is False
    assert m["coverage"]["missing_parents"] == 1
    again = ceg.graph_read_model(json.loads(json.dumps(current)))
    assert again["snapshot_hash"] == m["snapshot_hash"]


def test_node_route_and_unknown_node() -> None:
    c = _client()
    snap = c.get("/api/a11oy/v1/graph/snapshot").json()
    nid = snap["nodes"][0]["stable_id"]
    r = c.get("/api/a11oy/v1/graph/nodes/" + nid)
    assert r.status_code == 200
    body = r.json()
    assert body["node"]["stable_id"] == nid
    assert body["snapshot_id"] == snap["snapshot_id"]
    assert all(e["from"] == nid or e["to"] == nid for e in body["incident_edges"])
    miss = c.get("/api/a11oy/v1/graph/nodes/edge-does-not-exist")
    assert miss.status_code == 404
    assert miss.json()["state"] == "UNAVAILABLE"


def test_snapshot_is_read_only_and_bounded() -> None:
    c = _client()
    assert c.post("/api/a11oy/v1/graph/snapshot").status_code == 405
    assert c.get("/api/a11oy/v1/graph/snapshot?limit=0").status_code == 422
    assert c.get("/api/a11oy/v1/graph/snapshot?limit=257").status_code == 422
    assert c.get("/api/a11oy/v1/graph/snapshot?limit=1").status_code == 200
