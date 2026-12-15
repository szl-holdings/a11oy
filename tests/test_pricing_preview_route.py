from __future__ import annotations

import json

import pytest

from routers import pricing_preview as pricing

fastapi = pytest.importorskip("fastapi")
testclient = pytest.importorskip("fastapi.testclient")


def _client():
    app = fastapi.FastAPI()

    # stand-in for the /api/a11oy/{path:path} Node proxy catch-all that returns the 404 seen live
    @app.api_route("/api/a11oy/{path:path}", methods=["GET", "HEAD", "POST"])
    async def proxy(path: str):  # noqa: ANN202
        return fastapi.responses.JSONResponse({"error": "not found", "path": "/" + path}, status_code=404)

    result = pricing.register(app)
    assert result["ok"] is True
    return testclient.TestClient(app)


def test_route_beats_proxy_catch_all_and_is_labelled_draft():
    r = _client().get("/api/a11oy/v1/pricing")
    assert r.status_code == 200
    body = r.json()
    assert body["status"] == "DRAFT_PREVIEW"
    assert body["purchasable"] is False
    assert body["billing_state"] == "TEST_MODE_NOT_DEPLOYED"
    assert body["source"]["is_source_of_truth"] is False
    assert body["draft_card"]["status"] == "draft"
    assert r.headers["x-szl-price-card-state"] == "DRAFT_PREVIEW"


def test_other_proxy_paths_unchanged():
    r = _client().get("/api/a11oy/v1/does-not-exist")
    assert r.status_code == 404


def test_read_only_methods_only():
    c = _client()
    assert c.head("/api/a11oy/v1/pricing").status_code == 200
    # POST falls through to the proxy stand-in, never to the price route
    assert c.post("/api/a11oy/v1/pricing").status_code == 404


def test_card_matches_draft_numbers_and_hash_is_stable():
    body = pricing.build_payload()
    models = {m["id"]: m for m in body["draft_card"]["models"]}
    assert models["lite"]["input_uncached_usd_per_1m"] == "0.30"
    assert models["lite"]["output_usd_per_1m"] == "3.00"
    assert [p["usd"] for p in body["draft_card"]["credit_packs"]] == ["10.00", "50.00", "200.00"]
    assert body["draft_card_sha256"] == pricing.build_payload()["draft_card_sha256"]


def test_no_payment_or_secret_surface_in_payload():
    text = json.dumps(pricing.build_payload()).lower()
    for forbidden in ("stripe", "secret", "bearer", "api_key", "checkout_url", "price_"):
        assert forbidden not in text
