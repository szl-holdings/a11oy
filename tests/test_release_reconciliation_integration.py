"""STAGED integration test — intentionally not run by the source-only lane.

Enable only in an approved integration environment with a real verified registry:
  SZL_RELEASE_REGISTRY_INTEGRATION=1 SZL_RELEASE_REGISTRY_PATH=/path/to/registry.json
No production deployment, network probe, or write is performed by this test.
"""

from __future__ import annotations

import os

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

import szl_release_reconciliation as srr
from routers import build_receipt


pytestmark = pytest.mark.integration


@pytest.mark.skipif(
    not (os.getenv("SZL_RELEASE_REGISTRY_INTEGRATION") and os.getenv(srr.REGISTRY_ENV)),
    reason="staged integration test: approved verified registry is not configured",
)
def test_configured_registry_endpoint_readback():
    app = FastAPI()
    build_receipt.register(app)
    client = TestClient(app)
    response = client.get("/api/a11oy/v1/release/reconciliation?limit=100&offset=0")
    assert response.status_code == 200
    payload = response.json()
    assert payload["state"] in {"PRODUCTION_READY", "DEGRADED", "STALE", "UNKNOWN", "DENIED"}
    assert payload["honesty"]["read_only"] is True
    assert payload["honesty"]["placeholder_data"] is False
    if payload["registry"]["status"] == "VERIFIED":
        assert payload["graph"]["verified_only"] is True
        assert all(node.get("evidence_link") for node in payload["graph"]["nodes"])
        node_ids = {node["id"] for node in payload["graph"]["nodes"]}
        if payload["pagination"]["total"] <= 100:
            assert node_ids == {item["service"] for item in payload["items"]}
    else:
        assert payload["items"] == []
        assert payload["graph"]["nodes"] == []
