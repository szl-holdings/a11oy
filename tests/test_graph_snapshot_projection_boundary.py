"""Synthetic public graph projection and read-only detail boundary regressions."""

import unittest
from unittest.mock import patch
from fastapi import FastAPI
from fastapi.testclient import TestClient

import szl_evidence_graph as ceg


def synthetic_pair():
    missing = "edge-" + "f" * 64
    # Reproducibly choose a parent sorted after the child so limit=1 omits it.
    for n in range(128):
        parent = ceg.EvidenceEdge(subject={"kind": "fixture", "id": "parent-" + str(n)})
        child = ceg.EvidenceEdge(
            subject={"kind": "fixture", "id": "child"},
            parents=(parent.receipt_id, missing),
        )
        if child.receipt_id < parent.receipt_id and parent.receipt_id != missing:
            return parent, child, missing
    raise AssertionError("synthetic order fixture unavailable")


def graph_response(edges, limit=1):
    return {"schema": ceg.GRAPH_SCHEMA, "state": "OBSERVED",
            "retrieved_at": "2026-12-26T00:00:00Z",
            "graph": ceg.graph_snapshot(edges, max_edges=limit,
                                        observed_at="2026-12-26T00:00:00Z")}


class ProjectionBoundaryTests(unittest.TestCase):
    def test_bounded_parent_classification_and_coverage_units(self):
        parent, child, missing = synthetic_pair()
        source = graph_response([parent, child])
        self.assertEqual(source["graph"]["omitted_parent_ids"], [parent.receipt_id])
        self.assertEqual(source["graph"]["missing_parent_ids"], [missing])
        model = ceg.graph_read_model(source)
        nodes = {n["stable_id"]: n for n in model["nodes"]}
        links = {e["from"]: e for e in model["edges"]}
        self.assertEqual(nodes[parent.receipt_id]["status"], "OMITTED_IN_VIEW")
        self.assertEqual(nodes[missing]["status"], "MISSING")
        self.assertEqual(links[parent.receipt_id]["parent_resolution"], "OMITTED_IN_VIEW")
        self.assertEqual(links[missing]["parent_resolution"], "MISSING")
        self.assertIsNone(nodes[parent.receipt_id]["proof_ref"])
        self.assertIsNone(nodes[parent.receipt_id]["observed_at"])
        self.assertEqual(model["coverage"]["missing_parents"], 1)
        self.assertEqual(model["coverage"]["omitted_parents"], 1)
        self.assertEqual(model["coverage"]["unreturned_parents"], 2)
        self.assertEqual(model["coverage"]["expected_scope"], "INPUT_EVIDENCE_EDGES")
        self.assertEqual(model["coverage"]["observed_scope"], "RETURNED_EVIDENCE_EDGES")
        self.assertEqual(model["coverage"]["unknown_scope"], "DECLARED_PARENT_IDS_NOT_RETURNED")
        self.assertIs(model["execution_authority"], False)
        self.assertEqual(model["snapshot_hash_scope"], "PROJECTED_NODES_AND_EDGES")

    def test_missing_or_conflicting_parent_classification_remains_unresolved(self):
        parent, child, missing = synthetic_pair()
        for conflicting in (False, True):
            source = graph_response([parent, child])
            if conflicting:
                source["graph"]["missing_parent_ids"].append(parent.receipt_id)
            else:
                del source["graph"]["omitted_parent_ids"]
            m = ceg.graph_read_model(source)
            node = next(n for n in m["nodes"] if n["stable_id"] == parent.receipt_id)
            self.assertEqual(node["status"], "UNRESOLVED_IN_VIEW")
            self.assertIsNone(node["claims_verified"])

    def test_node_detail_binds_same_bounded_projection_or_returns_conflict(self):
        parent, child, missing = synthetic_pair()
        captured = graph_response([parent], limit=1)
        captured["captured_at"] = "2026-12-26T00:00:00Z"
        app = FastAPI()
        with patch.object(ceg, "environment_snapshot", return_value=captured), patch.object(
                ceg, "_load_receipt_bundle", return_value=((child,), {
                    "state": "OBSERVED", "reason": "SYNTHETIC_FIXTURE"})):
            ceg.register(app, ns="a11oy")
        client = TestClient(app)
        snap = client.get("/api/a11oy/v1/graph/snapshot?limit=1").json()
        route = "/api/a11oy/v1/graph/nodes/" + parent.receipt_id
        good = client.get(route, params={"limit": 1, "snapshot_id": snap["snapshot_id"]})
        self.assertEqual(good.status_code, 200)
        self.assertEqual(good.json()["snapshot_binding"], "MATCHED_PROJECTED_CONTENT")
        self.assertEqual(good.json()["node"]["status"], "OMITTED_IN_VIEW")
        self.assertEqual(good.json()["snapshot_id"], snap["snapshot_id"])
        self.assertEqual(good.json()["snapshot_hash_scope"], "PROJECTED_NODES_AND_EDGES")

        mismatch = client.get(route, params={"snapshot_id": snap["snapshot_id"]})
        self.assertEqual(mismatch.status_code, 409)
        self.assertEqual(mismatch.json()["reason"], "SNAPSHOT_CHANGED")
        self.assertNotIn("node", mismatch.json())
        self.assertNotEqual(mismatch.json()["snapshot_id"], snap["snapshot_id"])
        self.assertEqual(mismatch.headers["cache-control"], "no-store")
        self.assertEqual(client.get(route, params={"snapshot_id": "snap-invalid"}).status_code, 400)
        unpinned = client.get(route)
        self.assertEqual(unpinned.status_code, 200)
        self.assertEqual(unpinned.json()["snapshot_binding"], "UNPINNED_CURRENT_PROJECTION")
        self.assertIs(unpinned.json()["execution_authority"], False)


if __name__ == "__main__":
    unittest.main()
