# SPDX-License-Identifier: Apache-2.0
"""Read-only DRAFT price-card preview at GET /api/a11oy/v1/pricing.

Why this exists: https://a-11-oy.com/api/a11oy/v1/pricing returned the Node
proxy's {"error":"not found","path":"/v1/pricing"} even though a draft price
card exists in szl-holdings/szl-billing (config/price-card.draft.json, schema
szl.price-card/draft-2026-11-19). This module serves that card, labelled as a
DRAFT PREVIEW, from the origin so the existing szl-revenue-tracker pass-through
route a-11-oy.com/api/a11oy/v1/* can reach it. No Worker, route or secret change.

What it is not: not a quote, not an offer, not a checkout, and not the source
of truth. szl-billing is test-mode and not deployed; the per-1M-token table in
szl-gov is the intended source of truth and replaces this copy when it lands.
GET/HEAD only; it holds no payment code and never calls Stripe or any network.
"""
from __future__ import annotations

import hashlib
import json
from typing import Any, Dict

ROUTE = "/api/a11oy/v1/pricing"
SCHEMA = "szl.price-card.preview/v1"
SOURCE_SCHEMA = "szl.price-card/draft-2026-11-19"

# Vendored from szl-billing config/price-card.draft.json. TODO(sync): replace
# from the szl-gov per-1M-token table; do not hand-edit prices independently.
DRAFT_CARD: Dict[str, Any] = {
    "schema": SOURCE_SCHEMA,
    "status": "draft",
    "currency": "usd",
    "minimum_charge_usd": "0.002",
    "models": [
        {
            "id": "lite",
            "input_uncached_usd_per_1m": "0.30",
            "input_cached_usd_per_1m": "0.03",
            "output_usd_per_1m": "3.00",
        },
        {
            "id": "standard",
            "input_uncached_usd_per_1m": "0.60",
            "input_cached_usd_per_1m": "0.06",
            "output_usd_per_1m": "6.00",
        },
    ],
    "credit_packs": [
        {"id": "pack_10", "usd": "10.00"},
        {"id": "pack_50", "usd": "50.00"},
        {"id": "pack_200", "usd": "200.00"},
    ],
}


def _canonical(value: Any) -> bytes:
    return json.dumps(value, sort_keys=True, separators=(",", ":")).encode("utf-8")


def build_payload() -> Dict[str, Any]:
    return {
        "schema": SCHEMA,
        "status": "DRAFT_PREVIEW",
        "purchasable": False,
        "billing_state": "TEST_MODE_NOT_DEPLOYED",
        "notice": (
            "Draft preview of an internal price card. Not a quote, an offer or a checkout, and "
            "subject to change. Billing is test-mode and not deployed; nothing can be bought here. "
            "Pricing for the public tiers is on /pricing."
        ),
        "source": {
            "repository": "szl-holdings/szl-billing",
            "path": "config/price-card.draft.json",
            "schema": SOURCE_SCHEMA,
            "is_source_of_truth": False,
            "intended_source_of_truth": "szl-gov per-1M-token price table (not yet landed)",
        },
        "draft_card_sha256": hashlib.sha256(_canonical(DRAFT_CARD)).hexdigest(),
        "draft_card": DRAFT_CARD,
        "model_notes": {
            "lite": "draft rate; no model is served or billed through this card today",
            "standard": "draft rate; not offerable until its trial is measured",
        },
        "see_also": {
            "launch_tiers_page": "/pricing",
            "x402_manifest": "/.well-known/x402-pricing.json",
            "note": "These three price statements are separate surfaces and are not reconciled with each other.",
        },
        "evidence_state": "DECLARED",
    }


_PAYLOAD = build_payload()


def register(app) -> Dict[str, object]:
    """Add GET/HEAD ROUTE and front-move it ahead of the /api/a11oy/{path} proxy catch-all."""
    from fastapi.responses import JSONResponse

    async def pricing_preview():  # noqa: ANN202
        return JSONResponse(
            _PAYLOAD,
            headers={
                "Cache-Control": "public, max-age=300",
                "X-SZL-Price-Card-State": "DRAFT_PREVIEW",
            },
        )

    existing = list(app.router.routes)
    app.add_api_route(ROUTE, pricing_preview, methods=["GET", "HEAD"], include_in_schema=False)
    added = list(app.router.routes[len(existing):])
    app.router.routes[:] = added + existing
    return {"ok": True, "route": ROUTE, "state": "DRAFT_PREVIEW"}
