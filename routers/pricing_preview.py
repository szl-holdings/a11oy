# SPDX-License-Identifier: Apache-2.0
"""Read-only origin alias for the tracked public price card."""
from pathlib import Path

from fastapi import APIRouter, Request, Response
from fastapi.responses import JSONResponse

ROUTE = "/api/a11oy/v1/pricing"
ROOT = Path(__file__).resolve().parents[1]
CARD = Path(".well-known") / "szl-price-card.json"


def create_pricing_router(card_path: Path | None = None) -> APIRouter:
    """Bind only GET/HEAD; the existing proxy retains all other methods."""
    router = APIRouter()

    def serve_card(request: Request) -> Response:
        # The Dockerfile copies the same tracked bytes under /app/static.
        paths = (card_path,) if card_path is not None else (ROOT / "static" / CARD, ROOT / CARD)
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

    for path in (ROUTE, ROUTE + "/"):
        router.add_api_route(path, serve_card, methods=["GET", "HEAD"], include_in_schema=False)
    return router
