# SPDX-License-Identifier: Apache-2.0
"""Read-only origin aliases for the public price card and x402 manifest."""
from pathlib import Path

from fastapi import APIRouter, Request, Response
from fastapi.responses import JSONResponse

ROUTE = "/api/a11oy/v1/pricing"
ROOT = Path(__file__).resolve().parents[1]
CARD = Path(".well-known") / "szl-price-card.json"
X402_ROUTE = "/api/x402/pricing"
X402_MANIFEST = Path(".well-known") / "x402-pricing.json"


def create_pricing_router(
    card_path: Path | None = None, *, manifest_path: Path | None = None
) -> APIRouter:
    """Bind only GET/HEAD; the existing proxy retains all other methods."""
    router = APIRouter()

    def serve_asset(request: Request, asset: Path, override: Path | None) -> Response:
        # The Dockerfile copies the same tracked bytes under /app/static.
        paths = (override,) if override is not None else (ROOT / "static" / asset, ROOT / asset)
        for path in paths:
            try:
                raw = path.read_bytes()
            except FileNotFoundError:
                continue
            except OSError:
                break
            return Response(
                b"" if request.method == "HEAD" else raw,
                media_type="application/json",
                headers={"Cache-Control": "no-store", "Content-Length": str(len(raw))},
            )
        return JSONResponse(
            {"state": "UNAVAILABLE"},
            status_code=503,
            headers={"Cache-Control": "no-store"},
        )

    def serve_card(request: Request) -> Response:
        return serve_asset(request, CARD, card_path)

    def serve_manifest(request: Request) -> Response:
        return serve_asset(request, X402_MANIFEST, manifest_path)

    for path in (ROUTE, ROUTE + "/"):
        router.add_api_route(path, serve_card, methods=["GET", "HEAD"], include_in_schema=False)
    for path in (X402_ROUTE, X402_ROUTE + "/"):
        router.add_api_route(path, serve_manifest, methods=["GET", "HEAD"], include_in_schema=False)
    return router
