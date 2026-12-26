"""/holo renders live readback and honest UNAVAILABLE / EMPTY / IDLE states."""
from pathlib import Path

from fastapi.testclient import TestClient

import serve

ROOT = Path(__file__).resolve().parents[1]
HOLO = (ROOT / "web" / "holo.html").read_text(encoding="utf-8")


def test_holo_route_serves_page():
    r = TestClient(serve.app).get("/holo")
    assert r.status_code == 200
    assert "text/html" in r.headers["content-type"]
    assert "PROOF-DAG" in r.text


def test_holo_has_no_hardcoded_sample_data():
    for marker in ["SAMPLE", "node-A", "node-B", "node-C", "node-D", "Math.sin",
                   '"ingest"', '"classify"', "lambda: 0.38", "SIGN A RECEIPT"]:
        assert marker not in HOLO, marker


def test_holo_reads_live_endpoints():
    for endpoint in ["/api/a11oy/v1/evidence/graph", "/api/a11oy/v1/lambda",
                     "/api/a11oy/v1/ledger", "/api/a11oy/v1/mesh/state"]:
        assert endpoint in HOLO, endpoint
    assert "fetch(" in HOLO


def test_holo_declares_honest_states():
    for state in ["UNAVAILABLE", "EMPTY", "IDLE", "LIVE"]:
        assert state in HOLO, state
    assert "Conjecture 1" in HOLO


def test_holo_relationship_table_is_accessible():
    assert "<caption>" in HOLO
    assert HOLO.count('scope="col"') >= 4
